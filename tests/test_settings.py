from unittest.mock import Mock

from platformdirs import user_downloads_path
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog, QGroupBox, QMessageBox, QPushButton

from empremote import app, status
from empremote.cache import Cache
from empremote.gallery import scan_links


def test_settings(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "cache_path", lambda: tmp_path / "settings.duckdb")
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    w = app.Window()
    qtbot.addWidget(w)
    w.show()
    w.cache.store_thumbnail("cover", b"abc")
    w.open_settings()
    w.open_settings()
    tab = w.preferences
    assert w.tabs.count() == 8
    assert w.tabs.currentWidget() is tab
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert tab.rows["thumbnails"][0].text() == "1"
    groups = tab.form_widget.findChildren(QGroupBox)
    assert [g.title() for g in groups] == ["Cache", "Storage", "Database maintenance"]
    assert all(
        groups[0].isAncestorOf(w)
        for w in (tab.memory, tab.age, tab.image_quality, tab.linked_size)
    )
    assert groups[1].isAncestorOf(tab.table)
    assert all(
        tab.table.isAncestorOf(w)
        for w in (tab.storage, tab.migrate, tab.total, tab.all)
    )
    assert tab.memory.value() == 4
    tab.memory.setValue(6)
    assert tab.save_button.isEnabled()
    tab.reset_button.click()
    assert tab.memory.value() == 4
    tab.memory.setValue(8)
    tab.save_button.click()
    assert w.cache.memory_gib == w.settings.value("cacheMemoryGiB", type=int) == 8
    with w.cache.db.cursor() as worker:
        assert worker.execute("SELECT current_setting('memory_limit')").fetchone() == (
            "8.0 GiB",
        )
    assert tab.image_quality.currentText() == "Medium"
    tab.image_quality.setCurrentText("Best")
    assert tab.save_button.isEnabled()
    tab.reset_button.click()
    assert tab.image_quality.currentText() == "Medium"
    tab.image_quality.setCurrentText("Smallest")
    tab.save_button.click()
    assert w.cache.image_quality == w.settings.value("imageCacheQuality") == "Smallest"
    assert tab.downloads.text() == str(user_downloads_path())
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", Mock(return_value=str(tmp_path))
    )
    buttons = {b.text(): b for b in tab.findChildren(QPushButton)}
    buttons["Browse…"].click()
    assert tab.save_button.isEnabled()
    tab.save_button.click()
    assert w.settings.value("downloadsFolder") == str(tmp_path)
    buttons["Use Default"].click()
    assert tab.downloads.text() == str(user_downloads_path())
    tab.reset_button.click()
    assert tab.downloads.text() == str(tmp_path)
    assert tab.threads.value() == w.activity.pool_size == 1
    tab.threads.setValue(3)
    assert tab.save_button.isEnabled()
    tab.reset_button.click()
    assert tab.threads.value() == 1
    tab.threads.setValue(2)
    tab.save_button.click()
    assert w.activity.pool_size == w.settings.value("workerThreads", type=int) == 2
    assert tab.image_threads.value() == w.activity.image_pool_size == 4
    tab.image_threads.setValue(6)
    tab.reset_button.click()
    assert tab.image_threads.value() == 4
    tab.image_threads.setValue(3)
    tab.save_button.click()
    assert w.activity.image_pool_size == w.settings.value("imageThreads", type=int) == 3
    assert w.activity.pool_size == 2
    tab.index_threads.setValue(5)
    tab.reset_button.click()
    assert tab.index_threads.value() == 1
    tab.index_threads.setValue(6)
    tab.save_button.click()
    assert w.activity.index_pool_size == w.settings.value("indexThreads", type=int) == 6
    assert (w.activity.pool_size, w.activity.image_pool_size) == (2, 3)
    tab.age.setValue(120)
    assert tab.save_button.isEnabled()
    tab.reset_button.click()
    assert tab.age.value() == 60
    tab.age.setValue(90)
    tab.save_button.click()
    assert w.cache.minutes == 90 and w.settings.value("cacheMinutes", type=int) == 90
    prompt = Mock(
        side_effect=[
            QMessageBox.Cancel,
            QMessageBox.Discard,
            QMessageBox.Save,
            QMessageBox.Yes,
            QMessageBox.Cancel,
        ]
    )
    monkeypatch.setattr(QMessageBox, "question", prompt)
    tab.age.setValue(30)
    w.close_tab(tab)
    assert w.tabs.currentWidget() is tab
    w.close_tab(tab)
    assert w.tabs.count() == 7 and tab.age.value() == 90
    w.open_settings()
    qtbot.waitUntil(lambda: not tab.job.isActive())
    tab.age.setValue(15)
    w.close_tab(tab)
    assert w.cache.minutes == 15
    w.open_settings()
    qtbot.waitUntil(lambda: not tab.job.isActive())
    tab.rows["thumbnails"][2].click()
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert tab.rows["thumbnails"][0].text() == "0"
    tab.age.setValue(100)
    assert not w.close()
    tab.reset_button.click()


def test_clear(tmp_path):
    cache = Cache(tmp_path / "cache.duckdb")
    cache.store_torrent_by_key("torrent", b"torrent")
    cache.store_thumbnail("cover", b"image")
    cache.store_previews(["a"], ["b"])
    report = Mock()
    stats = cache.clear("thumbnails", report=report)
    assert stats["thumbnails"] == (0, 0)
    assert stats["torrent_files"] == (
        1,
        len(cache.db.execute("SELECT encoded FROM torrent_files").fetchone()[0]),
    )
    assert cache.torrent_by_key("torrent") == b"torrent"
    assert all(stat == (0, 0) for stat in cache.clear(None, report=report).values())


def test_media_scan():
    url = "https://media.invalid/preview.jpg"
    assert scan_links(
        [url, url, "https://media.invalid/movie.mp4", "https://media.invalid/about"],
        report=Mock(),
    ) == ([url], 0)


def test_shared_worker_limit(qtbot):
    from threading import Event, get_ident

    from PySide6.QtWidgets import QMainWindow

    from empremote.activity import Activity
    from empremote.jobs import Job

    window = QMainWindow()
    qtbot.addWidget(window)
    activity = Activity(window)
    jobs = [Job(window, activity, background=True) for _ in range(2)]
    release = Event()
    started = [Event(), Event()]
    results = []
    gui = get_ident()

    def work(index, *, report):
        started[index].set()
        release.wait(timeout=3)
        return get_ident()

    def receive(worker):
        assert get_ident() == gui
        assert worker != gui
        results.append(worker)

    def launch():
        for index, job in enumerate(jobs):
            job.start(
                str(index), lambda report, i=index: work(i, report=report), receive
            )

    launch()
    qtbot.waitUntil(started[0].is_set)
    assert not jobs[1].future.running()
    activity.configure_threads(2)
    assert activity.pool_size == 1
    release.set()
    qtbot.waitUntil(lambda: len(results) == 2)
    assert results[0] == results[1]
    assert activity.pool_size == 2
    release.clear()
    for event in started:
        event.clear()
    launch()
    qtbot.waitUntil(lambda: all(event.is_set() for event in started))
    release.set()
    qtbot.waitUntil(lambda: len(results) == 4)
    assert results[2] != results[3]


def test_storage_preferences(qtbot, monkeypatch, tmp_path):
    from threading import Event

    monkeypatch.setattr(app, "cache_path", lambda: tmp_path / "cache.duckdb")
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    w = app.Window()
    qtbot.addWidget(w)
    w.show()
    w.open_settings()
    tab = w.preferences
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert tab.storage.currentText() == "Zstd 1"
    assert not tab.migrate.isEnabled()
    w.cache.store_torrent_by_key("a", b"hello" * 500)
    assert not tab.migrate.isEnabled()
    tab.storage.setCurrentText("Raw filesystem")
    assert tab.migrate.isEnabled()
    assert w.settings.value("torrentStorage") == "files"
    w.cache.store_torrent_by_key("b", b"other")
    assert w.cache.torrent_path("b").read_bytes() == b"other"
    assert not w.cache.torrent_path("a").exists()
    original = w.cache.migrate_torrents
    started, release = Event(), Event()

    def migrate(*, report):
        started.set()
        release.wait(5)
        return original(report=report)

    monkeypatch.setattr(w.cache, "migrate_torrents", migrate)
    tab.migrate.click()
    qtbot.waitUntil(started.is_set)
    assert not tab.migrate.isEnabled()
    assert not tab.storage.isEnabled()
    release.set()
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert not tab.migrate.isEnabled()
    assert tab.rows["torrent_files"][0].text() == "2"
    assert w.cache.torrent_path("a").read_bytes() == b"hello" * 500
    w.close()
    second = app.Window()
    qtbot.addWidget(second)
    second.show()
    second.open_settings()
    tab = second.preferences
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert tab.storage.currentData() == "files"
    assert not tab.migrate.isEnabled()
    tab.storage.setCurrentText("Zstd 3")
    assert tab.migrate.isEnabled()
    second.cache.clear("torrent_files", report=Mock())
    assert not tab.migrate.isEnabled()


def test_partial_migration_resumes_offline(tmp_path, monkeypatch):
    from empremote import cache

    path = tmp_path / "partial.duckdb"
    db = Cache(path, torrent_storage="auto")
    data = {str(i): bytes([i]) * 5000 for i in range(35)}
    for source, payload in data.items():
        db.store_torrent_by_key(source, payload)
    db.torrent_storage = "zstd-1"
    with monkeypatch.context() as m:
        m.setattr(cache, "queue_cleared", Mock(side_effect=[False, True]))
        db.migrate_torrents(report=Mock())
    assert db.migration_needed()
    assert db.db.execute(
        "SELECT count(*) FROM torrent_files WHERE storage='zstd-1'"
    ).fetchone() == (16,)
    db.db.close()
    db = Cache(path)
    assert {k: db.torrent_by_key(k) for k in data} == data
    db.migrate_torrents(report=Mock())
    assert not db.migration_needed()
    assert {k: db.torrent_by_key(k) for k in data} == data
    db.db.close()


def test_linked_size_preferences(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "cache_path", lambda: tmp_path / "linked.duckdb")
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "linked.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    w = app.Window()
    qtbot.addWidget(w)
    prefs = w.preferences
    assert prefs.linked_size.text() == "10 KB"
    prefs.image_memory.setValue(256)
    prefs.linked_size.setValue(21)
    assert prefs.save_button.isEnabled()
    prefs.reset_button.click()
    assert prefs.linked_size.value() == 10
    assert prefs.image_memory.value() == 128
    prefs.image_memory.setValue(32)
    prefs.linked_size.setValue(0)
    prefs.save_button.click()
    assert w.cache.linked_kb == 0
    w.close()
    second = app.Window()
    qtbot.addWidget(second)
    assert second.cover_cache.limit == second.preferences.image_memory.value() == 32
    assert second.cache.linked_kb == second.preferences.linked_size.value() == 0
