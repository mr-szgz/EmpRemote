from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import duckdb
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QDialog, QMessageBox

from empremote import app, legacy, maintenance, maintenance_ui, status, tracker
from empremote.cache import Cache, key


def seed(db):
    db.execute("""
        CREATE INDEX idx_test ON thumbnails(source);
        INSERT INTO thumbnails (source,data) SELECT i::VARCHAR,repeat(md5(i::VARCHAR),3000)::BLOB FROM range(200) t(i);
        CHECKPOINT;
        DELETE FROM thumbnails WHERE source!='0';
        CHECKPOINT;
    """)


@pytest.mark.parametrize("older", [False, True])
def test_rebuild(tmp_path, older):
    cache = Cache(tmp_path / "empremote-v2.duckdb")
    cache.store_torrent_by_key("test", b"encoded")
    cache.torrent_storage = "files"
    cache.store_torrent_by_key("external", b"external")
    path = maintenance.legacy_path(cache)
    if older:
        with duckdb.connect(str(path)) as db:
            db.execute("CREATE TABLE thumbnails(source VARCHAR PRIMARY KEY,data BLOB)")
            seed(db)
    else:
        seed(cache.db)
    stats = maintenance.inspect_disk(cache)
    assert stats[int(older)].free > 0
    report = Mock()
    before, after = maintenance.compact(cache, older, report=report)
    assert before > after
    assert "Copying database" in [c.args[0] for c in report.call_args_list]
    if older:
        with duckdb.connect(str(path), read_only=True) as db:
            assert db.execute("SHOW TABLES").fetchall() == [("thumbnails",)]
            assert db.execute("SELECT source FROM thumbnails").fetchall() == [("0",)]
        assert not cache.thumbnail("untouched")
    else:
        assert cache.db.execute(
            "SELECT index_name FROM duckdb_indexes()"
        ).fetchone() == ("idx_test",)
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
            rebuild = pool.submit(maintenance.compact, cache, False, report=progress)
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


def old_database(cache):
    path = maintenance.legacy_path(cache)
    with duckdb.connect(str(path)) as db:
        db.execute("""
        CREATE TABLE thumbnails(source VARCHAR PRIMARY KEY,data BLOB);
        INSERT INTO thumbnails VALUES(sha256('unique'),'new'),(sha256('same'),'same'),(sha256('changed'),'old');
        CREATE TABLE torrents(account VARCHAR,id BIGINT,title VARCHAR,size VARCHAR,seeds VARCHAR,peers VARCHAR,uploaded VARCHAR, PRIMARY KEY(account,id));
        INSERT INTO torrents VALUES ('one/1',1,'Keep','1 GiB','1','2',NULL),('one/1',2,'Skip','1 GiB','1','2',NULL),('two/1',1,'Other','1 GiB','1','2',NULL);
        CREATE TABLE bookmarks(account VARCHAR,page INTEGER,position INTEGER,id BIGINT, cover VARCHAR,download VARCHAR,PRIMARY KEY(account,id));
        INSERT INTO bookmarks SELECT account,1,id,id,'url','dl' FROM torrents;
        CREATE TABLE bookmark_accounts(host VARCHAR PRIMARY KEY,account VARCHAR);
        INSERT INTO bookmark_accounts VALUES ('one','one/1'),('two','two/1');
        CREATE TABLE details(site VARCHAR,id BIGINT,payload VARCHAR,fetched TIMESTAMP,PRIMARY KEY(site,id));
        INSERT INTO details VALUES('https://one',1,'{"properties":{"Tags":["hello"]}}',now());
        CREATE TABLE torrent_files(source VARCHAR PRIMARY KEY, data BLOB);
        INSERT INTO torrent_files VALUES ('source','bytes');
        CREATE TABLE torrent_sources(site VARCHAR,id BIGINT,source VARCHAR,payload VARCHAR,PRIMARY KEY(site,id));
        INSERT INTO torrent_sources VALUES('https://one',1,'source',NULL);
        """)
    cache.store_thumbnail("same", b"same")
    cache.store_thumbnail("changed", b"current")
    return path


def test_review_import_and_retire(tmp_path, monkeypatch):
    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))
    cache = Cache(tmp_path / "active.duckdb")
    path = old_database(cache)
    report = Mock()
    review = legacy.review(cache, report=report)
    images = [r for r in review.items if r.table == "thumbnails"]
    assert len(images) == 2
    assert {r.key for r in images if r.current} == {(key("changed"),)}
    chosen = {
        r
        for r in review.items
        if r.table in {"thumbnails", "details", "torrent_sources", "torrent_files"}
        or (r.table == "bookmarks" and r.key == ("one/1", 1))
    }
    left, archive = legacy.migrate(
        cache, review, legacy.with_dependencies(review.items, chosen), report=report
    )
    assert path.exists()
    assert cache.bookmark_ids("one/1") == {1}
    assert cache.site_bookmark_ids("two") == set()
    assert cache.tag_counts("https://one") == {"hello": 1}
    assert cache.tag_counts("https://two") == {}
    assert cache.torrent_by_key("source") == b"bytes"
    assert cache.thumbnail("unique") == b"new"
    assert cache.thumbnail("changed") == b"current"
    with duckdb.connect(str(archive), read_only=True) as db:
        assert db.execute("SELECT data FROM thumbnails").fetchall() == [(b"old",)]
    again = legacy.review(cache, report=report)
    assert set(again.items) == set(left.items)
    assert not any(
        r.key == ("one/1", 1) or r.key == (key("unique"),) for r in again.items
    )
    before = path.stat().st_size
    assert legacy.retire(cache, left, report=report) == before
    assert not path.exists() and archive.exists()
    assert cache.bookmark_rows("one")[0].title == "Keep"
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
    assert maintenance.inspect_disk(cache)[2:] == (2, 8)
    progress = Mock()
    assert maintenance.remove_installers(cache, report=progress) == 8
    assert progress.call_args.args[1:] == (2, 2)
    assert all(p.exists() for p in keep)
    assert not any(p.exists() for p in obsolete)
    assert maintenance.inspect_disk(cache)[2:] == (0, 0)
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
    old = old_database(w.cache)
    w.show()
    w.open_settings()
    tab = w.preferences
    panel = tab.maintenance

    def idle():
        return not tab.busy() and not tab.job.isActive()

    qtbot.waitUntil(idle)
    assert panel.review.button.isEnabled()
    assert not panel.remove.isVisible()
    assert not panel.older.button.isEnabled()
    w.resize(820, 600)
    panel.review.button.setFocus()
    assert panel.review.button.toolTip()
    assert panel.review.button.focusPolicy() == Qt.StrongFocus
    active = maintenance.inspect_disk(w.cache)[0]
    assert [label.text() for label in panel.active.values] == [
        maintenance_ui.size(n) for n in (active.size, active.free, active.temporary)
    ]
    assert panel.older.values[0].text() == maintenance_ui.size(old.stat().st_size)
    assert panel.review.values[0].text() == ""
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
    assert not panel.review.button.isEnabled() and not tab.storage.isEnabled()
    release.set()
    qtbot.waitUntil(idle)
    assert maintenance_ui.size(8) in panel.cleanup.stage.text()
    assert not panel.cleanup.button.isEnabled()

    def choose(dialog):
        assert not dialog.selected()
        for record, item in dialog.entries.items():
            if record.table == "bookmarks" and record.key == ("one/1", 1):
                item.setCheckState(0, Qt.Checked)
        return QDialog.Accepted

    monkeypatch.setattr(maintenance_ui.ReviewDialog, "exec", choose)
    panel.review.button.click()
    qtbot.waitUntil(idle)
    assert panel.remove.isVisible() and old.exists()
    assert w.cache.bookmark_ids("one/1") == {1}
    prompt = Mock(side_effect=[QMessageBox.No, QMessageBox.Yes])
    monkeypatch.setattr(QMessageBox, "question", prompt)
    panel.remove.click()
    assert old.exists()
    assert str(old) in prompt.call_args.args[2]
    assert maintenance_ui.size(old.stat().st_size) in prompt.call_args.args[2]
    panel.remove.click()
    qtbot.waitUntil(idle)
    assert not old.exists()
    assert not panel.review.button.isEnabled()
    assert not panel.remove.isVisible()
    assert not panel.older.button.isVisible()
    assert (
        sum(
            label.text() == "No legacy database"
            for row in panel.rows
            for label in row.values
        )
        == 1
    )
