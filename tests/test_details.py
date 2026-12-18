from contextlib import nullcontext
from dataclasses import asdict
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QTabBar

from empremote import app, details, status, tracker

SITE = "https://test.invalid"
PAGE = b"""
<div class="details"><h2>Demo</h2></div>
<input name="auth" value="private">
<div id="coverimage"><img src="/cover.jpg"></div>
<table class="boxstat"><tr><td>Example <span class="time">Today</span></td></tr></table>
<table><tr class="group_torrent" id="torrent42">
<td><div class="cats_icon">Movie</div></td><td>Demo</td><td>1 GiB</td><td>20</td><td>12</td><td>3</td></tr></table>
<div id="files_42"><table><tr><td>Sample</td><td>1 GiB</td></tr></table></div>
<div id="descbox"><div class="body"><strong>Description</strong><img class="scale_image" src="/first.jpg">
<blockquote><a href="https://img.invalid/test.png"><img class="scale_image" data-src="/second.jpg"></a></blockquote></div></div>"""


def test_lookup(monkeypatch, tmp_path):
    cache = app.Cache(tmp_path / "details.duckdb")
    client = Mock()
    client.get.return_value = Mock(
        url=SITE + "/torrents.php?id=17", status=200, body=lambda: PAGE
    )
    client.post.return_value = Mock(status=200, json=lambda: [{"name": "demo"}])
    monkeypatch.setattr(details, "session", lambda: nullcontext(client))
    monkeypatch.setattr(details, "sleep", Mock())
    number = details.torrent_id(SITE + "/torrents.php?id=17#torrent42")
    assert number == details.torrent_id("17") == 17
    data = details.lookup(cache, SITE, number, False, report=Mock())
    assert client.post.call_args.kwargs["form"] == {"groupid": "17", "auth": "private"}
    assert data.properties["Tags"] == "demo"
    assert data.links == ["https://img.invalid/test.png"]
    assert data.properties["Seeders"] == "12"
    assert data.files == [["Sample", "1 GiB"]]
    assert data.description == "**Description**"
    assert "private" not in str(asdict(data))
    assert details.lookup(cache, SITE, 17, False, report=Mock()) == data
    client.get.assert_called_once()
    assert cache.history(SITE) == [(17, "Demo")]
    details.lookup(cache, SITE, 17, True, report=Mock())
    assert client.get.call_count == 2


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(app, "cache_path", lambda: tmp_path / "data.duckdb")
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    win = app.Window()
    qtbot.addWidget(win)
    win.show()
    qtbot.waitUntil(lambda: not win.activity.active)
    win.details.delay.setInterval(5)
    data = details.Details(
        17,
        "Demo",
        SITE + "/cover",
        {"Size": "1 GiB"},
        [SITE + "/image.jpg"],
        "**Hello**",
        [["Demo", "1 GiB"]],
    )
    win.cache.store_details(win.site(), 17, asdict(data))
    for url in [data.cover, *data.links]:
        win.cache.store_thumbnail(url, b"P6\n1 1\n255\nabc")
    return win


def test_lookup_tabs(window, qtbot):
    w = window
    assert w.dockWidgetArea(w.details) == Qt.RightDockWidgetArea
    assert w.details.content.isHidden()
    w.tabs.setCurrentWidget(w.torrents)
    w.torrents.query.setText(SITE + "/torrents.php?id=17")
    w.torrents.query.returnPressed.emit()
    tab = w.tabs.currentWidget()
    assert tab.number == 17
    qtbot.waitUntil(lambda: tab.files.topLevelItemCount() == 1)
    assert tab.body.toPlainText() == "Hello"
    qtbot.waitUntil(lambda: not w.details.cover.pixmap().isNull())
    assert tab.gallery.isHidden()
    tab.scan.click()
    qtbot.waitUntil(lambda: tab.gallery.count() == 1)
    qtbot.waitUntil(lambda: not tab.gallery.item(0).icon().isNull())
    assert not hasattr(w.details, "gallery")
    assert w.details.properties.topLevelItem(0).text(1) == "1 GiB"
    w.tabs.tabBar().moveTab(w.tabs.indexOf(tab), 0)
    w.open_torrent(17)
    assert w.tabs.count() == 6
    w.tabs.setCurrentWidget(w.status_page)
    assert w.details.content.isHidden()
    w.close()
    restored = app.Window()
    qtbot.addWidget(restored)
    restored.show()
    qtbot.waitUntil(lambda: not restored.activity.active)
    assert restored.tabs.widget(0).number == 17
    restored.tabs.tabBar().tabButton(0, QTabBar.RightSide).click()
    assert restored.tabs.count() == 5


def test_load_all(window, qtbot, monkeypatch):
    from threading import get_ident

    page = window.pages[0]
    site = window.site()
    main_thread = get_ident()
    fetched = []
    indexed = []

    def listing(number, ids, pages):
        rows = [
            tracker.Torrent(str(i), "", "", "", "", SITE + "/cover", i) for i in ids
        ]
        return tracker.Listing(f"{site}/bookmarks.php?page={number}", rows, pages, {})

    def fetch(url, kind, *, report, cache):
        assert get_ident() != main_thread
        assert kind == "Bookmarks"
        fetched.append(url)
        report("Reading bookmarks", 3, 5)
        if len(fetched) == 1:
            return listing(2, [17, 18], {"Next >": "?page=3"})
        return listing(3, [18, 19], {})

    def get_torrent(number, host, *, report):
        assert get_ident() != main_thread
        assert host == site
        indexed.append(number)
        report("Reading properties", 2, 4)
        return details.Details(number, str(number), "", {}, [], "", [])

    monkeypatch.setattr(tracker, "fetch", fetch)
    monkeypatch.setattr(details, "get_torrent", get_torrent)
    page.render(listing(1, [17], {"Next >": "?page=2", "Last >>": "?page=3"}))
    window.tabs.setCurrentWidget(page)
    page.view.item(0).setSelected(True)
    page.all.click()
    assert not page.all.isEnabled()
    qtbot.waitUntil(lambda: page.view.count() == 2)
    task = window.activity.active[page.pages_job]
    assert (task.done, task.total) == (2, 3)
    assert page.view.isEnabled()
    qtbot.waitUntil(lambda: page.index_job.isActive())
    assert [page.item_id(page.view.item(i)) for i in range(3)] == [17, 18, 19]
    assert [item.number for item in page.selected()] == [17]
    assert not page.more.isEnabled()
    assert window.connection.isEnabled()
    qtbot.waitUntil(lambda: not page.index_job.isActive())
    assert fetched == [f"{site}/bookmarks.php?page={i}" for i in (2, 3)]
    assert indexed == [18, 19]
    assert {i for i, _ in window.cache.history(site)} == {17, 18, 19}
    log = window.activity.log.toPlainText()
    assert "3 unique bookmarks  3/3" in log
    assert "Indexed torrent 19  3/3" in log
    assert "DuckDB hit for torrent 17" in log


def test_single_page_index_stops_on_tracker_change(window, qtbot, monkeypatch):
    page = window.pages[0]
    rows = [
        tracker.Torrent(str(i), "", "", "", "", SITE + "/cover", i) for i in (18, 19)
    ]
    fetch = Mock(return_value=details.Details(18, "Demo", "", {}, [], "", []))
    monkeypatch.setattr(details, "get_torrent", fetch)
    page.render(tracker.Listing(window.site(), rows, {}, {}))
    assert not page.more.isEnabled()
    page.all.click()
    qtbot.waitUntil(lambda: page.index_position == 1)
    window.host.setCurrentText(SITE)
    assert not page.index_job.isActive()
    assert not page.all.isEnabled()
    assert "[Index bookmark details] Cancelled" in window.activity.log.toPlainText()
    fetch.assert_called_once()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_open_from_list(window, qtbot, index):
    w = window
    tab = w.pages[index]
    row = tracker.Torrent(
        "Demo", "1 GiB", "3", "2", "/download", "https://test.invalid/cover", 17
    )
    rows = [("Collection", [("Demo", 17)])] if index == 1 else [row]
    tab.render(tracker.Listing(SITE, rows, {}, {}))
    w.tabs.setCurrentWidget(tab)
    item = tab.view.item(0) if index == 0 else tab.view.topLevelItem(0)
    if index == 1:
        item = item.child(0)
    tab.view.setCurrentItem(item)
    qtbot.waitUntil(lambda: w.details.data is not None)
    assert w.details.data.number == 17
    stale = w.details.generation
    if index == 0:
        tab.view.itemDoubleClicked.emit(item)
    else:
        tab.view.itemDoubleClicked.emit(item, 0)
    assert w.tabs.currentWidget().number == 17
    w.tabs.setCurrentWidget(w.status_page)
    w.details.receive(stale, None)
    assert w.details.data is None
