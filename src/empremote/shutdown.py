"""Drain GUI work after Qt stops. The Windows observer holds no app files."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from ctypes import c_ulonglong, windll
from functools import partial
from pathlib import Path
from time import sleep
from uuid import uuid4
from weakref import WeakKeyDictionary

import win32api
import win32con
import win32job

from .jobs import Job


def browser_group():
    group = win32job.CreateJobObject(None, str(uuid4()))
    info = win32job.QueryInformationJobObject(
        group, win32job.JobObjectExtendedLimitInformation
    )
    info["BasicLimitInformation"]["LimitFlags"] = (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    win32job.SetInformationJobObject(
        group, win32job.JobObjectExtendedLimitInformation, info
    )
    return group


browsers = browser_group()
ticks = windll.kernel32.GetTickCount64
ticks.restype = c_ulonglong


def own_driver(manager):
    # The locked Playwright transport owns the driver process, not the page.
    pid = manager._client._transport._proc.pid
    # Only the sign-in driver and its descendants belong to this job.
    process = win32api.OpenProcess(
        win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid
    )
    win32job.AssignProcessToJobObject(browsers, process)
    return pid


class CachePool(ThreadPoolExecutor):
    def __init__(self):
        super().__init__(max_workers=1)
        self.work = WeakKeyDictionary()

    def submit(self, operation, *args, **kwargs):
        future = super().submit(operation, *args, **kwargs)
        while isinstance(operation, partial):
            operation = operation.func
        self.work[future] = operation.__name__.replace("_", " ")
        return future


def start_monitor(installer):
    import _winapi

    handles = [
        _winapi.OpenProcess(
            _winapi.SYNCHRONIZE | win32con.PROCESS_TERMINATE, True, os.getpid()
        )
    ]
    if "EMPREMOTE_LAUNCHER_HANDLE" in os.environ:
        launcher = int(os.environ.pop("EMPREMOTE_LAUNCHER_HANDLE"))
        os.set_handle_inheritable(launcher, True)
        handles.append(launcher)
    startup = subprocess.STARTUPINFO()
    startup.lpAttributeList = {"handle_list": handles}
    source = Path(__file__).with_name("Shutdown.cs").read_text("utf8")
    command = f"""$ErrorActionPreference = 'Stop'
Add-Type -ReferencedAssemblies System.Windows.Forms,System.Drawing,System.Web.Extensions -TypeDefinition @'
{source}
'@
[Shutdown]::Run([IntPtr[]]@({",".join(map(str, handles))}))
"""
    system = Path(os.environ["SystemRoot"]) / "System32"
    process = subprocess.Popen(
        [
            system / "WindowsPowerShell/v1.0/powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            command,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        startupinfo=startup,
        creationflags=subprocess.CREATE_NO_WINDOW,
        cwd=system,
        env={**os.environ, "EMPREMOTE_SETUP": str(installer) if installer else ""},
    )
    for handle in handles:
        _winapi.CloseHandle(handle)
    process.stdout.readline()
    process.stdout.close()
    return process


class Shutdown:
    def __init__(self, window, installer, monitor):
        self.window = window
        self.installer = installer
        self.process = (
            monitor(installer) if monitor and sys.platform == "win32" else None
        )
        self.started = {}
        self.previous = None
        self.jobs = {
            job: task.name
            for job, task in window.activity.active.items()
            if isinstance(job, Job)
        }
        self.report("Stopping background work", self.pending())

    def pending(self):
        rows = {}
        for job, name in self.jobs.items():
            if job.future is not None and not job.future.done():
                rows[str(id(job))] = name
        for future, name in self.window.cache_pool.work.items():
            if not future.done():
                rows[str(id(future))] = "Database - " + name
        for pid in win32job.QueryInformationJobObject(
            browsers, win32job.JobObjectBasicProcessIdList
        ):
            rows[f"browser{pid}"] = f"Sign-in browser (PID {pid})"
        return rows

    def report(self, step, rows):
        if not self.process or (step, rows) == self.previous:
            return
        self.previous = step, rows
        now = ticks()
        self.started = {key: self.started.get(key, now) for key in rows}
        data = [[name, self.started[key]] for key, name in rows.items()]
        self.process.stdin.write((json.dumps([step, data]) + "\n").encode("ascii"))
        self.process.stdin.flush()

    def stop(self):
        # Completion signals can schedule the next queued item.
        for job in self.jobs:
            job.stop()
            job.stop_event.set()
            job.cleared = True
            job.ready.set()
            if job.future is not None:
                job.future.cancel()
        self.report("Saving settings", self.pending())

    def drain(self):
        activity = self.window.activity
        pools = (
            activity.pool,
            activity.image_pool,
            activity.linked_pool,
            activity.index_pool,
            self.window.cache_pool,
        )
        for pool in pools:
            pool.shutdown(wait=False)
        while rows := self.pending():
            self.report("Waiting for workers", rows)
            sleep(0.1)
        self.report("Closing worker threads", {})
        for pool in pools:
            pool.shutdown()
        self.report("Closing database", {"cache": "DuckDB cache"})
        self.window.cache.db.close()
        self.report("Waiting for EmpRemote to exit", {"app": "EmpRemote"})
        if self.process:
            self.process.stdin.close()
