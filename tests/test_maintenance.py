from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

from PySide6.QtCore import QSettings, Qt

from empremote import app, maintenance, maintenance_ui, status
from empremote.cache import Cache, key


def seed(db):
    db.execute("""
        CREATE INDEX idx_test ON thumbnails(source);
        INSERT INTO thumbnails (source,data) SELECT i::VARCHAR,repeat(md5(i::VARCHAR),3000)::BLOB FROM range(200) t(i);
        CHECKPOINT;
        DELETE FROM thumbnails WHERE source!='0';
        CHECKPOINT;
    """)


def test_rebuild(tmp_path):
    old = tmp_path / "empremote.duckdb"
    old.write_bytes(b"unrelated")
    cache = Cache(tmp_path / "active.duckdb")
    cache.store_torrent_by_key("test", b"encoded")
    cache.torrent_storage = "files"
    cache.store_torrent_by_key("external", b"external")
    seed(cache.db)
    assert maintenance.inspect_disk(cache)[0].free > 0
    report = Mock()
    before, after = maintenance.compact(cache, report=report)
    assert before > after
    assert "Copying database" in [c.args[0] for c in report.call_args_list]
    assert old.read_bytes() == b"unrelated"
    assert cache.db.execute("SELECT index_name FROM duckdb_indexes()").fetchone() == (
        "idx_test",
    )
    cache.store_thumbnail("new", b"works")
    cache.db.close()
    cache = Cache(cache.path)
    assert cache.thumbnail("new") == b"works"
    assert cache.torrent_by_key("test") == b"encoded"
    assert cache.torrent_by_key("external") == b"external"
    assert cache.db.execute(
        "SELECT storage FROM torrent_files ORDER BY source"
    ).fetchall() == [("files",), ("zstd-1",)]
    cache.db.close()


def test_rebuild_coordinates_writers(tmp_path):
    cache = Cache(tmp_path / "active.duckdb")
    started = Event()
    release = Event()

    def progress(stage, *args):
        if stage == "Copying database":
            started.set()
            release.wait(10)

    with ThreadPoolExecutor(2) as pool:
        with cache.cursor() as db:
            rebuild = pool.submit(maintenance.compact, cache, report=progress)
            db.execute(
                "insert into thumbnails (source,data) values (?,?)",
                [key("early"), b"first"],
            )
        assert started.wait(10)
        write = pool.submit(cache.store_thumbnail, "late", b"second")
        assert not write.done()
        release.set()
        rebuild.result()
        write.result()
    assert cache.thumbnails(["early", "late"]) == {"early": b"first", "late": b"second"}
    cache.db.close()


def installers(tmp_path):
    folder = tmp_path / "update-complete"
    folder.mkdir()
    pending = tmp_path / "update-pending"
    pending.mkdir()
    old = "EmpRemote-Windows-x64-Setup-0.2.0.exe"
    obsolete = [folder / old, folder / "EmpRemote-Setup-0.1.9.pyz"]
    keep = [
        folder / "EmpRemote-Windows-x64-Setup-0.10.0.exe",
        folder / "EmpRemote-Setup-1.0.0.pyz",
        pending / old,
        pending / "setup.part",
        folder / "other.exe",
        tmp_path / old,
        folder / "app.duckdb",
    ]
    for path in obsolete + keep:
        path.write_bytes(b"data")
    return obsolete, keep


def test_installer_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "version", lambda _: "0.10.0")
    cache = Cache(tmp_path / "active.duckdb")
    obsolete, keep = installers(tmp_path)
    assert maintenance.inspect_disk(cache)[1:] == (2, 8)
    progress = Mock()
    assert maintenance.remove_installers(cache, report=progress) == 8
    assert progress.call_args.args[1:] == (2, 2)
    assert all(p.exists() for p in keep)
    assert not any(p.exists() for p in obsolete)
    assert maintenance.inspect_disk(cache)[1:] == (0, 0)
    cache.db.close()


def test_settings_maintenance(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "cache_path", lambda: tmp_path / "active.duckdb")
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "profile.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(maintenance, "version", lambda _: "0.10.0")
    installers(tmp_path)
    w = app.Window()
    qtbot.addWidget(w)
    seed(w.cache.db)
    w.show()
    w.open_settings()
    tab = w.preferences
    panel = tab.maintenance

    def idle():
        return not tab.busy() and not tab.job.isActive()

    qtbot.waitUntil(idle)
    assert panel.rows == [panel.active, panel.cleanup]
    w.resize(820, 600)
    panel.cleanup.button.setFocus()
    assert panel.cleanup.button.toolTip()
    assert panel.cleanup.button.focusPolicy() == Qt.StrongFocus
    active = maintenance.inspect_disk(w.cache)[0]
    assert [label.text() for label in panel.active.values] == [
        maintenance_ui.size(n) for n in (active.size, active.free, active.temporary)
    ]
    for row in panel.rows:
        assert row.button.width() >= row.button.sizeHint().width()
        for value in row.values:
            assert value.width() >= value.sizeHint().width()
        assert not row.stage.isVisible() and not row.bar.isVisible()
    release = Event()
    cleanup = maintenance.remove_installers

    def slow(cache, *, report):
        report("Checking files")
        release.wait(5)
        return cleanup(cache, report=report)

    monkeypatch.setattr(maintenance_ui, "remove_installers", slow)
    qtbot.keyClick(panel.cleanup.button, Qt.Key_Space)
    qtbot.waitUntil(lambda: panel.cleanup.stage.text() == "Checking files")
    assert panel.cleanup.bar.isVisible() and panel.cleanup.bar.maximum() == 0
    assert not panel.active.button.isEnabled() and not tab.storage.isEnabled()
    release.set()
    qtbot.waitUntil(idle)
    assert maintenance_ui.size(8) in panel.cleanup.stage.text()
    assert not panel.cleanup.button.isEnabled()

    assert tab.storage.isEnabled()
    assert panel.active.button.isEnabled()
    panel.active.button.click()
    qtbot.waitUntil(idle)
    assert "Recovered" in panel.active.stage.text()
    assert tab.storage.isEnabled()
