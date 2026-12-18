import hashlib
import json
import sys
from io import BytesIO
from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QMainWindow

from empremote import updates
from empremote.activity import Activity


@pytest.fixture
def release(monkeypatch, tmp_path):
    name = (
        "EmpRemote-Windows-x64-Setup-0.1.10.exe"
        if sys.platform == "win32"
        else "EmpRemote-Setup-0.1.10.pyz"
    )
    payload = b"sample installer"
    assets = [
        {"name": name, "size": len(payload), "browser_download_url": "installer"},
        {"name": name + ".sha256", "browser_download_url": "checksum"},
    ]
    responses = {
        updates.RELEASES: json.dumps(
            [
                {"tag_name": "v1.0.0", "draft": True, "prerelease": False},
                {"tag_name": "v0.2.0-beta", "draft": False, "prerelease": True},
                {
                    "tag_name": "v0.1.10",
                    "draft": False,
                    "prerelease": False,
                    "assets": assets,
                },
            ]
        ).encode(),
        "installer": payload,
        "checksum": f"{hashlib.sha256(payload).hexdigest()}  {name}\r\n".encode(),
    }
    monkeypatch.setattr(updates, "fetch", lambda url: BytesIO(responses[url]))
    monkeypatch.setattr(updates, "user_cache_path", lambda *a, **kw: tmp_path)
    monkeypatch.setattr(updates, "version", lambda name: "0.1.9")
    return responses


def test_check_versions_and_checksum(qtbot, release):
    assert updates.check_release("0.1.10", report=Mock())[1] is None
    assert updates.check_release("0.2.0", report=Mock())[1] is None
    release["installer"] = b"changed"
    window = QMainWindow()
    qtbot.addWidget(window)
    window.activity = Activity(window)
    dialog = updates.UpdateDialog(window)
    qtbot.waitUntil(dialog.download.isEnabled)
    dialog.download.click()
    qtbot.waitUntil(dialog.check.isEnabled)
    assert not dialog.install.isEnabled()
    assert "mismatch" in dialog.status.text()
    release[updates.RELEASES] = b"[]"
    dialog.check.click()
    qtbot.waitUntil(dialog.check.isEnabled)
    assert not dialog.download.isEnabled()
    assert not dialog.install.isEnabled()


def test_verified_update(release):
    message, assets = updates.check_release("0.1.9", report=Mock())
    assert "0.1.10" in message
    installer = updates.download_release(assets, report=Mock())
    assert installer.read_bytes() == release["installer"]
