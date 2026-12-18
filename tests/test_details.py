from contextlib import nullcontext
from dataclasses import asdict
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QPushButton, QTabBar

from empremote import app, details, status, tracker

SITE = "https://test.invalid"
PAGE = b"""
<div class="details"><h2>Demo</h2></div>
<input name="auth" value="private">
<div id="coverimage"><img src="/cover.jpg"></div>
<table class="boxstat"><tr><td>Example <span class="time">Today</span></td></tr></table>
<table><tr class="group_torrent" id="torrent42">
<td><div class="cats_icon">Movie</div></td><td>Demo</td><td>1 GiB</td><td>20</td><td>12</td><td>3</td></tr></table>
<table><tr><td class="filetypes"><span title="Video"></span><span title="Text"></span></td></tr></table>
<table id="collages"><tr><td><a>One, Two</a><a>Three</a></td></tr></table>
<div id="files_42"><table><tr><td>Sample</td><td>1 GiB</td></tr></table></div>
<div id="descbox"><div class="body"><strong>Description</strong><img class="scale_image" src="/first.jpg">
<blockquote><a href="https://img.invalid/test.png"><img class="scale_image" data-src="/second.jpg"></a></blockquote></div></div>"""


@pytest.mark.parametrize("has_cover", [True, False])
def test_lookup(monkeypatch, tmp_path, has_cover):
    cache = app.Cache(tmp_path / "details.duckdb")
    client = Mock()
    page = (
        PAGE
        if has_cover
        else PAGE.replace(b'<div id="coverimage"><img src="/cover.jpg"></div>', b"")
    )
    client.get.return_value = Mock(
        url=SITE + "/torrents.php?id=17", status=200, body=lambda: page
    )
    client.post.return_value = Mock(status=200, json=lambda: [{"name": "demo"}])
    monkeypatch.setattr(details, "session", lambda: nullcontext(client))
    monkeypatch.setattr(details, "sleep", Mock())
    number = details.torrent_id(SITE + "/torrents.php?id=17#torrent42")
    assert number == details.torrent_id("17") == 17
    data = details.lookup(cache, SITE, number, False, report=Mock())
    assert data.cover == (SITE + "/cover.jpg" if has_cover else None)
    assert client.post.call_args.kwargs["form"] == {"groupid": "17", "auth": "private"}
    assert data.properties["Tags"] == ["demo"]
    assert data.properties["Files"] == ["Video", "Text"]
    assert data.properties["Collages"] == ["One, Two", "Three"]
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
        {"Size": "1 GiB", "Tags": ["demo"]},
        [SITE + "/image.jpg"],
        "**Hello**",
        [["Demo", "1 GiB"]],
    )
    win.cache.store_details(win.site(), 17, asdict(data))
    for url in [data.cover, *data.links]:
        win.cache.store_thumbnail(url, b"P6\n1 1\n255\nabc")
    return win


def test_property_groups(window, monkeypatch):
    clipboard = Mock()
    monkeypatch.setattr("empremote.torrents.QApplication.clipboard", lambda: clipboard)
    tree = window.details.properties
    data = details.Details(**window.cache.details(window.site(), 17))
    title = "Collection, " + "long name " * 10
    data.properties.update(Files=["Video"], Tags=["blue", "green"], Collages=[title])
    tree.populate(data, show_title=True)
    rows = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    assert [row.text(0) for row in rows] == [
        "Title",
        "Size",
        "Tags",
        "File types",
        "Collages",
        "Links",
        "Extensions",
        "Files",
    ]
    for group in [*rows[2:6], rows[7]]:
        assert group.isExpanded()
        assert group.text(1) == str(group.childCount())
    assert rows[2].child(1).text(0) == "Tag 2"
    assert rows[2].child(1).text(1) == "green"
    assert rows[4].child(0).toolTip(1) == title
    assert rows[5].child(0).text(1) == data.links[0]
    assert rows[6].text(1) == "No extension × 1"
    assert rows[7].child(0).text(1) == "Demo  (1 GiB)"
    tree.setCurrentItem(rows[4].child(0))
    tree.copy_value()
    clipboard.setText.assert_called_once_with(title)
    tree.populate(
        details.Details(18, "Next", None, {"Tags": []}, [], "", []), show_title=True
    )
    assert tree.topLevelItemCount() == 1
    assert tree.topLevelItem(0).text(1) == "Next"


def test_file_folders_and_extension_counts(window, monkeypatch):
    clipboard = Mock()
    monkeypatch.setattr("empremote.torrents.QApplication.clipboard", lambda: clipboard)
    tree = window.details.properties
    files = [
        ["File Name", "Size"],
        ["Images/Set/a.JPG", "1 MiB"],
        ["Audio/Set/a.mp3", "2 MiB"],
        ["Images/b.jpg", "3 MiB"],
        ["notes.txt", "1 KiB"],
    ]
    tree.populate(
        details.Details(17, "Demo", None, {}, [], "", files), show_title=False
    )
    assert tree.topLevelItem(0).text(1) == "JPG × 2, MP3 × 1, TXT × 1"
    group = tree.topLevelItem(1)
    assert group.text(1) == "4"
    images, audio, notes = [group.child(i) for i in range(3)]
    assert images.text(1) == "Images/  (2)"
    assert audio.text(1) == "Audio/  (1)"
    assert notes.text(1) == "notes.txt  (1 KiB)"
    assert not images.isExpanded()
    images.setExpanded(True)
    assert not audio.isExpanded()
    subset = images.child(0)
    assert subset.text(1) == "Set/  (1)"
    assert not subset.isExpanded()
    subset.setExpanded(True)
    leaf = subset.child(0)
    assert leaf.text(1) == "a.JPG  (1 MiB)"
    assert leaf.toolTip(1) == "Images/Set/a.JPG  (1 MiB)"
    tree.setCurrentItem(leaf)
    tree.copy_value()
    clipboard.setText.assert_called_once_with(leaf.toolTip(1))


def test_open_without_cover(window, qtbot):
    data = window.cache.details(window.site(), 17)
    data["cover"] = None
    window.cache.store_details(window.site(), 17, data)
    window.open_torrent(17)
    qtbot.waitUntil(lambda: window.details.data is not None)
    assert window.details.cover.isHidden()
    assert not window.details.loader.isActive()
    assert window.tabs.currentWidget().body.toPlainText() == "Hello"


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


def test_automatic_bookmark_scan(window, qtbot, monkeypatch):
    page = window.pages[0]
    site = window.site()
    fetched = []
    indexed = []

    def read_page(client, url, kind, report):
        fetched.append(url)
        number = len(fetched)
        pages = (
            {"Next >": f"?page={number + 1}", "Last >>": "?page=3"}
            if number < 3
            else {}
        )
        ids = [[17], [17, 18], [18, 19]][number - 1]
        rows = [tracker.Torrent(str(i), "", "", "", "", "", i) for i in ids]
        report("Reading bookmarks", 3, 5)
        return tracker.Listing(
            url, rows, pages, {}, tracker.urlsplit(site).hostname + "/1"
        ), number

    def get_torrent(number, host, *, report, open_session):
        indexed.append(number)
        report("Reading properties", 2, 4)
        return details.Details(number, str(number), "", {"Tags": []}, [], "", [])

    monkeypatch.setattr(tracker, "session", nullcontext)
    monkeypatch.setattr(tracker, "read_page", read_page)
    monkeypatch.setattr(tracker, "sleep", Mock())
    monkeypatch.setattr(details, "get_torrent", get_torrent)
    window.tabs.setCurrentWidget(page)
    assert not page.toolbar.isEnabled()
    qtbot.waitUntil(lambda: page.view.count() == 3)
    assert [page.item_id(page.view.item(i)) for i in range(3)] == [17, 18, 19]
    assert page.count_label.text() == "3 bookmarks"
    assert window.connection.isEnabled()
    qtbot.waitUntil(lambda: page.index_position == 2)
    assert fetched == [
        site + tracker.BOOKMARKS,
        site + "/bookmarks.php?page=2",
        site + "/bookmarks.php?page=3",
    ]
    assert indexed == [18, 19]
    assert {i for i, _ in window.cache.history(site)} == {17, 18, 19}
    assert "3 unique bookmarks  3/3" in window.activity.log.toPlainText()


def test_parallel_detail_index(window, qtbot, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    gates = {21: Event(), 22: Event()}
    cookies = {}

    class Tracker(BaseHTTPRequestHandler):
        def do_GET(self):
            number = details.torrent_id(self.path)
            cookies[number] = self.headers["Cookie"]
            gates[number].wait(15)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(PAGE)

        def do_POST(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'[{"name":"parallel"}]')

    profile = Mock()
    profile.storage_state.return_value = {
        "cookies": [
            {
                "name": "session",
                "value": "fixture",
                "domain": "127.0.0.1",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
            }
        ],
        "origins": [],
    }
    monkeypatch.setattr(details, "session", lambda: nullcontext(profile))
    monkeypatch.setattr(details, "sleep", Mock())
    dock = window.activity
    with ThreadingHTTPServer(("127.0.0.1", 0), Tracker) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        window.host.setCurrentText(f"http://127.0.0.1:{server.server_port}")
        window.preferences.index_threads.setValue(2)
        window.preferences.save()
        page = window.pages[2]
        window.tabs.setCurrentWidget(page)
        page.render(grid_listing(window, [21, 22]))
        qtbot.waitUntil(lambda: len(cookies) == 2, timeout=10000)
        assert cookies == {21: "session=fixture", 22: "session=fixture"}
        profile.storage_state.assert_called_once()
        assert dock.progress.maximum() == 2
        for i in (1, 2):
            assert any(
                bar.isVisible()
                and f"Index torrent details · Worker {i}" in bar.format()
                for bar in dock.bars
            )
        window.preferences.index_threads.setValue(3)
        window.preferences.save()
        assert dock.index_pool_size == 2
        gates[22].set()
        qtbot.waitUntil(lambda: page.index_position == 1, timeout=5000)
        assert page.tags.index["parallel"] == {22}
        assert dock.progress.value() == 1
        gates[21].set()
        qtbot.waitUntil(lambda: not page.index_job.isActive(), timeout=5000)
        server.shutdown()
    assert page.tags.index["parallel"] == {21, 22}
    assert dock.index_pool_size == 3
    assert (dock.pool_size, dock.image_pool_size) == (1, 4)


def test_single_page_index_stops_on_tracker_change(window, qtbot, monkeypatch):
    page = window.pages[0]
    rows = [
        tracker.Torrent(str(i), "", "", "", "", SITE + "/cover", i) for i in (18, 19)
    ]
    fetch = Mock(return_value=details.Details(18, "Demo", "", {"Tags": []}, [], "", []))
    monkeypatch.setattr(details, "get_torrent", fetch)
    page.render(tracker.Listing(window.site(), rows, {}, {}))
    window.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: page.index_position == 1)
    window.host.setCurrentText(SITE)
    assert not page.index_job.isActive()
    assert page.count_label.text() == "0 bookmarks"
    assert "[Index bookmark details] Cancelled" in window.activity.log.toPlainText()
    fetch.assert_called_once()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_open_from_list(window, qtbot, index):
    w = window
    tab = w.pages[index]
    row = tracker.Torrent(
        "Demo", "1 GiB", "3", "2", "/download", "https://test.invalid/cover", 17
    )
    rows = [("Collection", [row])] if index == 1 else [row]
    tab.render(tracker.Listing(SITE, rows, {}, {}))
    w.tabs.setCurrentWidget(tab)
    item = tab.view.item(0) if index != 1 else tab.view.topLevelItem(0)
    if index == 1:
        item = item.child(0)
    tab.view.setCurrentItem(item)
    qtbot.waitUntil(lambda: w.details.data is not None)
    assert w.details.data.number == 17
    stale = w.details.generation
    if index != 1:
        tab.view.itemDoubleClicked.emit(item)
    else:
        tab.view.itemDoubleClicked.emit(item, 0)
    assert w.tabs.currentWidget().number == 17
    w.tabs.setCurrentWidget(w.status_page)
    w.details.receive(stale, None)
    assert w.details.data is None


def grid_listing(window, numbers):
    rows = [
        tracker.Torrent(str(n), "1 GiB", "2", "0", f"/get/{n}", "", n) for n in numbers
    ]
    return tracker.Listing(window.site(), rows, {}, {})


def cache_tags(window, number, tags):
    data = details.Details(
        number, str(number), SITE + "/cover", {"Tags": tags}, [], "", []
    )
    window.cache.store_details(window.site(), number, asdict(data))


@pytest.mark.parametrize("grid_type", [app.Bookmarks, app.Collage, app.Search])
def test_grid_sort(window, grid_type, qtbot):
    page = grid_type(window)
    qtbot.addWidget(page)
    listing = grid_listing(window, [30, 31, 32])
    a, b, c = listing.rows
    a.title, b.title, c.title = "beta", "Alpha", "charlie"
    a.size, b.size, c.size = "900 MiB", "1 TB", "25 GB"
    a.uploaded = "Jan 01 2026, 01:00"
    data = details.Details(
        32, c.title, "", {"Tags": [], "Uploaded": "Dec 31 2025, 22:00"}, [], "", []
    )
    window.cache.store_details(window.site(), 32, asdict(data))
    page.render(listing)

    def order(label):
        page.sort_order.setCurrentText(label)
        return [page.item_id(page.view.item(i)) for i in range(page.view.count())]

    page.view.numbers[30].setSelected(True)
    page.size_filter.checks[500, 1000].click()
    assert order("Size · Largest first") == [31, 32, 30]
    assert [i.number for i in page.selected()] == [30]
    assert page.view.numbers[31].isHidden()
    assert not page.view.numbers[30].isHidden()
    page.size_filter.clear()
    assert order("Size · Smallest first") == [30, 32, 31]
    assert order("Title · A–Z") == [31, 30, 32]
    assert order("Title · Z–A") == [32, 30, 31]
    assert order("Uploaded · Newest first") == [30, 32, 31]
    assert order("Uploaded · Oldest first") == [32, 30, 31]
    data.number = 31
    data.properties["Uploaded"] = "Jan 01 2026, 00:01"
    page.advance_index((data, False))
    assert order("Uploaded · Oldest first") == [32, 31, 30]
    order("Size · Largest first")
    page.add_rows(grid_listing(window, [33]).rows, prepend=True)
    page.add_rows(grid_listing(window, [34]).rows, prepend=True, offset=1)
    assert order("Size · Largest first") == [31, 32, 33, 34, 30]
    assert order("Tracker order") == [33, 34, 30, 31, 32]


def test_grid_selection_with_filter(window):
    page = window.pages[0]
    page.render(grid_listing(window, [11, 20, 31]))
    page.title_filter.setText("1")
    buttons = {b.text(): b for b in page.findChildren(QPushButton)}
    page.select_mode.click()
    page.view.numbers[11].setSelected(True)
    buttons["Invert Selection"].click()
    assert [row.number for row in page.selected()] == [31]
    buttons["Select All"].click()
    assert {row.number for row in page.selected()} == {11, 31}
    buttons["Select None"].click()
    assert not page.selected()


def test_grid_size_filter(window, qtbot):
    page = window.pages[0]
    sizes = [
        "499.9 MB",
        "500 MB",
        "500 MiB",
        "1,024 MiB",
        "4.99 GB",
        "5 GB",
        "10 GB",
        "25 GB",
        "50 GB",
        "100 GB",
        "250 GB",
        "500 GB",
        "0.95 TiB",
        "1 TB",
        "2.5 TiB",
    ]
    listing = grid_listing(window, range(1, len(sizes) + 1))
    for row, size in zip(listing.rows, sizes, strict=True):
        row.size = size
    page.render(listing)
    page.view.selectAll()

    def visible():
        return {n for n, item in page.view.numbers.items() if not item.isHidden()}

    groups = [{1}, {2, 3}, {4, 5}, {6}, {7}, {8}, {9}, {10}, {11}, {12}, {13, 14, 15}]
    sizes_button = page.size_filter
    for check, expected in zip(sizes_button.checks.values(), groups, strict=True):
        sizes_button.clear()
        check.click()
        assert visible() == expected
    assert not page.download.isEnabled()
    page.add_rows(grid_listing(window, [16]).rows, prepend=True)
    assert visible() == {13, 14, 15}
    menu = sizes_button.menu()
    menu.popup(sizes_button.mapToGlobal(sizes_button.rect().bottomLeft()))
    qtbot.waitUntil(menu.isVisible)
    small = sizes_button.checks[1000, 5000]
    qtbot.mouseClick(small, Qt.LeftButton)
    assert menu.isVisible()
    assert visible() == {4, 5, 13, 14, 15, 16}
    assert sizes_button.text() == "2 size ranges"
    menu.close()
    actions = {action.text(): action for action in menu.actions()}
    actions["25 GB and up"].trigger()
    assert sizes_button.text() == "25 GB and up"
    assert visible() == set(range(8, 16))
    actions["All sizes"].trigger()
    assert visible() == set(range(1, 17))
    small.click()
    assert visible() == {4, 5, 16}
    page.title_filter.setText("16")
    assert visible() == {16}
    page.render(listing)
    assert sizes_button.text() == "All sizes"
    assert visible() == set(range(1, len(sizes) + 1))


def test_grid_title_filter(window):
    page = window.pages[0]
    cache_tags(window, 18, ["blue"])
    listing = grid_listing(window, [17, 18])
    listing.rows[0] = tracker.Torrent("Demo Film", "", "", "", "", "", 17)
    page.render(listing)
    page.view.selectAll()
    page.title_filter.setText("MO f")
    assert page.selected() == listing.rows[:1]
    assert page.view.numbers[18].isHidden()
    page.add_rows(grid_listing(window, [19]).rows, prepend=True)
    assert page.view.numbers[19].isHidden()
    page.tags.toggle("blue", False)
    assert all(item.isHidden() for item in page.view.numbers.values())
    assert not page.download.isEnabled()
    page.title_filter.clear()
    assert not page.view.numbers[18].isHidden()
    assert page.view.numbers[17].isHidden()
    page.title_filter.setText("demo")
    page.render(listing)
    assert not page.title_filter.text()
    assert not page.view.numbers[18].isHidden()


def test_shared_grid_tags(window, qtbot):
    cache_tags(window, 18, ["blue", "demo", "blue"])
    cache_tags(window, 19, ["blue"])
    page, _, search = window.pages
    page.render(grid_listing(window, [17, 18, 18, 19]))
    window.tabs.setCurrentWidget(page)
    tags = page.tags
    qtbot.waitUntil(lambda: len(page.tags.indexed) == 3)
    assert tags.index == {"demo": {17, 18}, "blue": {18, 19}}
    assert tags.items["blue"].text() == "blue (2)"

    def visible():
        return [n for n, item in page.view.numbers.items() if not item.isHidden()]

    def click(name, modifier=Qt.NoModifier):
        rect = tags.list.visualItemRect(tags.items[name])
        qtbot.mouseClick(
            tags.list.viewport(), Qt.LeftButton, modifier, pos=rect.center()
        )

    page.view.selectAll()
    tags.search.setText("BLU")
    assert tags.items["demo"].isHidden()
    assert tags.summary.text() == "1"
    assert visible() == [17, 18, 19]
    click("blue")
    assert visible() == [18, 19]
    assert [row.number for row in page.selected()] == [18, 19]
    tags.search.clear()
    click("demo")
    assert visible() == [18]
    click("demo", Qt.ControlModifier)
    assert visible() == [19]
    assert not page.download.isEnabled()
    tags.invert.click()
    assert visible() == [17]
    tags.clear.click()
    assert visible() == [17, 18, 19]
    click("demo", Qt.ControlModifier)
    assert visible() == [19]
    qtbot.keyClick(tags.list, Qt.Key_Space, Qt.ControlModifier)
    assert visible() == [17, 18, 19]
    click("blue", Qt.ControlModifier)
    cache_tags(window, 20, ["green", "demo"])
    page.add_rows(grid_listing(window, [19, 20]).rows, prepend=True)
    assert len(page.tags.indexed) == 4
    assert visible() == [17, 20]
    tags.clear.click()
    click("demo")
    assert visible() == [17, 18, 20]
    assert tags.items["demo"].text() == "demo (3)  (included)"

    search.render(grid_listing(window, [19]))
    window.tabs.setCurrentWidget(search)
    qtbot.waitUntil(lambda: len(search.tags.indexed) == 1)
    assert search.tags.index == {"blue": {19}}
    assert not search.view.item(0).isHidden()
    assert search.view.pending[19] == SITE + "/cover"
    assert not hasattr(search, "remove")
    search.render(grid_listing(window, [17]))
    qtbot.waitUntil(lambda: len(search.tags.indexed) == 1)
    assert search.tags.index == {"demo": {17}}
    window.tabs.setCurrentWidget(page)
    assert visible() == [17, 18, 20]
    window.host.setCurrentText(SITE)
    assert not page.tags.index and not search.tags.index
    assert not tags.included


def test_collage_grid(window, qtbot):
    collages = window.pages[1]
    rows = grid_listing(window, [17]).rows
    collages.render(tracker.Listing(window.site(), [("Collection", rows)], {}, {}))
    window.tabs.setCurrentWidget(collages)
    collages.view.itemDoubleClicked.emit(collages.view.topLevelItem(0), 0)
    grid = window.tabs.currentWidget()
    assert isinstance(grid, app.TorrentGrid)
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Collection"
    qtbot.waitUntil(lambda: grid.tags.index == {"demo": {17}})
    grid.view.selectAll()
    assert grid.selected() == rows
    assert grid.download.isEnabled()
    grid.view.itemDoubleClicked.emit(grid.view.item(0))
    assert window.tabs.currentWidget().number == 17
    window.close_tab(grid)
    assert window.tabs.indexOf(grid) == -1


def test_replaced_grid_discards_inflight_details(window, qtbot, monkeypatch):
    from threading import Event

    started = Event()
    release = Event()

    def fetch(number, site, *, report, open_session):
        started.set()
        release.wait(timeout=3)
        return details.Details(
            number, "Old", SITE + "/cover", {"Tags": ["old"]}, [], "", []
        )

    monkeypatch.setattr(details, "get_torrent", fetch)
    search = window.pages[2]
    window.tabs.setCurrentWidget(search)
    search.render(grid_listing(window, [21]))
    qtbot.waitUntil(started.is_set)
    search.render(grid_listing(window, [17]))
    release.set()
    qtbot.waitUntil(lambda: len(search.tags.indexed) == 1)
    assert search.tags.index == {"demo": {17}}
    assert list(search.view.numbers) == [17]


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_favourites_menu(window, qtbot, monkeypatch, mode):
    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    page.view.populate(grid_listing(window, [17, 18, 19]).rows)
    start = Mock()
    monkeypatch.setattr(window.job, "start", start)
    view = page.view
    view.item(0).setSelected(True)
    view.item(1).setSelected(True)
    for index, label, numbers in [
        (0, "Add to Favourites", [17, 18]),
        (2, "Remove from Favourites", [19]),
    ]:
        pos = view.visualItemRect(view.item(index)).center()
        qtbot.mouseClick(view.viewport(), Qt.RightButton, pos=pos)
        view.customContextMenuRequested.emit(pos)
        assert page.favourites.isVisible()
        action = next(a for a in page.favourites.actions() if a.text() == label)
        action.trigger()
        page.favourites.hide()
        _, operation, receive = start.call_args.args
        assert operation.func is tracker.change_favourites
        assert [row.number for row in operation.args[1]] == numbers
        assert operation.args[2] == ("add" if index == 0 else "remove")
        assert receive == window.pages[0].scanned


def test_cover_layouts(window, qtbot):
    from PySide6.QtGui import QIcon, QPixmap

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    view = page.view
    view.setFixedSize(500, 340)
    view.populate(grid_listing(window, [17, 18, 19]).rows)
    first, second, third = (view.item(i) for i in range(3))
    for item, height in zip((first, second, third), (200, 50, 100)):
        assert not item.text() and not item.toolTip()
        pixmap = QPixmap(100, height)
        pixmap.fill(Qt.red)
        item.setIcon(QIcon(pixmap))
    second.setSelected(True)
    rect = view.visualItemRect
    assert page.layout_mode.currentText() == "Grid"
    assert rect(first).size() == rect(second).size()
    assert rect(third).left() == rect(first).left()

    page.layout_mode.setCurrentText("Masonry")
    qtbot.waitUntil(lambda: rect(first).height() == 2 * rect(first).width())
    assert rect(third).left() == rect(second).left()
    assert rect(second).bottom() < rect(third).top() < rect(first).bottom()
    assert view.itemAt(rect(third).center()) is third
    assert (
        view.verticalScrollBar().maximum()
        == rect(first).height() - view.viewport().height()
    )
    first.setHidden(True)
    qtbot.waitUntil(lambda: rect(third).top() == 0)
    page.layout_mode.setCurrentText("Grid")
    assert rect(second).size() == rect(third).size()
    assert view.selectedItems() == [second]


def test_cached_covers_are_ready_together(window, qtbot, monkeypatch):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QPixmap

    from empremote import grid

    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.red)
    pixmap.save(buffer, "PNG")
    window.cache.store_thumbnail(SITE + "/cover", bytes(buffer.data()))
    cache_tags(window, 18, ["saved"])
    download = Mock()
    monkeypatch.setattr(grid, "image", download)
    search = window.pages[2]
    window.tabs.setCurrentWidget(search)
    search.view.setFixedSize(520, 350)
    search.render(grid_listing(window, [17, 18]))
    qtbot.waitUntil(lambda: not search.view.pending)
    assert all(not search.view.item(i).icon().isNull() for i in range(2))
    download.assert_not_called()


def test_refresh_then_fetch_entire_grid(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    page = window.pages[0]
    page.render(grid_listing(window, [17]))
    window.tabs.setCurrentWidget(page)
    page.view.setFixedSize(210, 130)
    next_page = Event()
    download = Event()
    account = tracker.urlsplit(window.site()).hostname + "/1"
    window.cache.store_bookmarks(account, page.listing.rows)

    def read_page(client, url, kind, report):
        if "page=2" in url:
            next_page.wait(3)
            ids, pages, number = [19, 20], {}, 2
        else:
            ids, pages, number = [18, 19], {"Next >": "?page=2"}, 1
        rows = grid_listing(window, ids).rows
        for row in rows:
            row.cover = SITE + f"/{row.number}"
        return tracker.Listing(url, rows, pages, {}, account), number

    data = b"P6\n1 1\n255\nabc"

    def open_image(url, timeout):
        download.wait(3)
        return nullcontext(Mock(status=200, read=lambda: data))

    request = Mock(side_effect=open_image)
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(tracker, "session", nullcontext)
    monkeypatch.setattr(tracker, "read_page", read_page)
    monkeypatch.setattr(tracker, "sleep", Mock())
    page.refresh_button.click()
    qtbot.waitUntil(lambda: page.view.count() == 3)
    assert not page.fetch_button.isEnabled()
    next_page.set()
    qtbot.waitUntil(lambda: page.fetch_button.isEnabled())
    assert page.footer.itemAt(2).widget() is page.fetch_button
    assert [page.item_id(page.view.item(i)) for i in range(4)] == [18, 19, 20, 17]
    assert not page.index_numbers
    qtbot.waitUntil(lambda: not page.view.numbers[17].icon().isNull())
    request.assert_not_called()
    page.title_filter.setText("18")
    page.fetch_button.click()
    qtbot.waitUntil(lambda: window.activity.progress.maximum() == 3)
    assert not page.fetch_button.isEnabled()
    download.set()
    qtbot.waitUntil(lambda: page.fetch_button.isEnabled())
    assert all(not item.icon().isNull() for item in page.view.numbers.values())
    assert window.cache.thumbnail(SITE + "/20") == data
    assert "[Fetch Images] Queued 3 of 4" in window.activity.log.toPlainText()
    page.fetch_button.click()
    assert not page.view.loader.isActive()
    assert request.call_count == 3


def test_fetch_images_resolves_missing_cover_urls(window, qtbot, monkeypatch):
    page = window.pages[0]
    page.listing = grid_listing(window, [18, 19])
    page.add_rows(page.listing.rows, index_missing=False)
    window.tabs.setCurrentWidget(page)

    def get_torrent(number, site, *, report, open_session):
        cover = SITE + "/cover" if number == 19 else None
        return details.Details(number, str(number), cover, {"Tags": []}, [], "", [])

    monkeypatch.setattr(details, "get_torrent", get_torrent)
    page.fetch_button.click()
    window.tabs.setCurrentWidget(window.status_page)
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert "No cover for torrent 18" in window.activity.log.toPlainText()
    assert not page.view.numbers[19].icon().isNull()


def test_parallel_image_workers(window, qtbot, monkeypatch):
    from threading import Event, get_ident

    from empremote import images
    from empremote.jobs import Job

    dock = window.activity
    page = window.pages[0]
    page.listing = grid_listing(window, range(20, 24))
    for row in page.listing.rows:
        row.cover = SITE + f"/{row.number}"
    page.add_rows(page.listing.rows, index_missing=False)
    window.tabs.setCurrentWidget(page)
    window.preferences.image_threads.setValue(2)
    window.preferences.save()
    general = Job(window, dock, background=True)
    release_general = Event()
    general.start("Busy", lambda report: release_general.wait(5), Mock())
    gates = [Event(), Event()]
    started = {}

    def open_image(url, timeout):
        number = int(url.rsplit("/", 1)[1])
        started[number] = get_ident()
        gates[number % 2].wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    monkeypatch.setattr(images, "urlopen", open_image)
    monkeypatch.setattr(images, "sleep", Mock())
    page.fetch_button.click()
    qtbot.waitUntil(lambda: len(started) == 2)
    assert len(set(started.values())) == 2
    assert general.future.running()
    overall, first, second = dock.bars[1:4]
    assert overall.maximum() == 4
    assert "Worker 1" in first.format() and "Worker 2" in second.format()
    assert first.maximum() == second.maximum() == 2
    window.preferences.image_threads.setValue(3)
    window.preferences.save()
    assert dock.image_pool_size == 2
    gates[0].set()
    qtbot.waitUntil(lambda: overall.value() == 2)
    assert not page.view.numbers[22].icon().isNull()
    assert page.view.numbers[21].icon().isNull()
    gates[1].set()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert all(not item.icon().isNull() for item in page.view.numbers.values())
    assert dock.image_pool_size == 3 and dock.pool_size == 1
    assert general.future.running()
    release_general.set()
    qtbot.waitUntil(lambda: not dock.active)


def test_parallel_fetch_reset_and_shared_cover(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    page = window.pages[0]
    listing = grid_listing(window, [20, 21])
    for row in listing.rows:
        row.cover = SITE + "/shared"
    page.listing = listing
    page.add_rows(listing.rows, index_missing=False)
    window.tabs.setCurrentWidget(page)
    release = Event()

    def open_image(url, timeout):
        release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    request = Mock(side_effect=open_image)
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    page.fetch_button.click()
    qtbot.waitUntil(lambda: request.called)
    page.reset()
    page.add_rows(grid_listing(window, [20]).rows, index_missing=False)
    release.set()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    request.assert_called_once()
    assert page.view.item(0).icon().isNull()
    assert "[Fetch Images] Cancelled" in window.activity.log.toPlainText()
