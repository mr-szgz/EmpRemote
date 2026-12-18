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
