import subprocess
import sys
from contextlib import nullcontext
from dataclasses import replace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from empremote import app, status, tracker
from empremote.cache import key
from empremote.covers import decode_cover
from empremote.images import image

SITE = "https://test.invalid"
HTML = b"""<div id="userinfo_username"><a href="/user.php?id=1">Test</a></div><div id="content">
<input name="auth" value="fixture">
<div class="torrent_grid__torrent">
<div class="torrent__cover" style="background-image: url(https://test.invalid/cover.png)"></div>
<h3>Example</h3><span class="seeders">3</span><span class="leechers">1</span><span class="torrent__size">1 GiB</span>
<span class="time">Nov 29 2026, 15:23</span>
<a title="Download Torrent" href="/torrents.php?action=download&amp;id=123"></a>
<i data-action="unbookmark" data-action-parameters='{"type":"torrent","id":123}'></i>
</div><a href="/bookmarks.php?page=2">Next &gt;</a></div>"""


@pytest.fixture(autouse=True)
def isolate_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "cache_path", lambda: tmp_path / "test.duckdb")


def listing(client, cache):
    url = SITE + tracker.BOOKMARKS
    client.get.return_value.url = url
    client.get.return_value.content = HTML
    page, _ = tracker.read_page(client, url, "Bookmarks", Mock())
    cache.store_bookmarks(page.account, page.rows)
    return page


def test_previously_grabbed_bookmark():
    client = Mock()
    url = SITE + "/bookmarks.php?page=2"
    client.get.return_value.url = url
    client.get.return_value.content = HTML.replace(
        b"Download Torrent", b"Previously Grabbed Torrent File"
    ).replace(b"?page=2", b"?page=3")
    page, _ = tracker.read_page(client, url, "Bookmarks", Mock())
    assert page.rows[0].download == "/torrents.php?action=download&id=123"
    assert not page.rows[0].snatched
    assert page.rows[0].grabbed
    assert page.pages["Next >"] == "/bookmarks.php?page=3"


def test_snatched_refresh_and_cleanup(monkeypatch):
    client = Mock()
    cache = app.Cache(app.cache_path())
    page = listing(client, cache)
    cache.store_bookmarks("other.invalid/1", page.rows)
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    monkeypatch.setattr(tracker, "sleep", Mock())
    last = HTML.split(b'<a href="/bookmarks.php')[0] + b"</div>"
    snatched = last.replace(b"</a>\n<i", b'<i class="snatched"></i></a>\n<i')
    grabbed = HTML.replace(b"123", b"124").replace(
        b"Download Torrent", b"Previously Grabbed Torrent File"
    )
    form = b"""<form action="bookmarks.php"><input name="auth" value="token">
    <input name="action" value="remove_snatched"><input name="userid" value="1">
    <input type="submit" value="Remove Snatched"></form>"""
    client.get.side_effect = [
        Mock(url=page.url, content=grabbed),
        Mock(url=SITE + "/bookmarks.php?page=2", content=snatched),
        Mock(url=page.url, content=form),
        Mock(url=page.url, content=last.replace(b"123", b"124")),
    ]
    result = tracker.scan_bookmarks(SITE, cache, Mock(), report=Mock())
    assert [(r.number, r.snatched) for r in result.rows] == [(124, False), (123, True)]
    assert [r.grabbed for r in result.rows] == [True, True]
    result = tracker.remove_snatched(SITE, cache, report=Mock())
    client.post.assert_called_once_with(
        SITE + "/bookmarks.php",
        data={"auth": "token", "action": "remove_snatched", "userid": "1"},
        headers={"Referer": page.url},
        timeout=30,
    )
    assert [r.number for r in result.rows] == [124]
    assert cache.bookmark_rows("other.invalid") == page.rows


def test_grid(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(
        status,
        "fetch_status",
        lambda report: ("Online", "Now", [], [("Tracker", "Online", "")]),
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    window = app.Window()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.tabs.widget(0).table.topLevelItemCount() == 1)
    data = listing(Mock(), window.cache)
    data.rows[0].grabbed = True
    data.rows.append(
        tracker.Torrent(
            "Another", "1 GiB", "2", "1", "/download", "", 124, snatched=True
        )
    )
    page = window.pages[0]
    page.render(data)
    window.tabs.setCurrentIndex(1)
    from PySide6.QtWidgets import QLabel, QPushButton, QTabWidget

    assert not {"Load more", "Load All", "Bulk remove bookmarks…"} & {
        b.text() for b in page.findChildren(QPushButton)
    }
    assert not page.findChildren(QTabWidget)
    assert window.tags_dock.findChildren(QLabel) == [window.tags_dock.summary]
    assert not page.isAncestorOf(window.tags_dock.list)
    assert page.count_label.text() == "2 bookmarks"
    assert not hasattr(page, "remove")
    assert [page.footer.itemAt(i).widget().text() for i in range(4)] == [
        "Open Torrent",
        "Download",
        "Download to Folder",
        "Fetch Bookmarks",
    ]
    assert (
        page.footer.itemAt(page.footer.count() - 1).widget()
        is page.remove_snatched_button
    )
    assert page.hide_snatched.isChecked()
    assert not page.hide_grabbed.isChecked()
    assert not page.view.numbers[123].isHidden()
    page.hide_grabbed.click()
    assert page.view.numbers[123].isHidden()
    assert page.view.numbers[124].isHidden()
    page.hide_grabbed.click()
    assert not page.view.numbers[123].isHidden()
    assert page.view.numbers[124].isHidden()
    page.title_filter.setText("Example")
    page.hide_snatched.click()
    assert page.view.numbers[124].isHidden()
    page.scanned(
        replace(data, rows=[replace(data.rows[0], grabbed=False), data.rows[1]])
    )
    assert page.title_filter.text() == "Example"
    assert not page.view.numbers[123].info.grabbed
    page.title_filter.clear()
    assert not page.view.numbers[124].isHidden()
    page.view.selectAll()
    assert [x.number for x in page.selected()] == [123, 124]
    assert page.download.isEnabled()
    newest = tracker.Torrent("Newest", "2 GiB", "1", "0", "/get", "", 125)
    page.scanned(replace(data, rows=[newest, *data.rows]))
    assert page.count_label.text() == "3 bookmarks"
    assert [x.number for x in page.selected()] == [123, 124]
    window.host.setCurrentText("https://other.invalid")
    assert page.view.count() == 0


def test_download_torrents(monkeypatch, tmp_path):
    client = Mock()
    cache = app.Cache(app.cache_path())
    data = listing(client, cache)
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    client.get.return_value.headers = {"content-disposition": "attachment"}
    blob = b"d4:infod6:lengthi1e4:name1:x12:piece lengthi16384e6:pieces20:01234567890123456789ee"
    client.get.return_value.content = blob
    assert (
        tracker.download_torrents(data, data.rows, tmp_path, report=Mock(), cache=cache)
        == 1
    )
    client.post.assert_not_called()
    assert (tmp_path / "123.torrent").read_bytes() == blob
    assert client.get.call_args.args[0] == SITE + "/torrents.php?action=download&id=123"


@pytest.mark.parametrize(
    "action, changed, remaining",
    [
        ("add", 124, [124, 123]),
        ("remove", 123, []),
    ],
)
def test_mixed_bookmarks(monkeypatch, action, changed, remaining):
    cache = app.Cache(app.cache_path())
    client = Mock()
    data = listing(client, Mock())
    items = [data.rows[0], replace(data.rows[0], number=124)]
    if action == "remove":
        cache.store_bookmarks(data.account, data.rows)
    saved = {123}
    changes = []

    def get(url, **kwargs):
        if url == SITE + tracker.BOOKMARKS:
            start = HTML.index(b'<div class="torrent_grid__torrent">')
            end = HTML.index(b'<a href="/bookmarks.php')
            cards = b"".join(
                HTML[start:end].replace(b"123", str(n).encode())
                for n in sorted(saved, reverse=True)
            )
            return Mock(url=url, content=HTML[:start] + cards + b"</div>")
        if url == SITE + "/bookmarks.php":
            params = kwargs["params"]
            changes.append(params)
            if params["action"] == "add":
                saved.add(params["id"])
            else:
                saved.remove(params["id"])
            return Mock()
        pytest.fail("Unexpected request outside bookmarks")

    client.get.side_effect = get
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    monkeypatch.setattr(tracker, "sleep", Mock())
    for _ in range(2):
        result = tracker.change_bookmarks(SITE, items, action, cache, report=Mock())
        assert [item.number for item in result.rows] == remaining
    assert changes == [
        {"action": action, "type": "torrent", "auth": "fixture", "id": changed}
    ]


def test_status():
    result = status.parse_status(
        '<h3 class="panel-title">Online<small>Now</small></h3><div class="panel-body">Notice</div><div><h4>Host<span class="label">Offline</span></h4><p></p></div>'
    )
    assert result == ("Online", "Now", ["Notice"], [("Host", "Offline", "")])


def test_search():
    from bs4 import BeautifulSoup

    assert (
        tracker.search_url(SITE, "taglist", "one two")
        == SITE + "/torrents.php?taglist=one+two"
    )
    assert (
        tracker.search_url(SITE, "searchtext", "A&B")
        == SITE + "/torrents.php?searchtext=A%26B"
    )
    soup = BeautifulSoup(
        """
    <div id="content">
    <table class="torrent_table" id="torrent_table"><tr class="torrent">
    <td><a title="Download Torrent" href="/download"></a><a href="/torrents.php?id=32">Result</a></td>
    <td class="nobr"><span class="time">Dec 18 2026, 17:37</span></td><td class="nobr">2 GiB</td><td>4</td><td>27</td><td>3</td><td>Owner</td>
    </tr></table></div>""",
        "html.parser",
    )
    assert tracker.search_results(soup) == [
        tracker.Torrent(
            "Result",
            "2 GiB",
            "27",
            "3",
            "/download",
            "",
            32,
            "Dec 18 2026, 17:37",
            snatched=False,
            grabbed=False,
        )
    ]
    link = soup.select_one('a[title="Download Torrent"]')
    link["title"] = "Previously Grabbed Torrent File"
    assert tracker.search_results(soup)[0].grabbed
    for title in ("Previously Snatched Torrent", "Currently Seeding Torrent"):
        link["title"] = title
        row = tracker.search_results(soup)[0]
        assert row.snatched and row.grabbed
    link["title"] = "Currently Leeching Torrent"
    row = tracker.search_results(soup)[0]
    assert row.grabbed and not row.snatched


def test_top10(qtbot, monkeypatch, tmp_path):
    def group(name, limit, numbers):
        links = "".join(
            f'<a href="/top10.php?type=torrents&limit={n}&details={name}">Top {n}</a>'
            for n in (100, 250, 500)
        )
        rows = "".join(
            f"""<tr class="torrent"><td>
            <a title="Download Torrent" href="/torrents.php?action=download&id={n}"></a>
            <a href="/torrents.php?id={n}">Torrent {n}</a></td>
            <td class="top10 nobr">20 GiB</td><td class="top10">2 GiB</td>
            <td class="top10">9</td><td class="top10">7</td><td class="top10">3</td>
            <td class="top10">10</td><td class="top10">Uploader</td></tr>"""
            for n in numbers
        )
        return f"""<div class="head">Top {limit} {name}<small>{links}</small></div>
        <table class="torrent_table">{rows}</table>"""

    def response(path, content):
        return Mock(
            url=SITE + path,
            content=HTML.split(b"<input")[0] + content.encode() + b"</div>",
        )

    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    client = Mock()
    overview = response(
        tracker.TOP10, group("day", 10, range(1, 11)) + group("week", 10, [1, 11])
    )

    def ranking(name, size, numbers):
        path = f"/top10.php?type=torrents&limit={size}&details={name}"
        return response(path, group(name, size, numbers))

    client.get.side_effect = [
        overview,
        response(
            "/top10.php?type=torrents&limit=100&details=day",
            group("day", 100, range(105, 80, -1))
            + '<a href="/top10.php?type=torrents&limit=100&details=day&page=2">Next &gt;</a>',
        ),
        ranking("day", 100, range(80, 5, -1)),
        ranking("day", 250, range(105, 0, -1)),
        ranking("day", 500, range(505, 5, -1)),
        ranking("week", 500, [1, 11]),
        overview,
        ranking("week", 500, [11, 1]),
        response(
            tracker.TOP10,
            group("month", 10, [1]) + group("day", 10, [2]) + group("week", 10, [3]),
        ),
        ranking("week", 100, range(1, 101)),
    ]
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    window = app.Window()
    qtbot.addWidget(window)
    window.host.setCurrentText(SITE)
    page = window.by_kind("Top 10")
    window.tabs.setCurrentWidget(page)
    assert (page.limit.minimum(), page.limit.maximum(), page.limit.value()) == (
        1,
        500,
        100,
    )
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.view.count() == 100)
    assert page.collection.count() == 2
    assert page.collection.currentText() == "day"
    assert list(page.view.numbers) == list(range(105, 5, -1))
    row = page.view.item(0).info.unpack()
    assert (row.title, row.size, row.seeds, row.peers) == (
        "Torrent 105",
        "2 GiB",
        "7",
        "3",
    )
    page.limit.selectAll()
    qtbot.keyClicks(page.limit, "37")
    qtbot.keyClick(page.limit, Qt.Key_Return)
    assert list(page.view.numbers) == list(range(105, 68, -1))
    assert client.get.call_count == 3
    client.get.assert_called_with(
        SITE + "/top10.php?type=torrents&limit=100&details=day&page=2", timeout=30
    )
    page.open_button.click()
    group_tab = window.tabs.currentWidget()
    assert list(group_tab.view.numbers) == list(page.view.numbers)
    window.tabs.setCurrentWidget(page)
    page.limit.setValue(1)
    assert list(page.view.numbers) == [105]
    window.cache.store_details(SITE, 10, {"properties": {"Tags": ["indexed"]}})
    page.limit.setValue(101)
    qtbot.waitUntil(lambda: page.view.count() == 101)
    client.get.assert_called_with(
        SITE + "/top10.php?type=torrents&limit=250&details=day", timeout=30
    )
    monkeypatch.setattr(page, "start_index", Mock())
    page.index_button.click()
    assert page.index_numbers == [n for n in range(105, 4, -1) if n != 10]
    page.limit.setValue(500)
    qtbot.waitUntil(lambda: page.view.count() == 500)
    assert list(page.view.numbers) == list(range(505, 5, -1))
    page.collection.setCurrentText("week")
    qtbot.waitUntil(lambda: page.view.count() == 2)
    assert list(page.view.numbers) == [1, 11]
    page.refresh_button.click()
    qtbot.waitUntil(lambda: list(page.view.numbers) == [11, 1])
    assert page.collection.currentText() == "week"
    assert page.limit.value() == 500
    assert group_tab.view.count() == 37
    assert client.get.call_count == 8
    page.limit.setValue(37)
    window.tabs.tabBar().moveTab(window.tabs.indexOf(page), 1)
    page.layout_mode.setCurrentIndex(1)
    page.sort_order.setCurrentText("Title Z–A")
    page.orientation_filter.setCurrentText("Portrait")
    window.close()

    restored = app.Window()
    qtbot.addWidget(restored)
    page = restored.by_kind("Top 10")
    assert restored.tabs.currentWidget() is page
    assert restored.tabs.tabText(1) == "Top Torrents"
    assert page.layout_mode.currentIndex() == 1
    assert page.sort_order.currentText() == "Title Z–A"
    assert page.orientation_filter.currentText() == "Portrait"
    assert page.limit.value() == 37
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.view.count() == 37)
    assert page.collection.currentText() == "week"
    assert set(page.view.numbers) == set(range(1, 38))
    assert client.get.call_count == 10
    client.get.assert_called_with(
        SITE + "/top10.php?type=torrents&limit=100&details=week", timeout=30
    )


def test_fetch_labels(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(app.CachedGrid, "restore", Mock())
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "labels.ini"), QSettings.IniFormat),
    )
    window = app.Window()
    qtbot.addWidget(window)
    window.show()
    for kind, text in {
        "Bookmarks": "Fetch Bookmarks",
        "Collages": "Fetch Collages",
        "Notifications": "Fetch Notifications",
        "Top 10": "Fetch Rankings",
    }.items():
        page = window.by_kind(kind)
        window.tabs.setCurrentWidget(page)
        qtbot.waitUntil(lambda: not window.activity.active)
        button = page.footer.itemAt(3).widget()
        assert button is page.refresh_button
        assert button.text() == text
        assert button.width() >= button.sizeHint().width()
        assert page.footer.geometry().contains(button.geometry())


def test_collages():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(
        """
    <div id="content">
    <table><tr><td><strong><a href="/collage/3">Collection</a></strong></td></tr></table>
    <table class="torrent_table"><tr class="torrent">
    <td></td><td class="center"></td>
    <td><a title="Download" href="/download">DL</a><a href="/torrents.php?id=32">Result</a></td>
    <td class="nobr">2 GiB</td><td>100</td><td>27</td><td>3</td>
    </tr></table></div>""",
        "html.parser",
    )
    assert tracker.collages(soup) == [
        (
            "Collection",
            [tracker.Torrent("Result", "2 GiB", "27", "3", "/download", "", 32)],
        )
    ]


def test_bookmark_activity(qtbot, monkeypatch, tmp_path):
    from threading import Event

    from PySide6.QtCore import Qt

    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    window = app.Window()
    qtbot.addWidget(window)
    window.show()
    dock = window.activity
    qtbot.waitUntil(lambda: not dock.active)
    assert window.dockWidgetArea(dock) == Qt.BottomDockWidgetArea
    assert dock.isVisible()
    gate = Event()
    client = Mock()
    window.host.setCurrentText(SITE)
    url = SITE + "/bookmarks.php?auth=secret"

    def request(*args, **kwargs):
        gate.wait(timeout=3)
        return Mock(url=url, status_code=200, content=HTML.replace(b"Next &gt;", b""))

    client.get.side_effect = request
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    window.pages[0].refresh()
    qtbot.waitUntil(
        lambda: "GET test.invalid/bookmarks.php page 1" in dock.log.toPlainText()
    )
    assert dock.progress.isVisible()
    assert (dock.bars[1].value(), dock.bars[1].maximum()) == (1, 5)
    assert "Scan bookmarks" in window.statusBar().currentMessage()
    gate.set()
    qtbot.waitUntil(lambda: window.pages[0].view.count() == 1)
    log = dock.log.toPlainText()
    assert "HTTP 200" in log and "Loaded 1 unique bookmarks" in log
    assert "secret" not in log and "fixture" not in log
    assert "Completed in" in log
    dock.close()
    dock.toggleViewAction().trigger()
    assert dock.isVisible()


def test_activity_copy_and_follow(qtbot, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMainWindow

    from empremote import activity

    clipboard = Mock()
    monkeypatch.setattr(activity, "QApplication", Mock(clipboard=lambda: clipboard))
    window = QMainWindow()
    qtbot.addWidget(window)
    dock = activity.Activity(window)
    window.addDockWidget(Qt.BottomDockWidgetArea, dock)
    for i in range(100):
        dock.write(f"Entry {i}")
    window.show()
    bar = dock.log.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.value() == bar.maximum() > 0)
    bar.setValue(0)
    dock.write("Latest entry")
    assert bar.value() == bar.maximum()
    assert dock.copy_button.geometry().right() == dock.log.geometry().right()
    assert dock.controls[0].isHidden()
    assert dock.copy_button.geometry().bottom() < dock.log.geometry().top()
    dock.begin(1, "Index bookmark details")
    dock.update_task(1, "Torrent 42 - Reading tags", 5, 20, step=(3, 4))
    overall, current = dock.bars
    qtbot.waitUntil(lambda: current.geometry().bottom() < dock.log.geometry().top())
    assert dock.controls[0].geometry().right() < overall.geometry().left()
    assert dock.controls[0].isVisible() and dock.controls[1].isHidden()
    assert overall.geometry().bottom() < current.geometry().top()
    assert (overall.value(), overall.maximum()) == (5, 20)
    assert (current.value(), current.maximum()) == (3, 4)
    assert "Torrent 42" in current.text()
    dock.clear_button.click()
    assert dock.log.toPlainText() == ""
    assert (overall.value(), current.value()) == (5, 3)
    dock.finish(1, cancelled=True)
    assert "Cancelled" in dock.log.toPlainText()
    assert overall.isVisible() and current.isHidden()
    assert "Cancelled" in overall.text()
    dock.copy_button.click()
    clipboard.setText.assert_called_once_with(dock.log.toPlainText())


def test_independent_activity_controls(qtbot, monkeypatch, tmp_path):
    from threading import Event

    from empremote.jobs import Job, stop_requested

    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat)
    monkeypatch.setattr(app, "QSettings", lambda *args: settings)
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    window = app.Window()
    qtbot.addWidget(window)
    dock = window.activity
    qtbot.waitUntil(lambda: not dock.active)
    page = window.pages[0]
    page.index_numbers.append(42)
    page.index_timer.start(60000)
    entered, release = Event(), Event()
    received, queued = Mock(), Mock()

    def work(*, report):
        entered.set()
        release.wait(3)
        return stop_requested()

    window.job.start("Running", work, received)
    qtbot.waitUntil(entered.is_set)
    waiting = Job(window, dock, background=True)
    waiting.start("Queued", queued, received)
    for batch, pool in (
        (page.index_job, dock.index_pool),
        (page.view.loader, dock.image_pool),
    ):
        batch.start("Batch", pool, 1, [(1,), (2,)], Mock(), lambda result: 60000)
    qtbot.waitUntil(lambda: page.index_job.done == page.view.loader.done == 1)
    running, waiting_row, index, images = dock.controls
    assert [row.key for row in dock.controls] == [
        window.job,
        waiting,
        page.index_job,
        page.view.loader,
    ]
    images.pause.click()
    assert images.pause.text() == "Resume"
    index.stop.click()
    assert page.index_job.cancelled and not page.view.loader.cancelled
    assert dock.controls[2].pause.text() == "Resume"
    dock.controls[2].clear.click()
    assert not page.view.loader.isActive() and not page.view.loader.cancelled
    waiting_row.stop.click()
    assert window.job.isActive() and not window.job.cancelled
    running.stop.click()
    assert running.isHidden()
    release.set()
    qtbot.waitUntil(lambda: not dock.active)
    assert window.job.future.result() is True
    assert not page.index_timer.isActive() and not page.index_numbers
    assert waiting.future.cancelled()
    queued.assert_not_called()
    received.assert_not_called()
    assert window.job.controls.isEnabled()
    window.job.start("New job", lambda report: stop_requested(), received)
    qtbot.waitUntil(lambda: not dock.active)
    received.assert_called_once_with(False)


@pytest.mark.parametrize("action", ["resume", "clear", "stop"])
def test_batch_controls_during_request(qtbot, action):
    from threading import Event

    from PySide6.QtWidgets import QMainWindow

    from empremote.activity import Activity
    from empremote.grid import TorrentBatch

    window = QMainWindow()
    qtbot.addWidget(window)
    dock = Activity(window)
    batch = TorrentBatch(window, dock)
    started, release = Event(), Event()
    calls, results = [], []

    def work(number, done, total, *, report):
        calls.append(number)
        started.set()
        release.wait(3)
        return number

    def receive(number):
        results.append(number)
        return 0

    batch.start("Images", dock.image_pool, 1, [(1,), (2,), (3,)], work, receive)
    qtbot.waitUntil(started.is_set)
    row = dock.controls[0]
    if action == "resume":
        row.pause.click()
        release.set()
        qtbot.waitUntil(lambda: batch.done == 1)
        worker = next(iter(batch.workers))
        worker.poll()
        assert worker.future is None and calls == [1]
        assert row.pause.text() == "Resume"
        row.pause.click()
        assert row.pause.text() == "Pause"
    else:
        if action == "clear":
            row.clear.click()
        else:
            row.stop.click()
        release.set()
    qtbot.waitUntil(lambda: not dock.active)
    assert calls == ([1, 2, 3] if action == "resume" else [1])
    assert results == {"resume": [1, 2, 3], "clear": [1], "stop": []}[action]
    assert batch.cancelled == (action == "stop")
    assert row.isHidden()


def test_overlapping_batch_locks(qtbot):
    from threading import Event

    from PySide6.QtWidgets import QMainWindow

    from empremote.activity import Activity
    from empremote.grid import TorrentBatch

    window = QMainWindow()
    qtbot.addWidget(window)
    dock = Activity(window, threads=2)
    batch = TorrentBatch(window, dock)
    release = Event()
    results = []

    def work(number, done, total, *, report):
        assert release.wait(5)
        return number

    batch.start("Locked", dock.pool, 1, [(1,)], work, results.append, lock_ui=True)
    other = batch.start(
        "Unlocked", dock.pool, 1, [(2,)], work, results.append, lock_ui=False
    )
    assert len(dock.controls) == 2
    assert not window.isEnabled()
    other.cancel_sequence()
    assert not window.isEnabled()
    release.set()
    qtbot.waitUntil(lambda: not dock.active)
    assert window.isEnabled()
    assert results == [1]


def test_pause_queued_job_releases_pool_for_other_work(qtbot):
    from threading import Event

    from PySide6.QtWidgets import QMainWindow

    from empremote.activity import Activity
    from empremote.jobs import Job

    window = QMainWindow()
    qtbot.addWidget(window)
    dock = Activity(window, threads=1)
    release = Event()
    blocker = dock.pool.submit(release.wait, 3)
    first = Job(window, dock, background=True)
    second = Job(window, dock, background=True)
    results = []
    first.start("First", lambda report: 1, results.append)
    second.start("Second", lambda report: 2, results.append)
    dock.controls[0].pause.click()
    release.set()
    qtbot.waitUntil(lambda: blocker.done() and not second.isActive())
    assert results == [2]
    assert first.isActive() and dock.controls[0].pause.text() == "Resume"
    dock.controls[0].pause.click()
    qtbot.waitUntil(lambda: not dock.active)
    assert results == [2, 1]


def test_overlapping_activity(qtbot):
    from PySide6.QtWidgets import QMainWindow

    from empremote.activity import Activity

    window = QMainWindow()
    qtbot.addWidget(window)
    dock = Activity(window)
    dock.begin(1, "Load bookmarks")
    dock.begin(2, "Visible covers", True)
    dock.update_task(2, "Reading", 2, 8)
    assert dock.progress.maximum() == 0
    assert dock.bars[1].value() == 2
    assert "Visible covers" in dock.bars[1].format()
    dock.begin(3, "Fetch Images", True)
    dock.update_task(1, "Reading bookmarks", 1, 4, step=(2, 5))
    assert len(dock.bars) == 3
    assert "Fetch Images" in dock.bars[2].format()
    assert "Visible covers" in dock.bars[1].format()
    dock.finish(1)
    assert "Fetch Images" in dock.bars[1].format()
    dock.finish(3)
    assert dock.bars[1].isHidden()
    assert dock.progress.value() == 2
    dock.finish(2, TimeoutError("Image request timed out"))
    assert "TimeoutError" in dock.log.toPlainText()
    assert "Image request timed out" in dock.log.toPlainText()


def test_activity_logs_duckdb_exception(qtbot):
    import duckdb
    from PySide6.QtWidgets import QMainWindow

    from empremote.activity import Activity

    window = QMainWindow()
    qtbot.addWidget(window)
    dock = Activity(window)
    dock.begin(1, "Fetch Images (Worker 1)", background=True, log_only=True)
    with (
        duckdb.connect(":memory:") as db,
        pytest.raises(duckdb.CatalogException) as exc,
    ):
        db.execute("SELECT * FROM missing_thumbnails")
    dock.finish(1, exc.value)
    log = dock.log.toPlainText()
    assert "Failed (CatalogException)" in log
    assert str(exc.value) in log
    assert log.index(str(exc.value)) < log.index("test_activity_logs_duckdb_exception")


def test_duckdb_reopen_and_reuse(monkeypatch, tmp_path):
    cache = app.Cache(app.cache_path())
    data = listing(Mock(), cache)
    cache.store_bookmarks("test.invalid/1", [replace(data.rows[0], number=124)])
    cache.store_thumbnail(data.rows[0].cover, b"thumbnail")
    cache.store_torrent_by_key(key(SITE + data.rows[0].download), b"torrent")
    cache.db.close()
    restored = app.Cache(app.cache_path())
    with restored.db.cursor() as worker:
        assert worker.execute("SELECT current_setting('memory_limit')").fetchone() == (
            "4.0 GiB",
        )
    assert [row.number for row in restored.bookmark_rows("test.invalid")] == [124, 123]
    assert restored.bookmark_rows("test.invalid")[1].uploaded == "Nov 29 2026, 15:23"
    assert image(restored, data.rows[0].cover, 123, 0, 1, report=Mock()) == (
        b"thumbnail",
        True,
    )
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
    tracker.download_torrents(data, data.rows, tmp_path, report=Mock(), cache=restored)
    session.assert_not_called()
    assert (tmp_path / "123.torrent").read_bytes() == b"torrent"
    restored.db.close()


@pytest.fixture
def tray_window(qtbot, monkeypatch, tmp_path):
    settings = QSettings(str(tmp_path / "tray.ini"), QSettings.IniFormat)
    monkeypatch.setattr(app, "QSettings", lambda *args: settings)
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: True)
    window = app.Window()
    qtbot.addWidget(window)
    monkeypatch.setattr(window.tray, "show", Mock())
    monkeypatch.setattr(window.tray, "hide", Mock())
    window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    window.show()
    qtbot.waitUntil(lambda: not window.activity.active)
    return window


def test_second_launch_restores_tray_window(tray_window, qtbot, monkeypatch, qapp):
    def run():
        tray_window.showMaximized()
        tray_window.showMinimized()
        qtbot.waitUntil(tray_window.isHidden)
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
import sys
from pathlib import Path
from empremote import app
app.cache_path = lambda: Path(sys.argv[1])
app.Window = lambda: sys.exit(2)
app.main()
""",
                str(app.cache_path()),
            ],
            check=True,
            timeout=15,
        )
        qtbot.waitUntil(tray_window.isVisible)
        assert tray_window.isMaximized() and not tray_window.isMinimized()
        tray_window.tray.hide.assert_called_once()
        return 0

    monkeypatch.setattr(app, "QApplication", lambda args: qapp)
    monkeypatch.setattr(app, "Window", lambda: tray_window)
    monkeypatch.setattr(qapp, "exec", run)
    with pytest.raises(SystemExit) as result:
        app.main()
    assert result.value.code == 0


def test_minimize_to_tray(tray_window, monkeypatch):
    window = tray_window
    monkeypatch.setattr(QApplication, "quit", Mock())
    show, quit_action = window.tray.contextMenu().actions()
    assert [show.text(), quit_action.text()] == ["Show EmpRemote", "Quit"]

    def minimize():
        window.showMinimized()
        QApplication.sendPostedEvents(window, QEvent.Type.MetaCall)
        assert window.isHidden()

    window.showMaximized()
    minimize()
    window.tray.show.assert_called_once()
    assert not window.settings.contains("geometry")
    window.tray.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    assert window.isVisible() and window.isMaximized() and not window.isMinimized()
    window.tray.hide.assert_called_once()
    window.showNormal()
    minimize()
    show.trigger()
    assert window.isVisible() and not window.isMinimized() and not window.isMaximized()
    minimize()
    monkeypatch.setattr(window.preferences, "can_close", Mock(return_value=False))
    quit_action.trigger()
    QApplication.quit.assert_not_called()
    assert window.tray.hide.call_count == 2
    assert not window.settings.contains("geometry")
    window.preferences.can_close.return_value = True
    quit_action.trigger()
    QApplication.quit.assert_called_once()
    assert window.tray.hide.call_count == 3
    assert window.settings.contains("geometry")


def test_minimize_to_tray_setting(tray_window, qtbot):
    view = next(a.menu() for a in tray_window.menuBar().actions() if a.text() == "View")
    action = next(a for a in view.actions() if a.text() == "Minimize to Tray")
    assert action.isCheckable() and action.isChecked()
    action.trigger()
    tray_window.showMinimized()
    QApplication.sendPostedEvents(tray_window, QEvent.Type.MetaCall)
    tray_window.tray.show.assert_not_called()
    assert tray_window.isMinimized() and not tray_window.isHidden()
    tray_window.close()

    reopened = app.Window()
    qtbot.addWidget(reopened)
    assert not reopened.tray_action.isChecked()
    qtbot.waitUntil(lambda: not reopened.activity.active)


def test_close_before_tray_minimize(tray_window):
    tray_window.showMinimized()
    tray_window.close()
    QApplication.sendPostedEvents(tray_window, QEvent.Type.MetaCall)
    tray_window.tray.show.assert_not_called()
    assert tray_window.settings.contains("geometry")


def test_minimize_without_system_tray(tray_window, monkeypatch):
    monkeypatch.setattr(QSystemTrayIcon, "isSystemTrayAvailable", lambda: False)
    tray_window.showMinimized()
    QApplication.sendPostedEvents(tray_window, QEvent.Type.MetaCall)
    tray_window.tray.show.assert_not_called()
    assert tray_window.isMinimized() and not tray_window.isHidden()


def test_status_ids_across_upgrade_and_restarts(qtbot, monkeypatch, tmp_path):
    path = str(tmp_path / "upgrade.ini")
    settings = QSettings(path, QSettings.IniFormat)
    old = {
        "Search": ("All Torrents", [1, 2, 3, 4]),
        "Bookmarks": ("Snatched", [1]),
        "Collages": ("Grabbed", [1, 2]),
        "Top 10": ("Bookmarked", [3]),
    }
    for index, kind in enumerate(old):
        settings.setValue(f"grids/{kind}/status", index)
    settings.sync()
    monkeypatch.setattr(
        app, "QSettings", lambda *args: QSettings(path, QSettings.IniFormat)
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )

    for launch in range(3):
        window = app.Window()
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(lambda window=window: not window.activity.active)
        window.bookmark_ids = {3}
        assert window.notifications.status_filter.currentText() == "All Torrents"
        for kind, (label, expected) in old.items():
            page = window.by_kind(kind)
            assert page.status_filter.currentText() == label
            rows = [
                tracker.Torrent(
                    str(n),
                    "1 GB",
                    "2",
                    "1",
                    None,
                    None,
                    n,
                    snatched=n == 1,
                    grabbed=n <= 2,
                )
                for n in range(1, 5)
            ]
            page.add_rows(rows, index_missing=False)
            assert [
                n for n, item in page.view.numbers.items() if not item.isHidden()
            ] == expected
        if launch == 0:
            window.by_kind("Search").status_filter.setCurrentText("New")
            old["Search"] = ("New", [2, 4])
        window.close()


def test_grid_filters_across_restarts(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "filters.ini"), QSettings.IniFormat),
    )

    def launch():
        window = app.Window()
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(lambda: not window.activity.active)
        return window, window.by_kind("Search"), window.by_kind("Bookmarks")

    def filters(page):
        return (
            page.orientation_filter.currentText(),
            page.status_filter.currentText(),
            page.size_filter.text(),
            page.sort_order.currentText(),
        )

    first, search, bookmarks = launch()
    defaults = ("All Orientations", "All Torrents", "All sizes", "Tracker order")
    assert all(filters(page) == defaults for page in first.pages)
    search.sort_order.setCurrentText("Title Z–A")
    search.orientation_filter.setCurrentText("Portrait")
    search.status_filter.setCurrentText("Snatched")
    search.size_filter.checks[0, 500].click()
    search.size_filter.checks[5000, 10000].click()
    bookmarks.sort_order.setCurrentText("Largest first")
    bookmarks.orientation_filter.setCurrentText("Landscape")
    bookmarks.status_filter.setCurrentText("Grabbed")
    bookmarks.size_filter.select_large()
    first.by_kind("Top 10").status_filter.setCurrentText("Bookmarked")
    first.by_kind("Collages").size_filter.checks[0, 500].click()
    first.notifications.orientation_filter.setCurrentText("Portrait")
    expected = {page.kind: filters(page) for page in first.pages}
    first.close()

    second, search, bookmarks = launch()
    assert {page.kind: filters(page) for page in second.pages} == expected
    assert search.size_filter.selected == [(0, 500), (5000, 10000)]
    assert bookmarks.size_filter.selected == bookmarks.size_filter.large_ranges
    assert not bookmarks.hide_snatched.isEnabled()
    for page in second.pages:
        for bounds, check in page.size_filter.checks.items():
            assert check.isChecked() == (bounds in page.size_filter.selected)

    rows = [
        tracker.Torrent(str(n), size, "2", "0", None, None, n)
        for n, size in enumerate(["100 MB", "2 GB", "6 GB", "30 GB"], 1)
    ]
    search.render(tracker.Listing(second.site(), rows, {}))
    assert filters(search) == expected["Search"]
    assert all(item.isHidden() for item in search.view.numbers.values())
    search.update_statuses(second.site(), {1: (True, True), 2: (True, True)})
    assert all(item.isHidden() for item in search.view.numbers.values())
    for row in rows:
        search.display_image(
            (row.number, (str(row.number), decode_cover(b"P6\n1 2\n255\nabcdef")))
        )
    assert search.view.numbers[3].isHidden()
    search.update_statuses(second.site(), {3: (True, True)})
    assert [n for n, item in search.view.numbers.items() if not item.isHidden()] == [
        1,
        3,
    ]
    bookmarks.render(tracker.Listing(second.site(), rows, {}), cached_details={})
    bookmarks.update_statuses(second.site(), {4: (True, True)})
    bookmarks.display_image((4, (str(4), decode_cover(b"P6\n1 1\n255\nabc"))))
    assert not bookmarks.view.numbers[4].isHidden()
    search.orientation_filter.setCurrentIndex(0)
    search.status_filter.setCurrentIndex(0)
    search.size_filter.clear()
    second.close()

    third, search, bookmarks = launch()
    expected["Search"] = (*defaults[:3], "Title Z–A")
    assert {page.kind: filters(page) for page in third.pages} == expected
    assert not any(check.isChecked() for check in search.size_filter.checks.values())
    assert bookmarks.size_filter.selected == bookmarks.size_filter.large_ranges
    search.render(tracker.Listing(third.site(), rows, {}))
    assert all(not item.isHidden() for item in search.view.numbers.values())


def test_window_restore(qtbot, monkeypatch, tmp_path):
    from PySide6.QtGui import QAction

    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat),
    )
    first = app.Window()
    qtbot.addWidget(first)
    first.show()
    qtbot.waitUntil(lambda: not first.activity.active)
    assert any(
        action.text() == "Github Dark" and action.isChecked()
        for action in first.findChildren(QAction)
    )
    next(a for a in first.findChildren(QAction) if a.text() == "Dracula").trigger()
    first.resize(760, 520)
    first.addDockWidget(Qt.TopDockWidgetArea, first.activity)
    first.tabs.setCurrentIndex(3)
    first.pages[2].field.setCurrentIndex(1)
    assert first.pages[0].hide_snatched.isChecked()
    assert not first.pages[0].hide_grabbed.isChecked()
    first.pages[0].hide_snatched.click()
    first.pages[0].hide_grabbed.click()
    grids = {
        "Bookmarks": ("Masonry", "Title Z–A"),
        "Notifications": ("Masonry", "Title A–Z"),
        "Collages": ("Grid", "Smallest first"),
        "Top 10": ("Grid", "Tracker order"),
        "Search": ("Masonry", "Newest uploads first"),
    }
    for page in first.pages:
        layout, sort = grids[page.kind]
        page.layout_mode.setCurrentText(layout)
        page.sort_order.setCurrentText(sort)
    header = first.torrents.view.horizontalHeader()
    header.resizeSection(1, 333)
    header.resizeSection(5, 143)
    header.moveSection(header.visualIndex(4), 0)
    first.torrents.view.sortByColumn(4, Qt.DescendingOrder)
    first.close()
    second = app.Window()
    qtbot.addWidget(second)
    second.show()
    qtbot.waitUntil(lambda: not second.activity.active)
    assert any(
        action.text() == "Dracula" and action.isChecked()
        for action in second.findChildren(QAction)
    )
    assert second.tabs.currentIndex() == 3
    assert second.pages[2].field.currentIndex() == 1
    assert not second.pages[0].hide_snatched.isChecked()
    assert second.pages[0].hide_grabbed.isChecked()
    for page in second.pages:
        layout, sort = grids[page.kind]
        assert page.layout_mode.currentText() == layout
        assert page.view.covers.masonry == (layout == "Masonry")
        assert page.sort_order.currentText() == sort
    second.tabs.setCurrentWidget(second.torrents)
    restored = second.torrents.view.horizontalHeader()
    assert restored.sectionSize(1) == 333
    assert restored.sectionSize(5) == 143
    assert restored.visualIndex(4) == 0
    assert restored.sortIndicatorSection() == 4
    assert restored.sortIndicatorOrder() == Qt.DescendingOrder
    assert second.torrents.model.column == 4 and second.torrents.model.descending
    assert second.dockWidgetArea(second.activity) == Qt.TopDockWidgetArea
    assert second.size() == first.size()


def test_schema_change_ignores_old_cache(monkeypatch, tmp_path):
    import duckdb

    from empremote import cache

    monkeypatch.setattr(cache, "user_cache_path", lambda *args, **kwargs: tmp_path)
    legacy = tmp_path / "empremote.duckdb"
    with duckdb.connect(str(legacy)) as db:
        db.execute("CREATE TABLE bookmarks AS SELECT 17 AS id")

    current = cache.Cache(cache.cache_path())
    assert current.bookmark_rows("test.invalid") == []
    page = listing(Mock(), current)
    assert current.bookmark_rows("test.invalid") == page.rows
    current.db.close()

    monkeypatch.setattr(cache, "CACHE_SCHEMA_VERSION", cache.CACHE_SCHEMA_VERSION + 1)
    fresh = cache.Cache(cache.cache_path())
    assert fresh.bookmark_rows("test.invalid") == []
    fresh.db.close()


def test_restart_with_cached_bookmarks(qtbot, monkeypatch, tmp_path):
    cache = app.Cache(app.cache_path())
    cache.store_bookmarks(
        "test.invalid/1",
        [
            tracker.Torrent("Saved", "1 GiB", "2", "1", f"/get/{i}", None, i)
            for i in range(1, 3001)
        ],
    )
    cache.db.execute("""
        INSERT INTO detail_metadata (site,id,tags)
        SELECT 'https://test.invalid',id,['saved'] FROM bookmarks;
        INSERT INTO details SELECT 'https://test.invalid',id,
            '{"properties":{"Tags":["saved"]},"cover":null}',now()-INTERVAL '1 year' FROM bookmarks;
    """)
    cache.db.close()
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat)
    settings.setValue("site", SITE)
    settings.setValue("tabOrder", ["Status", "3001", "Bookmarks"])
    settings.setValue("activeTab", "3001")
    monkeypatch.setattr(app, "QSettings", lambda *args: settings)
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
    window = app.Window()
    qtbot.addWidget(window)
    page = window.pages[0]
    assert page.view.count() == 0
    assert page.listing is None
    assert window.is_bookmarked(3000)
    assert not window.is_bookmarked(3001)
    assert "3001" not in [tab.kind for tab in window.tab_widgets()]
    assert not window.cache.source_ids(SITE, [1, 3000])
    window.show()
    window.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: page.view.model().rowCount() == 3000)
    assert page.count_label.text() == "3,000 bookmarks"
    assert list(page.view.numbers) == list(range(1, 3001))
    assert len(page.tags.index["saved"]) == 3000
    assert window.cache.source_ids(SITE, [1, 128, 3000]) == {1, 128, 3000}
    assert page.index_numbers == []
    qtbot.waitUntil(lambda: not page.index_timer.isActive())
    assert not page.index_job.isActive()
    session.assert_not_called()

    original = page.view.item(0)
    original.setSelected(True)
    page.tags.toggle("saved", False)
    newest = replace(page.listing.rows[0], number=3001)
    updated = tracker.Listing(
        SITE + tracker.BOOKMARKS, [newest, *page.listing.rows], {}
    )
    page.scanned(updated)
    page.scanned(updated)
    assert page.view.count() == 3001
    assert page.item_id(page.view.item(0)) == 3001
    assert page.view.item(1) is original
    assert original.isSelected()
    assert page.view.item(0).isHidden()
    assert page.index_numbers == [3001]
    page.reset()


@pytest.mark.parametrize("active", ["Status", "Notifications"])
def test_lazy_notifications(qtbot, monkeypatch, tmp_path, active):
    cache = app.Cache(app.cache_path())
    rows = [
        tracker.Torrent(f"Notice {i}", "1 GiB", "2", "1", f"/get/{i}", None, i)
        for i in range(1, 7501)
    ]
    cache.store_notifications(
        tracker.Listing(
            SITE + tracker.NOTIFICATIONS,
            [("First", rows[:7000]), ("Second", rows[7000:])],
            {},
            "test.invalid/1",
            {row.download: f"/clear/{row.number}" for row in rows},
        )
    )
    cache.db.close()
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat)
    settings.setValue("site", SITE)
    settings.setValue("tabOrder", ["Status", "Notifications"])
    settings.setValue("activeTab", active)
    monkeypatch.setattr(app, "QSettings", lambda *args: settings)
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
    notifications = Mock(wraps=tracker.cached_notifications)
    monkeypatch.setattr(tracker, "cached_notifications", notifications)
    window = app.Window()
    qtbot.addWidget(window)
    page = window.notifications
    assert page.view.count() == 0
    window.show()
    if active == "Status":
        notifications.assert_not_called()
        window.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: page.view.model().rowCount() == 7500)
    assert page.count_label.text() == "7,500 torrents"
    assert page.collection.count() == 3
    bar = page.view.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: 7499 // 64 in page.view.model().pages)
    page.title_filter.setText("Notice 7500")
    assert not page.view.numbers[7500].isHidden()
    assert page.view.model().rowCount() == 1
    page.title_filter.clear()
    assert not page.view.numbers[7500].isHidden()
    assert not page.view.numbers[256].isHidden()
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: 7500 in page.view.visible_numbers())
    assert not page.view.numbers[7500].isHidden()
    page.collection.setCurrentText("Second")
    assert page.count_label.text() == "500 torrents"
    assert page.view.count() == 500
    page.sort_order.setCurrentText("Title Z–A")
    assert page.item_id(page.view.item(0)) == 7500
    assert not page.view.numbers[7001].isHidden()
    page.view.numbers[7500].setSelected(True)
    page.sort_order.setCurrentText("Tracker order")
    assert not page.view.numbers[7500].isHidden()
    assert page.view.numbers[7500].isSelected()
    assert page.view.count() == 500
    page.sort_order.setCurrentText("Title Z–A")
    page.open_collection()
    group = window.tabs.currentWidget()
    assert group.view.count() == 500
    assert group.count_label.text() == "500 torrents"
    page.cleared({"/clear/7500"})
    assert group.count_label.text() == "499 torrents"
    assert page.collection.currentText() == "Second"
    assert page.count_label.text() == "499 torrents"
    assert page.view.count() == 499
    assert page.item_id(page.view.item(0)) == 7499
    group.view.selectAll()
    assert len(group.selected()) == 499
    window.tabs.setCurrentWidget(window.status_page)
    window.tabs.setCurrentWidget(page)
    notifications.assert_called_once()
    session.assert_not_called()


def test_incremental_bookmark_scan(tmp_path, monkeypatch):
    cache = app.Cache(app.cache_path())
    client = Mock()
    data = listing(client, Mock())
    cache.store_bookmarks(
        "test.invalid/1",
        [data.rows[0], replace(data.rows[0], number=124)],
    )
    cache.store_bookmarks("other.invalid/1", [replace(data.rows[0], number=125)])
    client.get.reset_mock()
    client.get.side_effect = [
        Mock(url=SITE + tracker.BOOKMARKS, content=HTML.replace(b"123", b"125")),
        Mock(
            url=SITE + "/bookmarks.php?page=2",
            content=HTML.replace(b"?page=2", b"?page=3"),
        ),
    ]
    monkeypatch.setattr(tracker, "sleep", Mock())
    result = tracker.scan_pages(client, SITE, cache, Mock())
    assert client.get.call_count == 2
    assert [row.number for row in result.rows] == [125, 123, 124]
    assert result.rows[0].cover == data.rows[0].cover
    assert result.rows[0].download.endswith("id=125")
    cache.db.close()
    cache = app.Cache(app.cache_path())
    assert tracker.cached_bookmarks(SITE, cache) == result
    client.get.side_effect = [
        Mock(url=SITE + tracker.BOOKMARKS, content=HTML.replace(b"123", b"125"))
    ]
    assert tracker.scan_pages(client, SITE, cache, Mock()) == result
    assert client.get.call_count == 3
    cache.remove_bookmarks("test.invalid/1", [result.rows[1]])
    assert [row.number for row in cache.bookmark_rows("test.invalid")] == [125, 124]
    assert [row.number for row in cache.bookmark_rows("other.invalid")] == [125]


def test_independent_groups_across_restarts(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "groups.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))

    def launch(reverse):
        window = app.Window()
        qtbot.addWidget(window)
        window.show()
        qtbot.waitUntil(lambda: not window.activity.active)
        collages = window.by_kind("Collages")
        notices = window.notifications
        for page, offset in [(collages, 10), (notices, 20)]:
            groups = [
                (name, [tracker.Torrent(name, "1 GiB", "2", "3", f"/get/{n}", "", n)])
                for n, name in enumerate(["First", "Second"], offset)
            ]
            if reverse:
                groups.reverse()
            page.render(
                tracker.Listing(window.site(), groups, {}),
                cached_details={} if page is notices else None,
            )
        return window, collages, notices

    first, c, n = launch(False)
    c.collection.setCurrentText("Second")
    n.collection.setCurrentText("First")
    c.sort_order.setCurrentText("Title Z–A")
    n.sort_order.setCurrentText("Largest first")
    c.status_filter.setCurrentText("Bookmarked")
    first.close()
    second, c, n = launch(True)
    assert (c.collection.currentText(), n.collection.currentText()) == (
        "Second",
        "First",
    )
    assert list(c.view.numbers) == [11]
    assert list(n.view.numbers) == [20]
    n.collection.setCurrentIndex(0)
    assert c.collection.currentText() == "Second"
    assert c.status_filter.currentText() == "Bookmarked"
    assert c.sort_order.currentText() == "Title Z–A"
    second.close()
    third, c, n = launch(False)
    assert c.collection.currentText() == "Second" and list(c.view.numbers) == [11]
    assert n.collection.currentText() == "All notifications"
    assert set(n.view.numbers) == {20, 21}
    assert n.sort_order.currentText() == "Largest first"
    c.collection.setCurrentIndex(0)
    third.close()
    fourth, c, n = launch(True)
    assert c.collection.currentText() == "All subscribed collages"
    assert set(c.view.numbers) == {10, 11}
    assert n.collection.currentText() == "All notifications"
    fourth.close()


@pytest.mark.parametrize("layout", ["Grid", "Masonry"])
def test_saved_filters_and_local_clear(qtbot, monkeypatch, tmp_path, layout):
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "state.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(app.CachedGrid, "restore", Mock())
    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))
    rows = [
        tracker.Torrent(str(n), "1 GiB", "4", "1", None, None, n) for n in (10, 11, 12)
    ]

    def launch():
        w = app.Window()
        qtbot.addWidget(w)
        w.show()
        qtbot.waitUntil(lambda: not w.activity.active)
        w.details.delay.setInterval(60000)
        b, n = w.pages[0], w.notifications
        for p in (b, n):
            p.add_rows(rows[:2], index_missing=False)
            p.add_rows(rows[2:], index_missing=False)
        return w, b, n

    w, b, n = launch()
    w.tabs.setCurrentWidget(b)
    b.layout_mode.setCurrentText(layout)
    b.select_mode.click()
    b.hide_grabbed.click()
    b.sort_order.setCurrentText("Title Z–A")
    b.title_filter.setText("1")
    b.size_filter.select_large()
    b.tags.toggle("include")
    b.tags.toggle("exclude", True)
    b.tags.toggle("only", True)
    b.tags.toggle("only")
    w.tags_dock.scope.setCurrentIndex(2)
    w.tags_dock.search.setText("query")
    w.tabs.setCurrentWidget(n)
    n.sort_order.setCurrentText("Title A–Z")
    n.title_filter.setText("12")
    w.tags_dock.scope.setCurrentIndex(1)
    w.close()

    w, b, n = launch()
    assert w.tags_dock.scope.currentIndex() == 1
    w.tabs.setCurrentWidget(b)
    assert b.title_filter.text() == "1" and b.select_mode.isChecked()
    assert (b.tags.included, b.tags.excluded, b.tags.exclusive) == (
        {"include"},
        {"exclude"},
        "only",
    )
    assert b.layout_mode.currentText() == layout
    assert all(item.isHidden() for item in b.view.numbers.values())
    b.size_filter.clear()
    b.update_tags(w.site(), 11, ["only"])
    assert not b.view.numbers[11].isHidden()
    b.title_filter.setText("absent")
    b.clear_filters_button.click()
    assert not b.hide_grabbed.isChecked() and not b.hide_snatched.isChecked()
    assert not b.tags.active_names() and not w.tags_dock.clear.isEnabled()
    assert (
        w.tags_dock.scope.currentIndex() == 2 and w.tags_dock.search.text() == "query"
    )
    assert [b.item_id(b.view.item(i)) for i in range(3)] == [12, 11, 10]
    assert not any(item.isHidden() for item in b.view.numbers.values())
    assert n.title_filter.text() == "12"
    for page, count in [(b, 2), (n, 1)]:
        w.tabs.setCurrentWidget(page)
        assert not page.selected()
        page.clear_filters_button.click()
        page.view.doItemsLayout()
        for i in (0, 1):
            qtbot.mouseClick(
                page.view.viewport(),
                Qt.LeftButton,
                pos=page.view.visualItemRect(page.view.item(i)).center(),
            )
        assert len(page.selected()) == count
    b.select_mode.click()
    w.close()
    w, b, n = launch()
    assert (
        not b.select_mode.isChecked()
        and not b.title_filter.text()
        and not b.tags.active_names()
    )
    assert b.tags.query == "query" and b.tags.scope == 2
    assert not b.hide_grabbed.isChecked() and not b.hide_snatched.isChecked()
    assert (
        b.sort_order.currentText() == "Title Z–A"
        and n.sort_order.currentText() == "Title A–Z"
    )
    w.close()


def test_individual_grid_preferences(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(
        app,
        "QSettings",
        lambda *args: QSettings(str(tmp_path / "views.ini"), QSettings.IniFormat),
    )
    monkeypatch.setattr(
        status, "fetch_status", lambda report: ("Online", "Now", [], [])
    )
    monkeypatch.setattr(app.CachedGrid, "restore", Mock())
    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))
    rows = [
        tracker.Torrent(str(n), "1 GiB", "4", "1", None, None, n) for n in (10, 11, 12)
    ]

    def launch():
        w = app.Window()
        qtbot.addWidget(w)
        w.show()
        qtbot.waitUntil(lambda: not w.activity.active)
        for p in (w.pages[1], w.notifications, w.by_kind("Top 10")):
            if p.kind == "Top 10":
                p.limit.setValue(3)
            p.render(tracker.Listing(w.site(), [("A/B", rows), ("A", rows)], {}))
        return w

    def open_group(w, kind, title):
        parent = w.by_kind(kind)
        parent.collection.setCurrentText(title)
        parent.open_collection()
        return w.tabs.currentWidget()

    w = launch()
    choices = [
        ("Collages", "A/B"),
        ("Collages", "A"),
        ("Notifications", "A"),
        ("Top 10", "A"),
    ]
    for i, (kind, title) in enumerate(choices):
        tab = open_group(w, kind, title)
        tab.title_filter.setText(str(i))
        tab.sort_order.setCurrentIndex(3 + i % 2)
        tab.select_mode.setChecked(i % 2 == 1)
        if i < 3:
            w.close_tab(tab)
    w.close()
    w = launch()
    for i in reversed(range(4)):
        tab = open_group(w, *choices[i])
        assert tab.title_filter.text() == str(i)
        assert tab.select_mode.isChecked() == bool(i % 2)
        assert tab.sort_order.currentIndex() == 3 + i % 2
        assert not w.by_kind(choices[i][0]).title_filter.text()
        tab.clear_filters_button.click()
        assert tab.item_id(tab.view.item(0)) == (12 if i % 2 else 10)
        w.close_tab(tab)
        assert not open_group(w, *choices[i]).title_filter.text()
    w.close()


def test_install_veto_leaves_no_installer(tray_window, monkeypatch, tmp_path):
    window = tray_window
    monitor = Mock()
    window.monitor = monitor
    monkeypatch.setattr(QApplication, "exit", Mock())
    monkeypatch.setattr(
        window.preferences, "can_close", Mock(side_effect=[False, True])
    )
    assert not window.request_shutdown(tmp_path / "setup.exe")
    monitor.assert_not_called()
    assert window.shutdown is None and window.isVisible()
    assert window.close()
    assert not window.request_shutdown(tmp_path / "setup.exe")
    monitor.assert_called_once_with(None)
    QApplication.exit.assert_called_once()


def test_shutdown_wakes_paused_and_cancels_queued(tray_window):
    from threading import Event

    window = tray_window
    started = Event()
    resume = Event()

    def waiting(report):
        started.set()
        assert resume.wait(10)
        assert running.ready.wait(2)

    running = app.Job(window, window.activity)
    running.start("Download images", waiting, None)
    assert started.wait(2)
    running.set_paused(True)
    queued = app.Job(window, window.activity)
    operation = Mock()
    queued.start("Queued request", operation, None)
    assert window.close()
    assert running.cancelled and running.ready.is_set()
    assert queued.future.cancelled()
    assert "Download images" in window.shutdown.pending().values()
    resume.set()
    running.future.result(timeout=3)
    operation.assert_not_called()


def test_shutdown_wait_times_are_independent(tray_window, monkeypatch):
    from empremote import shutdown

    clock = Mock(return_value=1000)
    monkeypatch.setattr(shutdown, "ticks", clock)
    observer = shutdown.Shutdown(tray_window, None, Mock())
    observer.report("Stopping", {"a": "Indexing"})
    clock.return_value = 3000
    observer.report("Waiting", {"a": "Indexing", "b": "Downloading"})
    assert observer.started == {"a": 1000, "b": 3000}
    clock.return_value = 4500
    observer.report("Waiting", {"b": "Downloading"})
    assert observer.started == {"b": 3000}
