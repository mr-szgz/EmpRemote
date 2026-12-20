import subprocess
import sys


def test_no_profile(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from unittest.mock import Mock
import platformdirs

blocked = Mock(side_effect=AssertionError("profile access"))
platformdirs.user_data_path = blocked
platformdirs.user_cache_path = blocked
platformdirs.user_downloads_path = blocked

from empremote import app, auth, status

app.QSettings = blocked
app.start_instance = blocked
status.Status.refresh = Mock()
original = app.Window

class TestWindow(original):
    def __init__(self):
        super().__init__()
        assert self.preferences.downloads_folder == ""
        from PySide6.QtWidgets import QGroupBox
        groups = self.preferences.form_widget.findChildren(QGroupBox)
        assert [g.title() for g in groups] == ["Cache","Storage"]
        assert groups[1].isAncestorOf(self.preferences.table)
        assert self.preferences.storage.findData("files")==-1
        self.cache.store_torrent_by_key("test", b"sample")
        self.preferences.storage.setCurrentText("Zstd 3")
        assert self.cache.migration_needed()
        stats = self.cache.migrate_torrents(report=Mock())
        assert stats["torrent_files"][0] == 1
        assert self.cache.torrent_by_key("test") == b"sample"
        assert not self.cache.migration_needed()
        assert self.cache.clear("torrent_files",report=Mock())["torrent_files"] == (0,0)
        self.preferences.age.setValue(12)
        self.preferences.reset()
        assert self.preferences.age.value() == self.cache.minutes
        db = self.cache.db
        assert db.execute("PRAGMA database_list").fetchone()[2] is None
        assert db.execute("SELECT current_setting('temp_directory')").fetchone() == ("",)
        self.preferences.age.setValue(15)
        self.preferences.save()
        assert self.cache.minutes == 15
        self.host.setCurrentText("https://demo.invalid")
        with auth.session() as client:
            assert not client.cookies
            assert not client.trust_env
        app.QTimer.singleShot(0, self.close)

app.Window = TestWindow
app.main()
""",
            "--no-profile",
            "-platform",
            "offscreen",
        ],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
    assert not list(tmp_path.iterdir())
