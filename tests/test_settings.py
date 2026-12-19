from unittest.mock import Mock

from platformdirs import user_downloads_path
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog, QMessageBox, QPushButton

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
    assert w.tabs.count() == 7
    assert w.tabs.currentWidget() is tab
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert tab.rows["thumbnails"][0].text() == "1"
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
    assert w.tabs.count() == 6 and tab.age.value() == 90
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
    assert stats["torrent_files"] == (1, 7)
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
