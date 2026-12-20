"""Install the packaged wheel using a private, per-user virtual environment."""

import argparse
import os
import subprocess
import sys
import venv
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from platformdirs import user_data_path


def install(environment, python):
    venv.EnvBuilder(with_pip=True).create(environment)
    pip = [
        python,
        "-I",
        "-m",
        "pip",
        "--isolated",
        "--disable-pip-version-check",
        "--retries",
        "0",
        "install",
    ]
    with ZipFile(sys.argv[0]) as archive, TemporaryDirectory() as work:
        requirements = archive.extract("requirements.txt", work)
        wheel = archive.extract(archive.read("app-wheel.txt").decode(), work)
        subprocess.run(
            [
                *pip,
                "--index-url",
                "https://pypi.org/simple",
                "--only-binary=:all:",
                "--require-hashes",
                "-r",
                requirements,
            ],
            check=True,
        )
        subprocess.run(
            [*pip, "--no-index", "--no-deps", "--force-reinstall", wheel], check=True
        )
    print(f"Installed EmpRemote in {environment}")


parser = argparse.ArgumentParser()
parser.add_argument(
    "--venv", type=Path, default=user_data_path("EmpRemote", appauthor=False) / "venv"
)
parser.add_argument("--run", action="store_true")

args = parser.parse_args()
python = args.venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
if args.run:
    launcher = python.with_name("pythonw.exe") if os.name == "nt" else python
    command = [launcher, "-I", "-m", "empremote"]

    if os.name == "nt":
        import _winapi

        # Give the observer a stable handle to this launcher, never a reusable PID.
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 1, True, os.getpid())
        startup = subprocess.STARTUPINFO()
        startup.lpAttributeList = {"handle_list": [handle]}
        subprocess.run(
            command,
            check=True,
            startupinfo=startup,
            env={**os.environ, "EMPREMOTE_LAUNCHER_HANDLE": str(handle)},
        )
    else:
        subprocess.run(command, check=True)
else:
    install(args.venv, python)
