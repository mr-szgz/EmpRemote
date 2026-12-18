import os
import subprocess
from pathlib import Path
from threading import Lock

from platformdirs import user_data_path

from . import APP

PROFILE_LOCK = Lock()
PROFILE = user_data_path(APP, appauthor=False) / "Chrome"
SITE = "https://www.empornium.sx"


def login(site, *, report):
    report("Waiting for Chrome to close")
    chrome = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
    with PROFILE_LOCK:
        subprocess.run(
            [
                chrome,
                f"--user-data-dir={PROFILE}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-mode",
                site + "/index.php",
            ],
            check=True,
        )


if __name__ == "__main__":
    login(SITE, report=print)
