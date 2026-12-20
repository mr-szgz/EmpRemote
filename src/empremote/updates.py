"""Check published EmpRemote releases and hand verified installers to the OS."""

import hashlib
import json
import sys
import tempfile
from functools import partial
from importlib.metadata import version
from pathlib import Path
from urllib.request import Request, urlopen

from platformdirs import user_cache_path
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from . import APP
from .jobs import Job, stop_requested

RELEASES = "https://api.github.com/repos/mr-szgz/EmpRemote/releases?per_page=100"


def fetch(url):
    return urlopen(Request(url, headers={"User-Agent": APP}), timeout=30)


def version_key(tag):
    return tuple(map(int, tag.removeprefix("v").split(".")))


def check_release(current, *, report):
    report("GET api.github.com releases")
    with fetch(RELEASES) as response:
        releases = [
            r for r in json.load(response) if not r["draft"] and not r["prerelease"]
        ]
    report(f"Read {len(releases)} stable releases")
    if not releases:
        return "No published releases.", None
    latest = max(releases, key=lambda r: version_key(r["tag_name"]))
    tag = latest["tag_name"]
    if version_key(tag) <= version_key(current):
        return "EmpRemote is up to date.", None
    number = tag.removeprefix("v")
    name = (
        f"EmpRemote-Windows-x64-Setup-{number}.exe"
        if sys.platform == "win32"
        else f"EmpRemote-Setup-{number}.pyz"
    )
    assets = {a["name"]: a for a in latest["assets"]}
    return f"Version {number} available", (assets[name], assets[name + ".sha256"])


def download_release(assets, *, report):
    report("Fetching installer checksum")
    transferred = 0
    installer, checksum = assets
    with fetch(checksum["browser_download_url"]) as response:
        expected = response.read().decode("ascii").split()[0]
    cache = user_cache_path(APP, appauthor=False, ensure_exists=True)
    folder = Path(tempfile.mkdtemp(prefix="update-", dir=cache))
    target = folder / installer["name"]
    partial = target.with_suffix(".part")
    digest = hashlib.sha256()
    report("Downloading installer bytes", 0, installer["size"])
    with (
        fetch(installer["browser_download_url"]) as response,
        partial.open("wb") as output,
    ):
        while chunk := response.read(1024 * 1024):
            if stop_requested():
                return
            output.write(chunk)
            digest.update(chunk)
            transferred += len(chunk)
            report("Downloading installer bytes", transferred, installer["size"])
    report("Checking SHA-256")
    if digest.hexdigest() == expected:
        return partial.rename(target)


class UpdateDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Check for updates")
        self.current = version("empremote")
        self.job = Job(self, parent.activity, background=True)
        self.job.finished.connect(self.job_finished)
        self.job.progress.connect(self.update_progress)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Installed version {self.current}"))
        self.status = QLabel()
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        layout.addWidget(self.progress)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.check = QPushButton("Check again")
        self.download = QPushButton("Download update")
        self.install = QPushButton("Quit and install")
        row.addWidget(self.check)
        row.addWidget(self.download)
        row.addWidget(self.install)
        self.check.clicked.connect(self.start_check)
        self.download.clicked.connect(self.start_download)
        self.install.clicked.connect(self.start_install)
        self.start_check()

    def start_check(self):
        self.check.setEnabled(False)
        self.download.setEnabled(False)
        self.install.setEnabled(False)
        self.status.setText("Checking GitHub releases…")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.assets = None
        self.job.start(
            "Check for updates", partial(check_release, self.current), self.receive
        )

    def start_download(self):
        self.download.setEnabled(False)
        self.check.setEnabled(False)
        self.status.setText("Downloading update…")
        self.progress.setRange(0, self.assets[0]["size"])
        self.progress.setValue(0)
        self.progress.show()
        self.job.start(
            "Download update", partial(download_release, self.assets), self.receive
        )

    def job_finished(self):
        if self.job.cancelled:
            self.progress.hide()
            self.check.setEnabled(True)
            self.download.setEnabled(self.assets is not None)
            self.status.setText("Cancelled")

    def update_progress(self, done, total):
        self.progress.setRange(0, total)
        self.progress.setValue(done)

    def receive(self, result):
        self.progress.hide()
        self.check.setEnabled(True)
        if self.assets is None:
            message, self.assets = result
            self.status.setText(message)
            self.download.setEnabled(self.assets is not None)
        else:
            self.installer = result
            self.install.setEnabled(result is not None)
            self.status.setText(
                "SHA-256 verified" if result is not None else "SHA-256 mismatch"
            )

        self.parentWidget().activity.write(f"[Updater] {self.status.text()}")

    def start_install(self):
        if self.parentWidget().request_shutdown(self.installer):
            self.accept()

    def done(self, result):
        if not self.job.isActive():
            super().done(result)
