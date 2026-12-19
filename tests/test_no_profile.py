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
