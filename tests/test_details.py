from contextlib import nullcontext
from dataclasses import asdict
from unittest.mock import Mock

import libtorrent as lt
import pytest
from PySide6.QtCore import QEvent, QSettings, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QHelpEvent
from PySide6.QtWidgets import QApplication, QPushButton, QTabBar, QToolTip

from empremote import app, auth, browser, details, status, tracker
from empremote.cache import key
from empremote.covers import decode_cover
from empremote.torrents import PropertyList

SITE = "https://test.invalid"


def test_lookup(monkeypatch, tmp_path):
    cache = app.Cache(tmp_path / "details.duckdb", minutes=0)
    number = details.torrent_id(SITE + "/torrents.php?id=17#torrent42")
    assert number == details.torrent_id("17") == 17
    item = tracker.Torrent(
        "Demo", "1 KiB", "12", "3", "/torrents.php?action=download&id=42", "", number
    )
    cache.store_sources(SITE, [item])
    client = Mock()
    client.get.return_value = Mock(
        headers={"content-disposition": "attachment"},
        status_code=200,
        content=torrent_file(),
    )
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    data = details.lookup(cache, SITE, number, report=Mock())
    assert data.title == "Demo Unicode ✓"
    assert data.properties["Seeders"] == "12"
    assert data.properties["Grabbed"] == "Yes"
    assert data.properties["Snatched"] == "Unknown"
    cache.clear("details", report=Mock())
    assert details.lookup(cache, SITE, number, report=Mock()) == data
    client.get.assert_called_once_with(
        SITE + item.download, timeout=30, allow_redirects=False
    )
    client.post.assert_not_called()
    assert cache.history(SITE) == [(17, data.title, True, True, None, False, 1, 2)]


def test_clear_listings_keeps_cached_files(tmp_path, monkeypatch):
    cache = app.Cache(tmp_path / "cache.duckdb")
    item = tracker.Torrent("Demo", "1 KiB", "3", "1", "/download", "", 17)
    cache.store_sources(SITE, [item])
    cache.store_torrent_by_key(key(SITE + item.download), torrent_file())
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
    assert cache.clear("torrent_sources", report=Mock())["torrent_sources"] == (0, 0)
    data = details.lookup(cache, SITE, 17, report=Mock())
    assert cache.history(SITE) == [(17, data.title, True, None, None, False, 1, 2)]
    assert cache.source_ids(SITE, [17]) == {17}
    cache.clear("torrent_files", report=Mock())
    assert cache.history(SITE) == []
    assert cache.source_ids(SITE, [17]) == set()
    session.assert_not_called()


def test_history_progress_stays_in_torrents_tab(window, qtbot):
    from threading import Event

    tab = window.torrents
    model = tab.model
    assert not tab.findChildren(app.QProgressDialog)
    assert not model.delay.isActive()
    assert model.progress.isHidden()

    # Hold the query until the delayed indicator appears.
    ready = Event()
    window.cache_pool.submit(ready.wait, 5)
    window.tabs.setCurrentWidget(tab)
    assert model.delay.isActive()
    window.tabs.setCurrentWidget(window.status_page)
    assert not model.delay.isActive()
    assert model.progress.isHidden()
    window.tabs.setCurrentWidget(tab)
    qtbot.waitUntil(model.progress.isVisible)
    assert not model.progress.isWindow()
    assert model.message.text() == "Counting torrents (1 of 2)"
    ready.set()
    qtbot.waitUntil(lambda: 0 in model.pages)
    assert model.progress.isHidden()
    assert not model.delay.isActive()


def test_history_pages_follow_scroll(window, qtbot):
    cache = window.cache
    site = window.site()
    cache.db.execute(
        """
        INSERT INTO torrent_sources
        SELECT ?, i, i::VARCHAR, '{}' FROM range(1000, 2000) r(i)
    """,
        [site],
    )
    cache.db.execute(
        """
        INSERT INTO details
        SELECT ?, i, json_object('title', i::VARCHAR, 'files', [], 'links', []), now()
        FROM range(1000, 2000) r(i)
    """,
        [site],
    )
    tab = window.torrents
    model = tab.model
    assert model.rowCount() == 0
    window.tabs.setCurrentWidget(tab)
    tab.view.sortByColumn(0, Qt.AscendingOrder)
    qtbot.waitUntil(lambda: 0 in model.pages)
    assert model.rowCount() == 1001
    assert list(model.pages) == [0]
    assert model.index(0, 0).data() == 17
    # Changes between page requests must not move rows in the open view.
    cache.db.execute("DELETE FROM details WHERE site=? AND id=17", [site])
    for page in (2, 4, 7, 0):
        row = model.page_size * page
        tab.view.scrollTo(model.index(row, 0), tab.view.ScrollHint.PositionAtTop)
        qtbot.waitUntil(lambda page=page: page in model.pages)
        assert len(model.pages) <= 3
        if page == 7:
            assert 0 not in model.pages
            assert model.index(1000, 0).data() == 1999
    assert model.index(0, 0).data() == 17
    tab.view.sortByColumn(3, Qt.DescendingOrder)
    qtbot.waitUntil(lambda: 0 in model.pages)
    assert model.index(0, 0).data() == 1999
    assert model.rowCount() == 1000
    window.tabs.setCurrentWidget(window.status_page)
    assert model.snapshot is None
    assert not model.pages
    assert not model.progress.isVisible()


def test_torrent_columns(window, qtbot):
    site = window.site()
    cache = window.cache
    row = tracker.Torrent(
        "Other", "1 KiB", "1", "1", "/get/3", "", 3, grabbed=False, snatched=True
    )
    cache.store_sources(site, [row])
    cache.store_details(
        site, 3, {"title": "Other", "files": [["a", "1 B"]] * 12, "links": []}
    )
    row.grabbed = row.snatched = None
    cache.store_sources(site, [row])
    row.grabbed = False
    cache.store_sources(site, [row])
    window.tabs.setCurrentWidget(window.torrents)
    view = window.torrents.view
    header = view.horizontalHeader()
    assert header.sectionsMovable() and header.isFirstSectionMovable()
    assert [
        view.model().headerData(header.logicalIndex(i), Qt.Horizontal, Qt.DisplayRole)
        for i in range(8)
    ] == [
        "ID",
        "Torrent",
        ".torrent",
        "Files",
        "Links",
        "Grab",
        "Snatch",
        "Image",
    ]
    header.moveSection(0, 2)
    header.resizeSection(5, 150)
    view.sortByColumn(0, Qt.AscendingOrder)

    def values(index):
        qtbot.waitUntil(lambda: 0 in view.model().pages)
        return [str(view.model().index(index, i).data()) for i in range(8)]

    assert values(0) == ["3", "Other", "No", "No", "Yes", "No", "12", "0"]
    assert values(1) == ["17", "Demo", "Yes", "Unknown", "Unknown", "Yes", "1", "1"]
    view.sortByColumn(6, Qt.AscendingOrder)
    assert values(0)[0] == "17"
    view.sortByColumn(7, Qt.AscendingOrder)
    assert values(0)[0] == "3"
    view.sortByColumn(2, Qt.DescendingOrder)
    window.torrents.refresh()
    assert values(0)[0] == "17"
    assert header.visualIndex(0) == 2
    assert header.sectionSize(5) == 150


def test_updated_listing_reuses_cached_file(tmp_path, monkeypatch):
    cache = app.Cache(tmp_path / "cache.duckdb")
    cache.store_sources(
        SITE, [tracker.Torrent("Demo", "1 KiB", "1", "1", "/download", "", 17)]
    )
    cache.store_torrent_by_key(key(SITE + "/download"), torrent_file())
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
    # A new listing URL must not orphan a file cached with the old URL.
    cache.store_sources(
        SITE, [tracker.Torrent("Demo", "1 KiB", "3", "1", "/updated", "", 17)]
    )
    assert details.lookup(cache, SITE, 17, report=Mock()).properties["Seeders"] == "3"
    session.assert_not_called()


def store_fixture(window, number, cover):
    row = tracker.Torrent("Demo", "1 KiB", "5", "2", f"/get/{number}", cover, number)
    window.cache.store_sources(window.site(), [row])
    d = lt.bdecode(torrent_file())
    d[b"metadata"] = {
        b"title": b"Demo",
        b"description": b"[b]Hello[/b][img]https://test.invalid/image.jpg[/img]",
        b"taglist": [b"demo"],
    }
    if cover:
        d[b"metadata"][b"cover url"] = cover.encode()
    window.cache.store_torrent_by_key(key(window.site() + row.download), lt.bencode(d))


@pytest.fixture
def window(qtbot, monkeypatch, tmp_path):
    # Synthetic grid rows have no remote torrent metadata.
    client = Mock()
    client.get.return_value = Mock(headers={}, status_code=404)
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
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
    # These UI fixtures use tiny PPM files.
    win.preferences.linked_size.setValue(0)
    win.preferences.save()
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
    store_fixture(win, 17, data.cover)
    for url in [data.cover, *data.links]:
        win.cache.store_thumbnail(url, b"P6\n1 1\n255\nabc")
    yield win
    win.details.delay.stop()
    for page in (win.pages[0], win.pages[2]):
        page.index_timer.stop()


def test_property_groups(window, monkeypatch):
    clipboard = Mock()
    monkeypatch.setattr("empremote.torrents.QApplication.clipboard", lambda: clipboard)
    tree = window.details.properties
    title = "Collection, " + "long name " * 10
    data = details.Details(
        17,
        "Demo",
        None,
        {"Size": "1 KiB", "Tags": ["blue", "green"]},
        [title],
        "",
        [["Demo", "1 KiB"]],
    )
    tree.populate(data, show_title=True)
    rows = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    assert [row.text(0) for row in rows] == [
        "Title",
        "Size",
        "Tags",
        "Links",
        "Extensions",
        "Files",
    ]
    for group in rows[2:]:
        assert group.isExpanded() == (group.text(0) == "Links")
        assert group.text(1) == str(group.childCount())
    assert rows[2].child(1).text(0) == "Tag 2"
    assert rows[2].child(1).text(1) == "green"
    assert rows[3].child(0).toolTip(1) == title
    assert rows[4].child(0).text(0) == "No extension"
    assert rows[4].child(0).text(1) == "1"
    assert rows[5].child(0).text(1) == "Demo  (1 KiB)"
    tree.setCurrentItem(rows[3].child(0))
    tree.copy_value()
    clipboard.setText.assert_called_once_with(title)
    tree.populate(
        details.Details(18, "Next", None, {"Tags": []}, [], "", []), show_title=True
    )
    assert tree.topLevelItemCount() == 1
    assert tree.topLevelItem(0).text(1) == "Next"


def test_property_expansion_persists(window, qtbot):
    data = details.Details(
        17, "Demo", None, {"Tags": ["blue"]}, [SITE], "", [["a.jpg", "1 KiB"]]
    )
    tree = window.details.properties
    tree.populate(data, show_title=False)
    tree.topLevelItem(0).setExpanded(True)
    tree.topLevelItem(1).setExpanded(False)
    tree.topLevelItem(2).setExpanded(True)
    tree.topLevelItem(3).setExpanded(True)
    window.settings.sync()

    settings = QSettings(window.settings.fileName(), QSettings.IniFormat)
    restored = PropertyList(window.cache, settings)
    qtbot.addWidget(restored)
    restored.populate(data, show_title=False)
    assert restored.topLevelItem(0).isExpanded()
    assert not restored.topLevelItem(1).isExpanded()
    assert restored.topLevelItem(2).isExpanded()
    assert restored.topLevelItem(3).isExpanded()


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
    extensions = tree.topLevelItem(0)
    assert extensions.text(1) == "3"
    assert [
        (extensions.child(i).text(0), extensions.child(i).text(1))
        for i in range(extensions.childCount())
    ] == [("JPG", "2"), ("MP3", "1"), ("TXT", "1")]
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


def store_linked_fixture(window, number):
    url = f"{SITE}/extra-{number}.jpg"
    row = grid_listing(window, [number]).rows[0]
    row.cover = SITE + "/cover"
    window.cache.store_sources(window.site(), [row])
    blob = lt.bdecode(torrent_file())
    blob[b"metadata"][b"description"] = f"[img]{url}[/img]".encode()
    window.cache.store_torrent_by_key(
        key(window.site() + row.download), lt.bencode(blob)
    )
    return row


def test_linked_batch_and_gallery_reuse(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import gallery, images

    for grid in [
        *window.pages,
        app.Collage(window),
        app.NotificationGroup(window),
        app.RankingGroup(window),
    ]:
        if grid not in window.pages:
            qtbot.addWidget(grid)
        assert (
            grid.footer.indexOf(grid.linked_button)
            == grid.footer.indexOf(grid.fetch_button) + 1
        )
        assert grid.linked_button.text() == "Fetch Linked Images"
        assert not grid.linked_button.isEnabled()
    page = window.by_kind("Search")
    window.tabs.setCurrentWidget(page)
    rows = [store_linked_fixture(window, n) for n in (30, 31)]
    page.add_rows(rows, index_missing=False)
    page.title_filter.setText("30")
    assert page.view.numbers[31].isHidden() and not page.selected()
    started, release = Event(), Event()

    def download(url, timeout):
        started.set()
        assert release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 2\n255\nabcdef"))

    scan = Mock(wraps=gallery.scan_links)
    request = Mock(side_effect=download)
    monkeypatch.setattr(gallery, "scan_links", scan)
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    page.all_linked_button.click()
    qtbot.waitUntil(started.is_set)
    assert window.activity.active[page.linked_job].name == "Fetch All Linked Images"
    assert not page.linked_button.isEnabled() and page.fetch_button.isEnabled()
    assert window.tabs.isEnabled()
    page.view.numbers[30].setSelected(True)
    window.tabs.setCurrentWidget(window.status_page)
    release.set()
    qtbot.waitUntil(lambda: not page.linked_job.isActive())
    urls = [f"{SITE}/extra-{n}.jpg" for n in (30, 31)]
    assert [call.args[0] for call in request.call_args_list] == urls
    assert scan.call_count == 2
    page.all_linked_button.click()
    qtbot.waitUntil(lambda: not page.linked_job.isActive())
    dock = window.details
    for n, url in zip((30, 31), urls, strict=True):
        window.open_torrent(n)
        qtbot.waitUntil(
            lambda: len(dock.cover.frames) == 2 and not dock.loader.isActive()
        )
        assert dock.cover.urls == {url}
        assert dock.cover.position.text() == "1 / 2"
        assert dock.cover.pixmap().height() == 1
        dock.cover.next.click()
        assert dock.cover.pixmap().height() == 2
        assert dock.data.properties["Orientation"] == "Landscape"
        assert page.view.numbers[n].orientation == "Landscape"
    assert request.call_count == scan.call_count == 2


@pytest.mark.parametrize("slow", ["scan", "download"])
def test_linked_work_does_not_block_covers(window, qtbot, monkeypatch, slow):
    from threading import Event

    from empremote import gallery, images

    window.preferences.image_threads.setValue(1)
    window.preferences.save()
    started, release = Event(), Event()
    extra = SITE + "/image.jpg"
    window.cache.clear("thumbnails", report=Mock())

    def scan(links, *, report):
        if slow == "scan":
            started.set()
            assert release.wait(8)
        return [extra], 0

    def download(url, timeout):
        if url == extra and slow == "download":
            started.set()
            assert release.wait(8)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    monkeypatch.setattr(gallery, "scan_links", scan)
    monkeypatch.setattr(images, "urlopen", download)
    monkeypatch.setattr(images, "sleep", Mock())
    page = window.by_kind("Search")
    window.tabs.setCurrentWidget(page)
    rows = grid_listing(window, [30, 31]).rows
    rows[0].cover, rows[1].cover = SITE + "/grid", SITE + "/background"
    page.add_rows(rows[:1], index_missing=False)
    window.details.select(17)
    qtbot.waitUntil(started.is_set)
    qtbot.waitUntil(lambda: not window.details.cover.pixmap().isNull())
    page.fetch_button.click()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert page.view.numbers[30].cover_size is not None
    window.cache.store_sources(window.site(), rows[1:])
    window.preferences.background_images.click()
    window.preferences.save()
    qtbot.waitUntil(lambda: window.cache.thumbnail(rows[1].cover) is not None)
    assert window.details.preview_job.isActive()
    release.set()
    qtbot.waitUntil(lambda: len(window.details.cover.frames) == 2)
    assert window.details.cover.position.text() == "1 / 2"


def test_linked_batch_stop_and_deferred_scope(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import gallery

    page = window.by_kind("Bookmarks")
    listing = grid_listing(window, range(100, 240))
    page.render(listing, cached_details={})
    page.title_filter.setText("absent")
    assert page.view.model().rowCount() == 0 and not page.view.model().pages
    started, release = Event(), Event()
    seen = []

    def lookup(cache, site, number, *, report):
        seen.append(number)
        if number == 100:
            started.set()
            assert release.wait(5)
        return Mock(cover=None, links=[])

    monkeypatch.setattr(gallery, "lookup", lookup)
    page.all_linked_button.click()
    qtbot.waitUntil(started.is_set)
    control = next(
        row for row in window.activity.controls if row.key is page.linked_job
    )
    control.stop.click()
    release.set()
    qtbot.waitUntil(lambda: not page.linked_job.isActive())
    assert seen == [100]
    seen.clear()
    page.all_linked_button.click()
    qtbot.waitUntil(lambda: not page.linked_job.isActive(), timeout=10000)
    assert seen == list(range(100, 240))
    assert page.view.model().rowCount() == 0 and not page.view.model().pages


def test_cover_gallery_wheel_and_late_images(window, qtbot, monkeypatch):
    from threading import Event

    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QWheelEvent

    from empremote import images

    ready, release = Event(), Event()

    def download(url, timeout):
        ready.set()
        assert release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n3 1\n255\nabcdefghi"))

    cached, late = SITE + "/cached.jpg", SITE + "/late.jpg"
    window.cache.store_thumbnail(cached, b"P6\n1 2\n255\nabcdef")
    window.cache.store_previews([SITE + "/image.jpg"], [late, cached])
    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(images, "urlopen", download)
    window.open_torrent(17)
    cover = window.details.cover
    qtbot.waitUntil(ready.is_set)
    assert cover.navigation.isVisible()
    assert cover.position.text() == "1 / 2"
    cover.previous.click()
    assert cover.position.text() == "2 / 2"
    assert cover.pixmap().height() == 2
    release.set()
    qtbot.waitUntil(lambda: cover.position.text() == "2 / 3")
    assert cover.pixmap().height() == 2

    def wheel(delta):
        pos = cover.rect().center()
        event = QWheelEvent(
            pos,
            cover.mapToGlobal(pos),
            QPoint(),
            QPoint(0, delta),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(cover, event)
        return event.isAccepted()

    assert wheel(-120)
    assert cover.position.text() == "3 / 3" and cover.pixmap().width() == 3
    assert wheel(-120)
    assert cover.position.text() == "1 / 3" and cover.pixmap().width() == 1
    assert wheel(120)
    assert cover.position.text() == "3 / 3"
    cover.next.click()
    assert cover.position.text() == "1 / 3"
    assert window.details.data.cover == SITE + "/cover"
    store_linked_fixture(window, 18)
    window.cache.store_previews([SITE + "/extra-18.jpg"], [])
    window.open_torrent(18)
    qtbot.waitUntil(
        lambda: len(cover.frames) == 1 and window.details.preview_job is None
    )
    assert cover.navigation.isHidden()
    assert not wheel(-120)


def test_previous_selection_download_cannot_change_gallery(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    started, release = Event(), Event()

    def download(url, timeout):
        started.set()
        assert release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 2\n255\nabcdef"))

    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(images, "urlopen", download)
    store_linked_fixture(window, 18)
    window.open_torrent(18)
    qtbot.waitUntil(started.is_set)
    window.open_torrent(17)
    cover = window.details.cover
    qtbot.waitUntil(lambda: len(cover.frames) == 2)
    release.set()
    qtbot.waitUntil(lambda: not window.activity.active)
    assert cover.urls == {SITE + "/image.jpg"}
    assert cover.position.text() == "1 / 2"


def test_list_preview_download_and_reuse(window, qtbot, monkeypatch):
    window.cache.clear("thumbnails", report=Mock())
    store_fixture(window, 17, None)
    response = Mock(status=200)
    response.read.return_value = b"P6\n1 1\n255\nabc"
    download = Mock(return_value=nullcontext(response))
    monkeypatch.setattr("empremote.images.urlopen", download)
    dock = window.details
    dock.hide()
    window.tabs.setCurrentWidget(window.torrents)
    qtbot.waitUntil(lambda: 0 in window.torrents.model.pages)
    window.torrents.view.setCurrentIndex(window.torrents.model.index(0, 0))
    qtbot.waitUntil(lambda: dock.data is not None)
    assert dock.preview_job is None
    assert window.cache.previews(dock.data.links) is None
    dock.show()
    tree = dock.properties
    qtbot.waitUntil(lambda: dock.data is not None and dock.preview_job is None)
    assert not tree.images.child(0).icon(1).isNull()
    scan = Mock()
    monkeypatch.setattr("empremote.gallery.scan_links", scan)
    dock.select(17)
    qtbot.waitUntil(lambda: dock.data is not None and dock.preview_job is None)
    assert not tree.images.child(0).icon(1).isNull()
    scan.assert_not_called()
    download.assert_called_once_with(SITE + "/image.jpg", timeout=20)


def test_tab_shares_preview_loads(window, qtbot, monkeypatch):
    from empremote import torrents

    store_fixture(window, 17, None)
    urls = [SITE + "/image.jpg", SITE + "/second.jpg"]
    window.cache.store_previews(urls[:1], urls)
    window.cache.store_thumbnail(urls[1], b"P6\n1 1\n255\nxyz")
    load = Mock(wraps=torrents.image)
    monkeypatch.setattr(torrents, "image", load)
    window.open_torrent(17)
    dock = window.details
    qtbot.waitUntil(lambda: dock.data is not None and dock.preview_job is None)
    gallery = window.tabs.currentWidget().gallery
    assert load.call_count == len(urls)
    for index, url in enumerate(urls):
        assert gallery.item(index).data(Qt.UserRole) == url
        assert not gallery.item(index).icon().isNull()
        assert not dock.properties.images.child(index).icon(1).isNull()


def test_leave_during_scan(window, qtbot, monkeypatch):
    from threading import Event

    started = Event()
    release = Event()

    def scan(links, *, report):
        started.set()
        release.wait(5)
        return links

    monkeypatch.setattr("empremote.gallery.scan_links", scan)
    window.open_torrent(17)
    qtbot.waitUntil(started.is_set)
    window.tabs.setCurrentWidget(window.status_page)
    release.set()
    qtbot.waitUntil(lambda: not window.activity.active)
    assert window.details.properties.topLevelItemCount() == 0
    assert window.cache.previews([SITE + "/image.jpg"]) is None


def test_tracker_status_in_details(window, qtbot):
    _, row = window.cache.torrent_source(window.site(), 17)
    row.grabbed = True
    row.snatched = False
    window.cache.store_sources(window.site(), [row])
    window.open_torrent(17)
    qtbot.waitUntil(lambda: window.details.data is not None)
    tree = window.details.properties
    assert tree.findItems("Grabbed", Qt.MatchExactly)[0].text(1) == "Yes"
    assert tree.findItems("Snatched", Qt.MatchExactly)[0].text(1) == "No"
    row.snatched = True
    window.cache.store_sources(window.site(), [row])
    assert tree.findItems("Snatched", Qt.MatchExactly)[0].text(1) == "Yes"


def test_open_without_cover(window, qtbot):
    store_fixture(window, 17, None)
    window.open_torrent(17)
    qtbot.waitUntil(lambda: window.details.data is not None)
    assert window.details.cover.isHidden()
    assert not window.details.loader.isActive()
    assert window.tabs.currentWidget().body.toPlainText() == "Hello"


def test_cover_fits_splitter(window, qtbot):
    window.resize(1200, 900)
    window.open_torrent(17)
    dock = window.details
    cover = dock.cover
    qtbot.waitUntil(lambda: not cover.pixmap().isNull())
    assert cover.pixmap().width() == 1
    assert (
        dock.properties.findItems("Orientation", Qt.MatchExactly)[0].text(1)
        == "Landscape"
    )

    for height in (320, 60, 360):
        dock.content.moveSplitter(height, 1)
        assert cover.height() == height
        image = cover.grab().toImage()
        width, height_px = image.width(), image.height()
        color = cover.pixmap().toImage().pixelColor(0, 0)
        row = [image.pixelColor(x, height_px // 2) for x in range(width)]
        column = [image.pixelColor(width // 2, y) for y in range(height_px)]
        side = min(width, height_px)
        assert row.count(color) == pytest.approx(side, abs=1)
        assert column.count(color) == pytest.approx(side, abs=1)


def test_lookup_tabs(window, qtbot, monkeypatch):
    w = window
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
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
    w.cache.clear("details", report=Mock())
    refresh = next(b for b in tab.findChildren(QPushButton) if b.text() == "Refresh")
    refresh.click()
    qtbot.waitUntil(lambda: w.details.data is not None)
    assert w.cache.history(w.site()) == [(17, "Demo", True, None, None, True, 1, 1)]
    session.assert_not_called()
    qtbot.waitUntil(lambda: tab.gallery.count() == 1)
    qtbot.waitUntil(lambda: not tab.gallery.item(0).icon().isNull())
    tree = w.details.properties
    qtbot.waitUntil(lambda: w.details.preview_job is None)
    assert tree.images.isExpanded()
    item = tree.images.child(0)
    assert item.text(1) == SITE + "/image.jpg"
    assert not item.icon(1).isNull()
    tree.scrollToItem(item)
    pos = tree.visualItemRect(item).center()
    viewport = tree.viewport()
    QApplication.sendEvent(
        viewport, QHelpEvent(QEvent.ToolTip, pos, viewport.mapToGlobal(pos))
    )
    assert QToolTip.text().startswith('<img src="data:image/png;base64,')
    QToolTip.hideText()
    tab.scan.click()
    qtbot.waitUntil(lambda: w.details.preview_job is None)
    assert tree.images.childCount() == 1
    assert not hasattr(w.details, "gallery")
    assert w.details.properties.topLevelItem(0).text(1) == "17"
    w.tabs.tabBar().moveTab(w.tabs.indexOf(tab), 0)
    w.open_torrent(17)
    assert w.tabs.count() == 8
    w.tabs.setCurrentWidget(w.status_page)
    assert w.details.content.isHidden()
    w.close()
    restored = app.Window()
    qtbot.addWidget(restored)
    restored.show()
    qtbot.waitUntil(lambda: not restored.activity.active)
    assert restored.tabs.widget(0).number == 17
    restored.tabs.tabBar().tabButton(0, QTabBar.RightSide).click()
    assert restored.tabs.count() == 7


def torrent_file():
    return lt.bencode(
        {
            b"comment": b"https://test.invalid/torrents.php?id=17",
            b"announce": b"https://tracker.invalid/private/announce",
            b"info": {
                b"name": b"Folder",
                b"files": [{b"path": [b"sub", b"demo.mp4"], b"length": 1024}],
                b"piece length": 16384,
                b"pieces": b"x" * 20,
                b"private": 1,
            },
            b"metadata": {
                b"title": "Demo Unicode ✓".encode(),
                b"taglist": [b"parallel", b"demo"],
                b"description": b"[b]Text[/b][url=https://img.invalid/test][img]https://img.invalid/a.jpg[/img][/url]",
                b"cover url": b"https://img.invalid/cover",
            },
        }
    )


def test_single_file_and_optional_cover():
    entry = lt.bdecode(torrent_file())
    info = entry[b"info"]
    del info[b"files"]
    info.update({b"name": b"clip.mp4", b"length": 100})
    row = tracker.Torrent("Title", "100 B", "4", "3", "/download", "", 19)
    data = details.torrent_details(lt.bencode(entry), SITE, row.number, row)
    assert data.files == [["clip.mp4", "100 B"]]
    assert data.cover == "https://img.invalid/cover"
    del entry[b"metadata"][b"cover url"]
    assert not details.torrent_details(lt.bencode(entry), SITE, row.number, row).cover
    row.cover = SITE + "/cover"
    assert (
        details.torrent_details(lt.bencode(entry), SITE, row.number, row).cover
        == row.cover
    )


def test_index_reuses_torrent_and_manual_download(tmp_path, monkeypatch):
    cache = app.Cache(tmp_path / "test.duckdb")
    client = Mock()
    blob = torrent_file()
    client.get.return_value = Mock(
        content=blob, headers={"content-disposition": "attachment"}, status_code=200
    )
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    item = tracker.Torrent(
        "Listing", "1 KiB", "4", "3", "/download?id=19", SITE + "/cover", 19, "Today"
    )
    cache.store_sources(SITE, [item])
    data, cached = details.index_detail(cache, SITE, 19, 0, 1, report=Mock())
    assert not cached
    assert data.title == "Demo Unicode ✓"
    assert data.cover == item.cover
    assert data.properties == {
        "ID": "19",
        "Size": "1.00 KiB",
        "Seeders": "4",
        "Leechers": "3",
        "Tags": ["parallel", "demo"],
        "Uploaded": "Today",
        "Grabbed": "Yes",
        "Snatched": "Unknown",
    }
    assert data.files == [["Folder/sub/demo.mp4", "1.00 KiB"]]
    assert data.description == "**Text**"
    assert data.links == ["https://img.invalid/test", "https://img.invalid/a.jpg"]
    assert cache.grid_details(SITE, [19]) == [
        (19, ["parallel", "demo"], item.cover, "Today")
    ]
    assert "private" not in str(asdict(data))
    assert details.lookup(cache, SITE, 19, report=Mock()) == data
    tracker.download_torrents(
        tracker.Listing(SITE, [item], {}), [item], tmp_path, report=Mock(), cache=cache
    )
    assert (tmp_path / "19.torrent").read_bytes() == blob
    client.get.assert_called_once_with(
        SITE + item.download, timeout=30, allow_redirects=False
    )
    client.post.assert_not_called()
    cache.db.close()
    cache = app.Cache(tmp_path / "test.duckdb")
    cache.clear("details", report=Mock())
    session = Mock()
    monkeypatch.setattr(tracker, "session", session)
    assert details.index_detail(cache, SITE, 19, 0, 1, report=Mock()) == (
        data,
        True,
    )
    session.assert_not_called()


def test_removed_bookmark_does_not_queue_existing_bookmarks(window):
    page = window.pages[0]
    page.scanned(grid_listing(window, [18, 19, 20]), index_missing=False)
    page.scanned(grid_listing(window, [18, 20]))
    assert page.index_numbers == []
    assert page.count_label.text() == "2 bookmarks"
    page.scanned(grid_listing(window, [21, 20]))
    assert page.index_numbers == [21]


def test_automatic_bookmark_scan(window, qtbot, monkeypatch):
    window.cache.store_thumbnail("https://img.invalid/cover", b"P6\n1 1\n255\nabc")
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
        rows = [tracker.Torrent(str(i), "", "", "", f"/get/{i}", "", i) for i in ids]
        report("Reading bookmarks", 3, 5)
        return tracker.Listing(
            url, rows, pages, tracker.urlsplit(site).hostname + "/1"
        ), number

    def read_bytes(cache, site, number, source, item, report):
        indexed.append(number)
        return torrent_file(), False

    monkeypatch.setattr(tracker, "session", nullcontext)
    monkeypatch.setattr(tracker, "read_page", read_page)
    monkeypatch.setattr(tracker, "sleep", Mock())
    monkeypatch.setattr(details, "torrent_bytes", read_bytes)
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
    qtbot.waitUntil(
        lambda: all(item.cover_size is not None for item in page.view.numbers.values())
    )
    assert {row[0] for row in window.cache.history(site)} == {17, 18, 19}
    assert "3 unique bookmarks  3/3" in window.activity.log.toPlainText()


def test_parallel_detail_index(window, qtbot, monkeypatch):
    monkeypatch.setattr(tracker, "session", auth.session)
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Event, Thread

    window.cache.store_thumbnail("https://img.invalid/cover", b"P6\n1 1\n255\nabc")
    gates = {21: Event(), 22: Event()}
    cookies = {}

    class Tracker(BaseHTTPRequestHandler):
        def do_GET(self):
            number = details.torrent_id(self.path)
            cookies[number] = self.headers["Cookie"]
            gates[number].wait(15)
            self.send_response(200)
            self.send_header("Content-Disposition", "attachment")
            self.end_headers()
            self.wfile.write(torrent_file())

    cookies_for_request = Mock(
        return_value=[
            {
                "name": "session",
                "value": "fixture",
                "domain": "127.0.0.1",
                "path": "/",
                "expires": -1,
                "secure": False,
            }
        ]
    )
    monkeypatch.setattr(browser, "COOKIES", Mock(read_bytes=lambda: b"fixture"))
    monkeypatch.setattr(browser, "_jar", None)
    monkeypatch.setattr(browser, "load_cookies", cookies_for_request)
    monkeypatch.setattr(tracker, "sleep", Mock())
    monkeypatch.setattr(auth, "sleep", Mock())
    dock = window.activity
    with ThreadingHTTPServer(("127.0.0.1", 0), Tracker) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        window.host.setCurrentText(f"http://127.0.0.1:{server.server_port}")
        window.preferences.index_threads.setValue(2)
        window.preferences.save()
        page = window.pages[2]
        window.tabs.setCurrentWidget(page)
        listing = grid_listing(window, [21, 22])
        for row in listing.rows:
            row.download = f"/torrents.php?action=download&id={row.number}"
        page.render(listing)
        qtbot.waitUntil(lambda: len(cookies) == 2, timeout=10000)
        assert cookies == {21: "session=fixture", 22: "session=fixture"}
        cookies_for_request.assert_called_once()
        assert dock.progress.maximum() == 2
        assert "Index torrent details" in dock.progress.format()
        assert dock.bars[1].isHidden()
        for i in (1, 2):
            assert f"Index torrent details (Worker {i})" in dock.log.toPlainText()
        window.preferences.index_threads.setValue(3)
        window.preferences.save()
        assert dock.index_pool_size == 2
        page.status_filter.setCurrentText("Grabbed")
        assert page.view.numbers[22].isHidden()
        gates[22].set()
        qtbot.waitUntil(lambda: page.index_position == 1, timeout=5000)
        assert not page.view.numbers[22].isHidden()
        assert page.view.numbers[21].isHidden()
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
        tracker.Torrent(str(i), "", "", "", f"/get/{i}", SITE + "/cover", i)
        for i in (18, 19)
    ]
    fetch = Mock(return_value=(torrent_file(), False))
    monkeypatch.setattr(details, "torrent_bytes", fetch)
    page.render(tracker.Listing(window.site(), rows, {}))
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
        "Demo", "1 GiB", "3", "2", "/get/17", "https://test.invalid/cover", 17
    )
    rows = [("Collection", [row])] if index == 1 else [row]
    tab.render(tracker.Listing(SITE, rows, {}))
    w.tabs.setCurrentWidget(tab)
    item = tab.view.item(0)
    tab.view.setCurrentItem(item)
    qtbot.waitUntil(lambda: w.details.data is not None)
    assert w.details.data.number == 17
    stale = w.details.generation
    tab.view.itemDoubleClicked.emit(item)
    assert w.tabs.currentWidget().number == 17
    w.tabs.setCurrentWidget(w.status_page)
    w.details.receive(stale, None)
    assert w.details.data is None


def grid_listing(window, numbers):
    rows = [
        tracker.Torrent(str(n), "1 GiB", "2", "0", f"/get/{n}", "", n) for n in numbers
    ]
    return tracker.Listing(window.site(), rows, {})


def test_related_view_preferences(window):
    window.details.delay.setInterval(60000)
    window.cache.store_sources(window.site(), grid_listing(window, [301, 302]).rows)
    window.jump_related(301)
    first = window.tabs.currentWidget()
    first.select_mode.setChecked(True)
    first.title_filter.setText("30")
    window.close_tab(first)
    window.jump_related(302)
    other = window.tabs.currentWidget()
    assert not other.select_mode.isChecked()
    assert not other.title_filter.text()
    window.jump_related(301)
    restored = window.tabs.currentWidget()
    assert restored.select_mode.isChecked()
    assert restored.title_filter.text() == "30"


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
    assert order("Largest first") == [31, 32, 30]
    assert [i.number for i in page.selected()] == [30]
    assert page.view.numbers[31].isHidden()
    assert not page.view.numbers[30].isHidden()
    page.size_filter.clear()
    assert order("Smallest first") == [30, 32, 31]
    assert order("Title A–Z") == [31, 30, 32]
    assert order("Title Z–A") == [32, 30, 31]
    assert order("Newest uploads first") == [30, 32, 31]
    assert order("Oldest uploads first") == [32, 30, 31]
    data.number = 31
    data.properties["Uploaded"] = "Jan 01 2026, 00:01"
    page.advance_index((data, False))
    assert order("Oldest uploads first") == [32, 31, 30]
    order("Largest first")
    page.add_rows(grid_listing(window, [33]).rows, prepend=True)
    page.add_rows(grid_listing(window, [34]).rows, prepend=True, offset=1)
    assert order("Largest first") == [31, 32, 33, 34, 30]
    assert order("Tracker order") == [33, 34, 30, 31, 32]


def test_shared_sort_options(window, qtbot):
    def options(page):
        menu = page.sort_order
        return [(menu.itemText(i), menu.itemData(i)) for i in range(menu.count())]

    expected = options(window.by_kind("Bookmarks"))
    for page in window.pages:
        assert options(page) == expected
        if isinstance(page, app.Collages):
            group = page.group_tab(window)
            qtbot.addWidget(group)
            assert options(group) == expected


@pytest.mark.parametrize("layout", ["Grid", "Masonry"])
@pytest.mark.parametrize("deferred", [False, True])
def test_grid_account_and_seeder_sort(window, layout, deferred):
    page = window.by_kind("Notifications" if deferred else "Collages")
    page.layout_mode.setCurrentText(layout)
    rows = grid_listing(window, [30, 31, 32, 33]).rows
    for row, seeds in zip(rows, ["10", "100", "2", "1,000"], strict=True):
        row.seeds = seeds
    if deferred:
        page.cached_details = {}
        page.cached_rows(rows[:3])
    else:
        page.add_rows(rows[:3], index_missing=False)

    def visible():
        return [
            page.item_id(item)
            for i in range(page.view.count())
            if not (item := page.view.item(i)).isHidden()
        ]

    page.sort_order.setCurrentText("Most seeders first")
    assert visible() == [31, 30, 32]
    if deferred:
        page.cached_rows(rows[3:])
    else:
        page.add_rows(rows[3:], index_missing=False)
    assert visible() == [33, 31, 30, 32]
    page.sort_order.setCurrentText("Fewest seeders first")
    assert visible() == [32, 30, 31, 33]
    page.view.numbers[30].setSelected(True)
    page.sort_order.setCurrentText("Snatched first")
    page.update_statuses(window.site(), {32: (True, True), 31: (False, True)})
    assert visible() == [32, 30, 31, 33]
    page.sort_order.setCurrentText("Snatched last")
    assert visible() == [30, 31, 33, 32]
    page.sort_order.setCurrentText("Grabbed first")
    assert visible() == [31, 32, 30, 33]
    window.cache.mark_grabbed(window.site(), 33)
    assert visible() == [31, 32, 33, 30]
    assert page.view.numbers[30].isSelected()
    page.sort_order.setCurrentText("Grabbed last")
    assert visible() == [30, 31, 32, 33]
    page.status_filter.setCurrentText("Grabbed")
    page.sort_order.setCurrentText("Snatched first")
    assert visible() == [32, 31, 33]
    page.sort_order.setCurrentText("Tracker order")
    assert visible() == [31, 32, 33]


def test_status_sort_promotes_unloaded_result(window):
    page = window.by_kind("Bookmarks")
    page.hide_snatched.setChecked(False)
    page.render(grid_listing(window, range(200, 400)), cached_details={})
    page.sort_order.setCurrentText("Grabbed first")
    assert not page.view.model().pages
    page.update_statuses(window.site(), {399: (False, True)})
    assert page.item_id(page.view.item(0)) == 399
    page.view.doItemsLayout()
    assert page.item_id(page.view.item(0)) == 399
    page.sort_order.setCurrentText("Tracker order")
    assert page.item_id(page.view.item(0)) == 200


@pytest.mark.parametrize("page_index", [1, 2, 3])
def test_grid_status_filter(window, page_index):
    bookmarks = window.pages[0]
    page = window.pages[page_index]
    rows = grid_listing(window, [30, 31, 32]).rows
    rows[0].snatched = True
    rows[1].grabbed = True
    window.cache.store_sources(window.site(), rows)
    if page_index == 1:
        rows = grid_listing(window, [30, 31, 32]).rows
    page.add_rows(rows, index_missing=False)

    def visible():
        return {n for n, item in page.view.numbers.items() if not item.isHidden()}

    assert page.status_filter.currentText() == "All Torrents"
    page.view.numbers[31].setSelected(True)
    page.status_filter.setCurrentText("Snatched")
    assert visible() == {30}
    assert not page.selected()
    page.status_filter.setCurrentText("Grabbed")
    assert visible() == {31}
    page.title_filter.setText("32")
    assert not visible()
    page.title_filter.clear()
    page.status_filter.setCurrentText("Bookmarked")
    assert not visible()
    bookmarks.scanned(grid_listing(window, [32]), index_missing=False)
    assert visible() == {32}
    bookmarks.scanned(grid_listing(window, []), index_missing=False)
    assert not visible()
    page.status_filter.setCurrentText("All Torrents")
    assert visible() == {30, 31, 32}


@pytest.mark.parametrize("deferred", [False, True])
def test_grid_status_tracks_other_grid_updates(window, deferred):
    bookmarks, search = window.by_kind("Bookmarks"), window.by_kind("Search")
    listing = grid_listing(window, [17])
    listing.rows[0].snatched = True
    listing.rows[0].grabbed = False
    if deferred:
        bookmarks.render(listing, cached_details={})
    else:
        bookmarks.scanned(listing, index_missing=False)
    bookmarks.status_filter.setCurrentText("Snatched")
    item = bookmarks.view.numbers[17]
    assert not item.isHidden()
    item.setSelected(True)

    updated = grid_listing(window, [17]).rows
    updated[0].snatched = False
    updated[0].grabbed = True
    search.add_rows(updated, index_missing=False)
    assert item.isHidden()
    assert not item.isSelected()
    bookmarks.status_filter.setCurrentText("Grabbed")
    assert not item.isHidden()
    _, source = window.cache.torrent_source(window.site(), 17)
    assert item.info.unpack() == source

    bookmarks.scanned(listing, index_missing=False)
    assert item.isHidden()
    assert search.view.numbers[17].info.snatched
    bookmarks.status_filter.setCurrentText("Snatched")
    assert not item.isHidden()


def test_restored_bookmarks_keep_download_status(window, qtbot):
    site = window.site()
    rows = grid_listing(window, [17]).rows
    rows[0].grabbed = rows[0].snatched = False
    window.cache.store_bookmarks(tracker.urlsplit(site).hostname + "/1", rows)
    window.cache.store_sources(site, rows)
    window.cache.mark_grabbed(site, 17)
    page = window.pages[0]
    page.restore()
    qtbot.waitUntil(lambda: 17 in page.view.numbers)
    page.status_filter.setCurrentText("Grabbed")
    assert not page.view.numbers[17].isHidden()
    assert window.cache.source_statuses(site, [17]) == [(17, False, True)]


def test_bookmark_action_does_not_build_unopened_grid(window):
    bookmarks = window.pages[0]
    bookmarks.apply_bookmark_change(grid_listing(window, [17, 18]))
    assert window.is_bookmarked(18)
    assert bookmarks.view.count() == 0
    assert bookmarks.listing is None
    bookmarks.apply_bookmark_change(grid_listing(window, [17]))
    assert not window.is_bookmarked(18)


def test_bookmark_change_supersedes_pending_restore(window, qtbot, monkeypatch):
    from threading import Event

    bookmarks = window.pages[0]
    saved = grid_listing(window, [17])
    started = Event()
    release = Event()

    def read(site, cache):
        started.set()
        assert release.wait(5)
        return saved

    monkeypatch.setattr(tracker, "cached_bookmarks", read)
    window.tabs.setCurrentWidget(bookmarks)
    qtbot.waitUntil(started.is_set)
    window.tabs.setCurrentWidget(window.status_page)
    bookmarks.apply_bookmark_change(grid_listing(window, [18]))
    release.set()
    qtbot.waitUntil(lambda: not bookmarks.restore_job.isActive())
    assert window.bookmark_ids == {18}
    assert bookmarks.listing is None
    assert bookmarks.view.count() == 0


def test_removing_bookmark_preserves_other_filtered_selections(window):
    bookmarks, search = window.by_kind("Bookmarks"), window.by_kind("Search")
    bookmarks.scanned(grid_listing(window, [30, 31]), index_missing=False)
    bookmarks.status_filter.setCurrentText("Bookmarked")
    search.add_rows(grid_listing(window, [30, 31]).rows, index_missing=False)
    search.status_filter.setCurrentText("Bookmarked")
    search.view.numbers[30].setSelected(True)
    search.view.numbers[31].setSelected(True)

    bookmarks.scanned(grid_listing(window, [30]), index_missing=False)

    assert bookmarks.status_filter.currentText() == "Bookmarked"
    assert search.view.numbers[30].isSelected()
    assert search.view.numbers[31].isHidden()
    assert not search.view.numbers[31].isSelected()


def test_bookmarks_status_filter(window):
    page = window.pages[0]
    listing = grid_listing(window, [30, 31])
    listing.rows[0].snatched = True
    page.scanned(listing, index_missing=False)
    assert page.view.numbers[30].isHidden()
    page.status_filter.setCurrentText("Snatched")
    assert not page.hide_snatched.isEnabled()
    assert not page.view.numbers[30].isHidden()
    assert page.view.numbers[31].isHidden()
    page.status_filter.setCurrentText("Bookmarked")
    assert not page.view.numbers[31].isHidden()
    page.status_filter.setCurrentText("All Torrents")
    assert page.hide_snatched.isEnabled()
    assert page.view.numbers[30].isHidden()


def test_orientation_menus(window, qtbot):
    pages = list(window.pages)
    for kind in (app.Collage, app.NotificationGroup, app.RankingGroup):
        group = kind(window)
        qtbot.addWidget(group)
        pages.append(group)
    for page in pages:
        menu = page.orientation_filter
        assert menu.currentIndex() == 0
        assert [menu.itemText(i) for i in range(menu.count())] == [
            "All Orientations",
            "Portrait",
            "Landscape",
        ]


@pytest.mark.parametrize("layout", ["Grid", "Masonry"])
def test_orientation_filter(window, layout):
    page = window.by_kind("Search")
    page.layout_mode.setCurrentText(layout)
    menu = page.orientation_filter
    page.add_rows(grid_listing(window, [30, 31, 32, 40]).rows, index_missing=False)
    page.sort_order.setCurrentText("Title Z–A")
    page.title_filter.setText("3")

    def visible():
        return [
            page.item_id(item)
            for i in range(page.view.count())
            if not (item := page.view.item(i)).isHidden()
        ]

    assert visible() == [32, 31, 30]
    page.view.numbers[31].setSelected(True)
    menu.setCurrentText("Portrait")
    assert not visible()
    assert not page.selected()
    portrait = b"P6\n2 3\n255\n" + b"abc" * 6
    page.display_image((30, (str(30), decode_cover(portrait))))
    page.display_image((31, (str(31), decode_cover(b"P6\n2 2\n255\n" + b"abc" * 4))))
    page.display_image((40, (str(40), decode_cover(portrait))))
    assert visible() == [30]
    page.add_rows(grid_listing(window, [33]).rows, index_missing=False)
    page.display_image((33, (str(33), decode_cover(portrait))))
    assert visible() == [33, 30]
    menu.setCurrentText("Landscape")
    page.display_image((32, (str(32), decode_cover(b"P6\n3 2\n255\n" + b"abc" * 6))))
    assert visible() == [32, 31]
    menu.setCurrentIndex(0)
    assert visible() == [33, 32, 31, 30]


def test_orientation_beyond_first_cached_batch(window, qtbot):
    page = window.by_kind("Bookmarks")
    listing = grid_listing(window, range(200, 460))
    listing.rows[-1].cover = SITE + "/tall"
    window.cache.store_thumbnail(SITE + "/tall", b"P6\n1 2\n255\nabcdef")
    page.render(listing, cached_details={})
    window.tabs.setCurrentWidget(page)
    assert page.view.count() == 260
    page.orientation_filter.setCurrentText("Portrait")
    qtbot.waitUntil(
        lambda: 459 in page.view.numbers and not page.view.numbers[459].isHidden()
    )
    assert page.view.numbers[200].isHidden()
    page.orientation_filter.setCurrentIndex(0)
    assert not page.view.numbers[200].isHidden()


def test_orientation_details_loaded_after_metadata(window, qtbot, monkeypatch):
    from threading import Event

    ready = Event()

    def read_cover(*args, **kwargs):
        ready.wait(5)
        return b"P6\n1 2\n255\nabcdef", True

    monkeypatch.setattr("empremote.torrents.image", read_cover)
    page = window.by_kind("Collages")
    page.add_rows(grid_listing(window, [35]).rows, index_missing=False)
    page.orientation_filter.setCurrentText("Portrait")
    store_fixture(window, 35, SITE + "/new")
    window.open_torrent(35)
    dock = window.details
    qtbot.waitUntil(lambda: dock.loader.isActive())
    assert page.view.numbers[35].isHidden()
    ready.set()
    qtbot.waitUntil(lambda: not dock.loader.isActive())
    assert dock.data.properties["Orientation"] == "Portrait"
    assert (
        dock.properties.findItems("Orientation", Qt.MatchExactly)[0].text(1)
        == "Portrait"
    )
    assert not page.view.numbers[35].isHidden()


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
    assert sizes_button.text() == "1 to <5 GB"
    assert page.title_filter.text() == "16"
    assert not visible()
    page.title_filter.clear()
    assert visible() == {4, 5}


def test_job_lock_ownership(window, qtbot):
    from threading import Event

    from empremote.jobs import Job

    window.preferences.threads.setValue(3)
    window.preferences.save()
    panel = window.centralWidget()
    first, second = Event(), Event()
    received = []

    def work(*, report):
        report("Working", 1, 2)
        assert first.wait(5)
        return "first"

    shared = window.job
    shared.start("First", work, received.append, lock_ui=False)
    assert panel.isEnabled()
    other = shared.start("Second", lambda report: second.wait(5), received.append)
    assert other is not shared and not panel.isEnabled()
    assert shared in window.activity.active and other in window.activity.active
    first.set()
    qtbot.waitUntil(lambda: received == ["first"])
    assert not panel.isEnabled()
    background = Job(panel, window.activity, background=True)
    background.start("Third", lambda report: True, None, lock_ui=True)
    qtbot.waitUntil(lambda: not background.isActive())
    assert not panel.isEnabled()
    second.set()
    qtbot.waitUntil(panel.isEnabled)
    assert received == ["first", True]


def test_overlapping_downloads(window, qtbot, monkeypatch, tmp_path):
    from threading import Event

    from PySide6.QtWidgets import QFileDialog

    window.preferences.threads.setValue(2)
    window.preferences.downloads.setText(str(tmp_path))
    window.preferences.save()
    page = window.by_kind("Collages")
    window.tabs.setCurrentWidget(page)
    page.render(
        tracker.Listing(
            window.site(), [("Group", grid_listing(window, [30, 31]).rows)], {}
        )
    )
    other = tmp_path / "picked"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(other))
    release = Event()
    calls = []

    def download(listing, items, folder, *, cache, open_after, report):
        report("Saving", 1, 2)
        if open_after:
            assert release.wait(5)
        calls.append(([row.number for row in items], folder, open_after))
        return len(items)

    monkeypatch.setattr(tracker, "download_torrents", download)
    page.view.numbers[30].setSelected(True)
    page.open_torrent.click()
    (first,) = window.batches
    assert page.view.isEnabled() and window.tabs.isEnabled()
    page.title_filter.setText("31")
    page.view.numbers[31].setSelected(True)
    page.download_to_folder.click()
    assert len(window.batches) == 2
    window.tabs.setCurrentWidget(window.status_page)
    qtbot.waitUntil(lambda: len(window.batches) == 1)
    assert calls == [([31], other, False)]
    assert window.activity.active[first].name == "Open torrents"
    assert window.activity.active[first].done == 1
    release.set()
    qtbot.waitUntil(lambda: not window.batches)
    assert calls[-1] == ([30], tmp_path, True)
    assert window.tabs.currentWidget() is window.status_page


@pytest.mark.parametrize("action", ["add", "remove", "bulk"])
def test_bookmark_batch_keeps_current_view(window, qtbot, monkeypatch, action):
    from threading import Event

    bookmarks = window.by_kind("Bookmarks")
    search = window.by_kind("Search")
    initial = [30, 31] if action == "add" else [32, 30, 31]
    updated = [32, 30, 31] if action == "add" else [30, 31]
    bookmarks.scanned(grid_listing(window, initial), index_missing=False)
    search.add_rows(grid_listing(window, [30, 31, 32]).rows, index_missing=False)
    window.tabs.setCurrentWidget(search)
    release = Event()
    targets = []
    result = grid_listing(window, updated)

    def change(site, items, mode, cache, *, report):
        assert release.wait(5)
        targets.append(([item.number for item in items], mode))
        return result

    if action == "bulk":
        monkeypatch.setattr(
            app.QMessageBox, "question", lambda *a, **kw: app.QMessageBox.Yes
        )
        monkeypatch.setattr(
            tracker,
            "remove_snatched",
            lambda site, cache, report: change(site, [], "bulk", cache, report=report),
        )
        bookmarks.remove_snatched_button.click()
    else:
        monkeypatch.setattr(tracker, "change_bookmarks", change)
        search.view.numbers[32].setSelected(True)
        search.change_bookmarks(action)
        search.view.clearSelection()
    assert window.tabs.isEnabled() and bookmarks.toolbar.isEnabled()
    assert bookmarks.pages_job in window.activity.active
    window.tabs.setCurrentWidget(bookmarks)
    bookmarks.title_filter.setText("31")
    bookmarks.view.numbers[31].setSelected(True)
    release.set()
    qtbot.waitUntil(lambda: not bookmarks.pages_job.isActive())
    assert targets == [([] if action == "bulk" else [32], action)]
    assert window.tabs.currentWidget() is bookmarks
    assert bookmarks.title_filter.text() == "31"
    assert bookmarks.view.numbers[31].isSelected()
    assert window.bookmark_ids == set(updated)
    assert set(bookmarks.view.numbers) == set(updated)


def test_torrent_download_buttons(window, qtbot, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog

    page = window.pages[0]
    listing = grid_listing(window, [17])
    source = key(window.site() + listing.rows[0].download)
    blob = torrent_file()
    window.cache.store_torrent_by_key(source, blob)
    page.render(listing)
    assert not page.open_torrent.isEnabled()
    assert not page.download_to_folder.isEnabled()
    page.view.selectAll()
    window.preferences.downloads.setText(str(tmp_path))
    window.preferences.save()
    other = tmp_path / "other"
    other.mkdir()
    picker = Mock(return_value=str(other))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", picker)
    launch = Mock()
    monkeypatch.setattr(tracker.os, "startfile", launch)
    page.download.click()
    qtbot.waitUntil(lambda: not window.batches)
    assert (tmp_path / "17.torrent").read_bytes() == blob
    launch.assert_not_called()
    page.open_torrent.click()
    qtbot.waitUntil(lambda: not window.batches)
    picker.assert_not_called()
    copy = tmp_path / "17 (1).torrent"
    launch.assert_called_once_with(copy)
    assert copy.read_bytes() == blob
    copy.unlink()
    assert window.cache.torrent_by_key(source) == blob
    page.download_to_folder.click()
    qtbot.waitUntil(lambda: not window.batches)
    picker.assert_called_once_with(page, "Download torrents", str(tmp_path))
    assert (other / "17.torrent").read_bytes() == blob
    assert window.preferences.downloads_folder == str(tmp_path)
    launch.assert_called_once()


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
    assert page.title_filter.text() == "demo"
    assert page.tags.included == {"blue"}
    assert all(item.isHidden() for item in page.view.numbers.values())
    page.title_filter.clear()
    assert not page.view.numbers[18].isHidden()


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_refresh_filtered_rank_order(window, qtbot, mode):
    pages = list(window.pages)
    for kind in (app.Collage, app.NotificationGroup, app.RankingGroup):
        group = kind(window)
        qtbot.addWidget(group)
        pages.append(group)
    for number in (30, 31, 32, 40):
        cache_tags(window, number, ["red", "blue"] if number == 32 else ["red"])

    for page in pages:

        def refresh(numbers, page=page):
            listing = grid_listing(window, numbers)
            for row in listing.rows:
                row.seeds = str(row.number - 29)
                row.grabbed = page.kind != "Bookmarks"
            if isinstance(page, (app.Collages, app.Top10)):
                listing.rows = [("Group", listing.rows)]
            page.render(listing)
            for n in numbers:
                page.display_image((n, (str(n), decode_cover(b"P6\n1 1\n255\nabc"))))

        def visible(page=page):
            return [
                page.item_id(item)
                for i in range(page.view.count())
                if not (item := page.view.item(i)).isHidden()
            ]

        page.layout_mode.setCurrentText(mode)
        if page.kind == "Top 10":
            page.limit.setValue(10)
        refresh([30, 31, 32, 40])
        if isinstance(page, app.Collages):
            page.collection.setCurrentText("Group")
        page.title_filter.setText("3")
        page.tags.query = "red"
        page.tags.toggle("red")
        page.tags.toggle("blue", True)
        page.size_filter.checks[1000, 5000].click()
        page.orientation_filter.setCurrentText("Landscape")
        if page.kind == "Bookmarks":
            page.hide_grabbed.setChecked(True)
        else:
            page.status_filter.setCurrentText("Grabbed")
        page.sort_order.setCurrentText("Most seeders first")
        refresh([40])
        assert not visible()
        assert "blue" in page.tags.excluded and not page.tags.index["blue"]
        for numbers in ([30, 31, 32, 40], [32, 31, 40, 30]):
            refresh(numbers)
            assert page.sort_order.currentText() == "Most seeders first"
            assert page.title_filter.text() == "3"
            assert page.tags.query == "red"
            assert page.tags.included == {"red"} and page.tags.excluded == {"blue"}
            assert page.orientation_filter.currentText() == "Landscape"
            assert page.size_filter.selected == [(1000, 5000)]
            if page.kind == "Bookmarks":
                assert page.hide_grabbed.isChecked() and page.hide_snatched.isChecked()
            else:
                assert page.status_filter.currentText() == "Grabbed"
            if isinstance(page, app.Collages):
                assert page.collection.currentText() == "Group"
            assert visible() == [31, 30]
        page.tags.toggle("blue")
        refresh([31, 32])
        assert page.tags.exclusive == "blue"
        assert visible() == [32]
        page.tags.clear_filters()
        page.title_filter.clear()
        refresh([30, 40])
        assert visible() == [40, 30]
        assert not page.tags.active_names()


@pytest.mark.parametrize("deferred", [False, True])
def test_new_filter_tracks_membership_and_status(window, deferred):
    page = window.by_kind("Search")
    menu = page.status_filter
    assert [menu.itemText(i) for i in range(menu.count())] == [
        "All Torrents",
        "New",
        "Snatched",
        "Grabbed",
        "Bookmarked",
    ]
    menu.setCurrentText("New")
    page.sort_order.setCurrentText("Title Z–A")
    rows = grid_listing(window, [30, 31, 32, 33, 34, 40]).rows
    rows[1].grabbed = True
    rows[2].snatched = rows[3].snatched = True
    bookmarks = window.by_kind("Bookmarks")
    bookmarks.apply_bookmark_change(grid_listing(window, [33, 34]))
    if deferred:
        page.cached_details = {}
        page.cached_rows(rows)
    else:
        page.add_rows(rows, index_missing=False)
    page.title_filter.setText("3")

    def visible():
        return [
            page.item_id(item)
            for i in range(page.view.count())
            if not (item := page.view.item(i)).isHidden()
        ]

    assert visible() == [31, 30]
    bookmarks.apply_bookmark_change(grid_listing(window, [30, 33, 34]))
    assert visible() == [31]
    bookmarks.apply_bookmark_change(grid_listing(window, [34]))
    assert visible() == [31, 30]
    page.update_statuses(window.site(), {31: (True, True), 32: (False, False)})
    assert visible() == [32, 30]
    assert page.title_filter.text() == "3"
    assert page.sort_order.currentText() == "Title Z–A"


def test_refresh_late_tags_and_sort_values(window):
    page = window.by_kind("Search")
    cache_tags(window, 30, ["red"])
    page.render(grid_listing(window, [30]))
    page.tags.toggle("red")
    page.status_filter.setCurrentText("New")
    page.sort_order.setCurrentText("Newest uploads first")
    page.render(grid_listing(window, [31, 32]))
    assert "red" in page.tags.included and not page.tags.index["red"]
    assert all(item.isHidden() for item in page.view.numbers.values())
    for n, day in [(31, 1), (32, 2)]:
        data = details.Details(
            n,
            str(n),
            "",
            {"Tags": ["red"], "Uploaded": f"Jan {day:02} 2026, 01:00"},
            [],
            "",
            [],
        )
        page.advance_index((data, False))
        assert not page.view.numbers[n].isHidden()
        assert page.item_id(page.view.item(0)) == n
    assert page.status_filter.currentText() == "New"
    assert page.sort_order.currentText() == "Newest uploads first"
    page.render(grid_listing(window, []))
    page.tags.clear_filters()
    assert not page.tags.active_names()
    page.render(grid_listing(window, [33]))
    assert not page.view.numbers[33].isHidden()


def test_bookmark_refresh_resorts_status_changes(window):
    page = window.by_kind("Bookmarks")
    page.sort_order.setCurrentText("Grabbed first")
    page.title_filter.setText("3")
    for grabbed in (31, 30, 31):
        listing = grid_listing(window, [30, 31])
        for row in listing.rows:
            row.download = None
            row.grabbed = row.number == grabbed
        page.scanned(listing, index_missing=False)
        assert page.item_id(page.view.item(0)) == grabbed
        assert page.sort_order.currentText() == "Grabbed first"


def test_tags_dock_and_scopes(window, qtbot):
    from PySide6.QtWidgets import QDockWidget, QSplitter

    dock = window.tags_dock
    assert [
        d for d in window.findChildren(QDockWidget) if d.windowTitle() == "Tags"
    ] == [dock]
    assert window.dockWidgetArea(dock) == Qt.RightDockWidgetArea
    assert dock.y() > window.details.y()
    assert not any(page.findChildren(QSplitter) for page in window.pages)
    assert [dock.scope.itemText(i) for i in range(dock.scope.count())] == [
        "All Tags",
        "Current View",
        "On-Screen Torrents",
    ]
    assert dock.scope.currentIndex() == 0
    search = window.by_kind("Search")
    cache_tags(window, 18, ["blue", "blue", "demo"])
    cache_tags(window, 19, ["outside"])
    window.cache.store_details(
        "https://other.invalid", 20, {"properties": {"Tags": ["other"]}}
    )
    search.add_rows(grid_listing(window, [17, 18]).rows, index_missing=False)
    window.tabs.setCurrentWidget(search)
    qtbot.waitUntil(lambda: dock.counts == {"demo": 2, "blue": 1, "outside": 1})
    cache_tags(window, 21, ["new"])
    qtbot.waitUntil(lambda: "new" in dock.items)
    cache_tags(window, 21, ["edited"])
    qtbot.waitUntil(lambda: "edited" in dock.items and "new" not in dock.items)
    dock.search.setText("OUT")
    assert dock.summary.text() == "1"
    dock.list.toggled.emit("outside", False)
    assert all(i.isHidden() for i in search.view.numbers.values())
    dock.scope.setCurrentText("Current View")
    assert dock.counts == {"demo": 2, "blue": 1}
    assert dock.summary.text() == "0"
    assert dock.clear.isEnabled()
    dock.scope.setCurrentText("On-Screen Torrents")
    assert not dock.items
    assert search.tags.included == {"outside"}
    assert dock.search.text() == "OUT"
    dock.clear.click()
    qtbot.waitUntil(lambda: dock.counts == {"demo": 2, "blue": 1})
    dock.scope.setCurrentText("All Tags")
    dock.search.clear()
    dock.list.toggled.emit("blue", True)
    dock.list.toggled.emit("demo", False)
    dock.search.setText("demo")
    other = window.by_kind("Collages")
    other.add_rows(grid_listing(window, [19]).rows, index_missing=False)
    window.tabs.setCurrentWidget(other)
    assert not dock.search.text()
    assert not dock.clear.isEnabled()
    dock.scope.setCurrentText("Current View")
    assert dock.counts == {"outside": 1}
    dock.list.toggled.emit("outside", True)
    dock.list.toggled.emit("outside", False)
    dock.search.setText("side")
    window.tabs.setCurrentWidget(search)
    assert dock.search.text() == "demo"
    assert search.tags.included == {"demo"} and search.tags.excluded == {"blue"}
    assert dock.items["blue"].text() == "blue (1)  (excluded)"
    assert search.view.numbers[18].isHidden()
    window.tabs.setCurrentWidget(other)
    assert dock.search.text() == "side" and other.tags.exclusive == "outside"
    dock.setFloating(True)
    assert dock.isFloating()
    dock.close()
    assert dock.isHidden()
    dock.toggleViewAction().trigger()
    assert dock.isVisible()
    dock.setFloating(False)
    window.addDockWidget(Qt.LeftDockWidgetArea, dock)
    assert window.dockWidgetArea(dock) == Qt.LeftDockWidgetArea
    window.host.setCurrentText("https://other.invalid")
    dock.scope.setCurrentText("All Tags")
    qtbot.waitUntil(lambda: dock.counts == {"other": 1})


def test_tag_scope_includes_deferred_notifications(window, qtbot):
    dock = window.tags_dock
    page = window.notifications
    rows = grid_listing(window, range(100, 400)).rows
    listing = tracker.Listing(
        window.site(), [("First", rows[:200]), ("Second", rows[200:])], {}
    )
    cached = {row.number: (["common"], "", None) for row in rows}
    cached[399] = (["common", "tail"], "", None)
    page.render(listing, cached_details=cached)
    window.tabs.setCurrentWidget(page)
    dock.scope.setCurrentText("Current View")
    assert page.view.count() == 300
    assert dock.counts == {"common": 300, "tail": 1}
    page.title_filter.setText("100")
    page.view.numbers[100].setSelected(True)
    assert dock.counts == {"common": 300, "tail": 1}
    dock.scope.setCurrentText("On-Screen Torrents")
    qtbot.waitUntil(lambda: dock.counts == {"common": 1})
    dock.scope.setCurrentText("Current View")
    page.collection.setCurrentIndex(2)
    qtbot.waitUntil(lambda: dock.counts == {"common": 100, "tail": 1})
    assert page.title_filter.text() == "100"
    page.open_button.click()
    group = window.tabs.currentWidget()
    assert dock.page is group
    assert dock.scope.currentText() == "All Tags"
    dock.scope.setCurrentText("Current View")
    assert dock.counts == {"common": 100, "tail": 1}
    dock.scope.setCurrentText("All Tags")
    window.close_tab(group)
    assert dock.page is not group
    window.tabs.setCurrentWidget(page)
    assert dock.page is page
    assert dock.scope.currentText() == "Current View"


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_on_screen_tags(window, qtbot, mode):
    page = window.by_kind("Search")
    dock = window.tags_dock
    view = page.view
    view.setFixedSize(460, 255)
    page.layout_mode.setCurrentText(mode)
    for n in range(30, 50):
        cache_tags(window, n, ["shared", f"tile-{n}"])
    page.add_rows(grid_listing(window, range(30, 50)).rows, index_missing=False)
    window.tabs.setCurrentWidget(page)
    bar = view.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0 and not view.unchecked)
    qtbot.waitUntil(lambda: "tile-49" in dock.items)
    assert dock.counts["shared"] == 20
    bar.setValue(bar.maximum())
    assert dock.counts["shared"] == 20
    dock.scope.setCurrentText("Current View")
    bar.setValue(0)
    assert dock.counts["shared"] == 20 and "demo" not in dock.items
    dock.scope.setCurrentText("On-Screen Torrents")

    def matches_viewport():
        visible = [
            n
            for n, item in view.numbers.items()
            if not item.isHidden()
            and view.viewport().rect().intersects(view.visualItemRect(item))
        ]
        expected = {f"tile-{n}": 1 for n in visible}
        if visible:
            expected["shared"] = len(visible)
        return dock.counts == expected

    qtbot.waitUntil(matches_viewport)
    assert "tile-30" in dock.items and "tile-49" not in dock.items
    view.numbers[30].setSelected(True)
    bar.setValue(view.visualItemRect(view.numbers[30]).bottom())
    qtbot.waitUntil(matches_viewport)
    assert "tile-30" in dock.items
    bar.setValue(bar.value() + 1)
    qtbot.waitUntil(matches_viewport)
    assert "tile-30" not in dock.items
    bar.setValue(bar.maximum())
    qtbot.waitUntil(matches_viewport)
    assert "tile-49" in dock.items and "tile-30" not in dock.items
    bar.setValue(0)
    page.sort_order.setCurrentText("Title Z–A")
    qtbot.waitUntil(matches_viewport)
    assert "tile-49" in dock.items
    view.setFixedSize(650, 440)
    qtbot.waitUntil(matches_viewport)
    qtbot.waitUntil(lambda: dock.counts["shared"] > 4)
    page.display_image((49, (str(49), decode_cover(b"P6\n1 4\n255\n" + b"abc" * 4))))
    if mode == "Masonry":
        qtbot.waitUntil(lambda: view.visualItemRect(view.numbers[49]).height() > 440)
        qtbot.waitUntil(matches_viewport)
    page.layout_mode.setCurrentText("Masonry" if mode == "Grid" else "Grid")
    qtbot.waitUntil(matches_viewport)
    page.title_filter.setText("35")
    qtbot.waitUntil(lambda: dock.counts == {"shared": 1, "tile-35": 1})
    cache_tags(window, 35, ["late"])
    qtbot.waitUntil(lambda: dock.counts == {"late": 1})
    page.title_filter.setText("absent")
    qtbot.waitUntil(lambda: not dock.items)


def test_shared_grid_tags(window, qtbot):
    cache_tags(window, 18, ["blue", "demo", "blue"])
    cache_tags(window, 19, ["blue"])
    page = window.by_kind("Bookmarks")
    search = window.by_kind("Search")
    page.render(grid_listing(window, [17, 18, 18, 19]))
    window.tabs.setCurrentWidget(page)
    tags = window.tags_dock
    tags.scope.setCurrentText("Current View")
    qtbot.waitUntil(lambda: len(page.tags.indexed) == 3)
    assert page.tags.index == {"demo": {17, 18}, "blue": {18, 19}}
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
    assert visible() == [17, 18, 19]
    click("demo")
    assert visible() == [19]
    click("demo")
    assert visible() == [17, 18]
    assert tags.items["demo"].text() == "demo (2)  (exclusive)"
    assert not page.download.isEnabled()
    click("demo")
    assert visible() == [18, 19]
    assert tags.items["demo"].text() == "demo (2)"
    click("demo", Qt.ControlModifier)
    tags.invert.click()
    assert visible() == [17]
    tags.clear.click()
    assert visible() == [17, 18, 19]
    click("demo", Qt.ControlModifier)
    assert visible() == [19]
    qtbot.keyClick(tags.list, Qt.Key_Space, Qt.ControlModifier)
    assert visible() == [17, 18, 19]
    qtbot.keyClick(tags.list, Qt.Key_Space)
    qtbot.keyClick(tags.list, Qt.Key_Return)
    qtbot.keyClick(tags.list, Qt.Key_Space)
    assert visible() == [17, 18]
    assert tags.clear.isEnabled()
    click("blue", Qt.ControlModifier)
    assert visible() == [17]
    click("blue")
    assert visible() == [18, 19]
    assert tags.items["demo"].text() == "demo (2)"
    tags.clear.click()
    assert visible() == [17, 18, 19]
    click("blue", Qt.ControlModifier)
    cache_tags(window, 20, ["green", "demo"])
    page.add_rows(grid_listing(window, [19, 20]).rows, prepend=True)
    assert len(page.tags.indexed) == 4
    assert visible() == [17, 20]
    tags.clear.click()
    click("demo")
    assert visible() == [17, 18, 20]
    qtbot.waitUntil(lambda: tags.items["demo"].text() == "demo (3)  (included)")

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
    assert not page.tags.included


def test_notifications(window, qtbot, monkeypatch):
    url = window.site() + tracker.NOTIFICATIONS

    def group(name, numbers):
        rows = "".join(
            f"""<tr class="torrent">
            <td><input type="checkbox" value="{n + 100}"></td>
            <td><a title="Download Torrent" href="/download?id={n + 100}"></a>
            <a href="/torrents.php?id={n}">Result {n}</a></td>
            <td class="nobr"><span class="time">Dec 18 2026, 17:37</span></td>
            <td class="nobr">2 GiB</td><td>4</td><td>27</td><td>3</td></tr>"""
            for n in numbers
        )
        return f"""<div class="head">Matches for filter {name} (<a>Clear</a>)</div>
        <table class="torrent_table"><form>{rows}</form></table>"""

    from threading import Event

    second_page = Event()
    next_url = url + "&page=2"

    def response(request, *, timeout, headers=None):
        if headers:
            return Mock()
        if request == url:
            pager = '<a href="/torrents.php?action=notify&page=2">Next &gt;</a>'
            numbers = [17]
        else:
            assert request == next_url
            assert second_page.wait(5)
            pager = ""
            numbers = [17, 18, 19]
        html = f"""<script>var authkey = "fixture";</script>
        <div id="userinfo_username"><a href="/user.php?id=1">Test</a></div>
        <div id="content">{pager}
        {group("compiled", numbers)}{group("Other", [20])}</div>"""
        return Mock(url=request, content=html.encode())

    client = Mock()
    client.get.side_effect = response
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    confirm = Mock()
    monkeypatch.setattr(app.QMessageBox, "warning", confirm)
    page = window.by_kind("Notifications")
    window.tabs.setCurrentWidget(page)
    assert page.clear_button.text() == "Clear Notifications (0)"
    assert not page.clear_button.isEnabled()
    qtbot.waitUntil(lambda: page.view.count() == 2)
    assert page.pages_job.isActive()
    assert not page.refresh_button.isEnabled()
    assert not window.connection.isEnabled()
    page.collection.setCurrentText("compiled")
    assert list(page.view.numbers) == [17]
    second_page.set()
    qtbot.waitUntil(lambda: not page.pages_job.isActive())
    assert window.connection.isEnabled()
    assert page.collection.currentText() == "compiled"
    assert page.collection.count() == 3
    assert window.cache.measure(report=Mock())["notifications"][0] == 4
    page.reset()
    page.restore()
    qtbot.waitUntil(lambda: not page.restore_job.isActive())
    assert page.collection.currentText() == "compiled"
    assert list(page.view.numbers) == [17, 18, 19]
    page.open_button.click()
    group_tab = window.tabs.currentWidget()
    assert group_tab.count_label.text() == "3 torrents"
    group_tab.view.numbers[17].setSelected(True)
    assert group_tab.clear_button.text() == "Clear Notifications (1)"
    group_tab.view.numbers[18].setSelected(True)
    assert group_tab.clear_button.text() == "Clear Notifications (2)"
    group_tab.clear_button.click()
    assert window.tabs.isEnabled()
    qtbot.waitUntil(lambda: not window.batches)
    confirm.assert_not_called()
    assert [call.args[0] for call in client.get.call_args_list] == [
        url,
        next_url,
        window.site()
        + "/torrents.php?action=notify_clearitem&torrentid=117&auth=fixture",
        window.site()
        + "/torrents.php?action=notify_clearitem&torrentid=118&auth=fixture",
    ]
    assert list(group_tab.view.numbers) == [19]
    assert group_tab.clear_button.text() == "Clear Notifications (0)"
    assert not group_tab.clear_button.isEnabled()
    assert list(page.view.numbers) == [19]
    page.collection.setCurrentIndex(0)
    assert list(page.view.numbers) == [19, 20]
    assert tracker.cached_notifications(window.site(), window.cache) == page.listing

    second_page.clear()
    window.tabs.setCurrentWidget(page)
    page.refresh_button.click()
    qtbot.waitUntil(lambda: 17 in page.view.numbers)
    assert page.pages_job.isActive()
    assert 19 in page.view.numbers
    assert (
        tracker.cached_notifications(window.site(), window.cache).rows[0][1][0].number
        == 19
    )
    page.pages_job.cancel_sequence()
    second_page.set()
    qtbot.waitUntil(lambda: not page.pages_job.isActive())
    assert list(page.view.numbers) == [19, 20]
    assert list(group_tab.view.numbers) == [19]
    page.refresh_button.click()
    qtbot.waitUntil(lambda: not page.pages_job.isActive())
    assert list(group_tab.view.numbers) == [17, 18, 19]
    assert tracker.cached_notifications(window.site(), window.cache) == page.listing


def test_stop_during_notification_clear(window, qtbot, monkeypatch):
    from threading import Event
    from urllib.parse import urlsplit

    page = window.notifications
    window.preferences.threads.setValue(2)
    window.preferences.save()
    cleared = Mock(wraps=page.cleared)
    monkeypatch.setattr(page, "cleared", cleared)
    rows = grid_listing(window, [17, 18]).rows
    listing = tracker.Listing(
        window.site() + tracker.NOTIFICATIONS,
        [("Group", rows)],
        {},
        f"{urlsplit(window.site()).hostname}/1",
        {row.download: f"/clear/{row.number}" for row in rows},
    )
    window.cache.store_notifications(listing)
    page.render(listing)
    window.tabs.setCurrentWidget(page)
    requested = Event()
    finish = Event()

    def clear(*args, **kwargs):
        requested.set()
        assert finish.wait(5)
        return Mock()

    client = Mock()
    client.get.side_effect = clear
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    page.view.selectAll()
    assert page.clear_button.text() == "Clear Notifications (2)"
    page.view.clearSelection()
    assert page.clear_button.text() == "Clear Notifications (0)"
    assert not page.clear_button.isEnabled()
    page.view.selectAll()
    page.clear_button.click()
    qtbot.waitUntil(requested.is_set)
    assert window.tabs.isEnabled()
    page.view.clearSelection()
    page.view.numbers[18].setSelected(True)
    window.tabs.setCurrentWidget(window.status_page)
    (clearing,) = window.batches
    window.job.start("Unrelated", lambda report: 1, None, lock_ui=False)
    qtbot.waitUntil(lambda: not window.job.isActive())
    cleared.assert_not_called()
    clearing.cancel_sequence()
    finish.set()
    qtbot.waitUntil(lambda: not window.batches)
    client.get.assert_called_once()
    cleared.assert_called_once_with({"/clear/17"})
    assert list(page.view.numbers) == [18]
    assert page.view.numbers[18].isSelected()
    assert tracker.cached_notifications(window.site(), window.cache) == page.listing


def test_notification_scan_replaces_only_completed_snapshot(tmp_path, monkeypatch):
    cache = app.Cache(tmp_path / "notifications.duckdb")
    url = SITE + tracker.NOTIFICATIONS
    account = "test.invalid/1"

    def listing(number, pages):
        row = tracker.Torrent(
            str(number), "1 GiB", "1", "0", f"/get/{number}", "", number
        )
        return tracker.Listing(
            url, [("Group", [row])], pages, account, {row.download: f"/clear/{number}"}
        )

    old = listing(17, {})
    cache.store_notifications(old)
    assert not tracker.cached_notifications("https://other.invalid", cache).rows
    first = listing(18, {"Next >": "?page=2", "Last >>": "?page=2"})
    last = listing(19, {})
    client = Mock()
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    monkeypatch.setattr(tracker, "read_page", Mock(side_effect=[(first, 1), None]))
    monkeypatch.setattr(tracker, "stop_requested", Mock(side_effect=[False, True]))
    publish = Mock()
    tracker.scan_notifications(SITE, cache, publish, report=Mock())
    publish.assert_called_once_with(first)
    assert tracker.cached_notifications(SITE, cache) == old

    monkeypatch.setattr(tracker, "stop_requested", lambda: False)
    monkeypatch.setattr(tracker, "read_page", Mock(side_effect=[(first, 1), (last, 2)]))
    result = tracker.scan_notifications(SITE, cache, Mock(), report=Mock())
    assert [row.number for row in result.rows[0][1]] == [18, 19]
    assert tracker.cached_notifications(SITE, cache) == result
    empty = tracker.Listing(url, [], {}, account)
    cache.store_notifications(empty)
    assert not tracker.cached_notifications(SITE, cache).rows


def test_collage_grid(window, qtbot, monkeypatch):
    collages = window.pages[1]
    rows = grid_listing(window, [17]).rows
    other = grid_listing(window, [17, 18]).rows
    fetch = Mock(
        return_value=tracker.Listing(
            window.site() + tracker.COLLAGES,
            [("Collection", rows), ("Other", other)],
            {},
        )
    )
    monkeypatch.setattr(tracker, "fetch", fetch)
    window.tabs.setCurrentWidget(collages)
    assert not window.job.isActive()
    fetch.assert_not_called()
    assert not collages.fetch_button.isEnabled()
    assert not collages.index_button.isEnabled()
    collages.refresh_button.click()
    qtbot.waitUntil(lambda: not window.job.isActive())
    fetch.assert_called_once()
    assert list(collages.view.numbers) == [17, 18]
    assert collages.count_label.text() == "2 torrents"
    assert not collages.index_numbers
    assert not collages.index_timer.isActive()
    assert not collages.index_job.isActive()
    assert collages.index_button.isEnabled()
    collages.collection.setCurrentText("Collection")
    assert list(collages.view.numbers) == [17]
    assert collages.count_label.text() == "1 torrent"
    assert not collages.index_button.isEnabled()
    collages.open_button.click()
    grid = window.tabs.currentWidget()
    assert isinstance(grid, app.TorrentGrid)
    assert window.tabs.tabText(window.tabs.currentIndex()) == "Collection"
    assert not grid.index_timer.isActive()
    assert not grid.index_numbers
    assert grid.tags.index == {"demo": {17}}
    grid.view.selectAll()
    assert grid.selected() == rows
    assert grid.download.isEnabled()
    grid.view.itemDoubleClicked.emit(grid.view.item(0))
    assert window.tabs.currentWidget().number == 17
    window.close_tab(grid)
    assert window.tabs.indexOf(grid) == -1


def test_collage_indexes_only_on_request(window, qtbot):
    store_fixture(window, 18, "")
    page = window.pages[1]
    rows = grid_listing(window, [17, 18]).rows
    page.render(tracker.Listing(window.site(), [("Collection", rows)], {}))
    window.tabs.setCurrentWidget(page)
    page.collection.setCurrentIndex(1)
    page.open_button.click()
    grid = window.tabs.currentWidget()
    assert grid.tags.indexed == {17}
    assert not grid.index_numbers
    assert not grid.index_timer.isActive()
    grid.index_button.click()
    assert grid.index_job.total == 1
    qtbot.waitUntil(lambda: not grid.index_job.isActive())
    assert grid.tags.indexed == {17, 18}
    assert not grid.index_button.isEnabled()
    window.close_tab(grid)
    assert not page.index_job.isActive()
    page.view.setCurrentItem(page.view.item(0))
    window.tabs.setCurrentWidget(window.status_page)
    window.tabs.setCurrentWidget(page)
    assert not window.details.delay.isActive()
    assert not page.index_timer.isActive()


def test_replaced_grid_discards_inflight_details(window, qtbot, monkeypatch):
    from threading import Event

    started = Event()
    release = Event()

    def fetch(cache, site, number, source, item, report):
        started.set()
        release.wait(timeout=3)
        return torrent_file(), False

    monkeypatch.setattr(details, "torrent_bytes", fetch)
    search = window.pages[2]
    window.tabs.setCurrentWidget(search)
    search.render(grid_listing(window, [21]))
    qtbot.waitUntil(started.is_set)
    search.render(grid_listing(window, [17]))
    release.set()
    qtbot.waitUntil(lambda: len(search.tags.indexed) == 1)
    assert search.tags.index == {"demo": {17}}
    assert list(search.view.numbers) == [17]


def right_click_torrent(page, qtbot, number):
    view = page.view
    pos = view.visualItemRect(view.numbers[number]).center()
    qtbot.mouseClick(view.viewport(), Qt.RightButton, pos=pos)
    view.customContextMenuRequested.emit(pos)
    assert page.item_menu.isVisible()
    return {action.text(): action for action in page.item_menu.actions()}


def test_grid_menu_scope(window, qtbot):
    pages = list(window.pages)
    for kind in (app.Collage, app.NotificationGroup, app.RankingGroup):
        group = kind(window)
        qtbot.addWidget(group)
        pages.append(group)
    for page in pages:
        actions = {action.text(): action for action in page.item_menu.actions()}
        for label in ("Open Torrents", "Download Torrents", "Download to Folder"):
            assert not actions[label].isEnabled()
        if isinstance(page, app.NotificationActions):
            assert not actions["Clear Notifications (0)"].isEnabled()
        else:
            assert not any(name.startswith("Clear Notifications") for name in actions)


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
@pytest.mark.parametrize("selection_mode", [False, True])
def test_file_menu_actions(window, qtbot, monkeypatch, tmp_path, mode, selection_mode):
    from PySide6.QtWidgets import QFileDialog

    page = window.by_kind("Search")
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    page.select_mode.setChecked(selection_mode)
    page.listing = grid_listing(window, [17, 18, 19])
    page.view.populate(page.listing.rows)
    for number in (18, 19):
        store_fixture(window, number, SITE + "/cover")
    page.view.numbers[17].setSelected(True)
    page.view.numbers[18].setSelected(True)
    picker = Mock(return_value=str(tmp_path))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", picker)
    start = Mock()
    monkeypatch.setattr(window, "start_batch", start)
    default = window.preferences.downloads_folder
    for target, expected in [(18, [17, 18]), (19, [19])]:
        for label, folder, launch in (
            ("Open Torrents", default, True),
            ("Download Torrents", default, False),
            ("Download to Folder", tmp_path, False),
        ):
            actions = right_click_torrent(page, qtbot, target)
            assert actions[label].isEnabled()
            actions[label].trigger()
            page.item_menu.hide()
            start.assert_called_once()
            _, operation, _ = start.call_args.args
            assert operation.func is tracker.download_torrents
            listing, items, path = operation.args
            assert listing is page.listing
            assert [row.number for row in items] == expected
            assert str(path) == str(folder)
            assert operation.keywords["open_after"] is launch
            start.reset_mock()
        picker.assert_called_once_with(page, "Download torrents", default)
        picker.reset_mock()
    picker.return_value = ""
    right_click_torrent(page, qtbot, 19)["Download to Folder"].trigger()
    page.item_menu.hide()
    picker.assert_called_once()
    start.assert_not_called()


@pytest.mark.parametrize("group", [False, True])
def test_clear_menu_action(window, qtbot, monkeypatch, group):
    page = window.notifications
    for number in (18, 19):
        store_fixture(window, number, SITE + "/cover")
    rows = grid_listing(window, [17, 18, 19]).rows
    listing = tracker.Listing(
        window.site() + tracker.NOTIFICATIONS,
        [("Group", rows)],
        {},
        tracker.urlsplit(window.site()).hostname + "/1",
        {row.download: f"/clear/{row.number}" for row in rows},
    )
    window.cache.store_notifications(listing)
    page.render(listing)
    window.tabs.setCurrentWidget(page)
    if group:
        page.collection.setCurrentIndex(1)
        page.open_button.click()
        page = window.tabs.currentWidget()
        page.layout_mode.setCurrentText("Masonry")
    client = Mock()
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    page.view.numbers[17].setSelected(True)
    page.view.numbers[18].setSelected(True)
    target = 18 if group else 19
    expected = [17, 18] if group else [19]
    actions = right_click_torrent(page, qtbot, target)
    clear = actions[f"Clear Notifications ({len(expected)})"]
    assert clear.text() == page.clear_button.text()
    assert clear.isEnabled() and page.clear_button.isEnabled()
    clear.trigger()
    page.item_menu.hide()
    assert not clear.isEnabled() and not page.clear_button.isEnabled()
    (job,) = window.batches
    assert window.activity.active[job].name == "Clear selected notifications"
    qtbot.waitUntil(lambda: not window.batches)
    assert [call.args[0] for call in client.get.call_args_list] == [
        window.site() + f"/clear/{number}" for number in expected
    ]
    for grid in (page, window.notifications):
        assert set(grid.view.numbers) == {17, 18, 19} - set(expected)
        assert (
            grid.clear_action.text()
            == grid.clear_button.text()
            == "Clear Notifications (0)"
        )
    assert (
        tracker.cached_notifications(window.site(), window.cache)
        == window.notifications.listing
    )


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_torrent_menu(window, qtbot, monkeypatch, mode):
    # Right-clicking a row also starts the detail dock's delayed lookup.
    store_fixture(window, 18, SITE + "/cover")
    store_fixture(window, 19, SITE + "/cover")
    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    page.view.populate(grid_listing(window, [17, 18, 19]).rows)
    open_url = Mock()
    monkeypatch.setattr(QDesktopServices, "openUrl", open_url)
    start = Mock()
    monkeypatch.setattr(window.pages[0].pages_job, "enqueue", start)
    view = page.view
    view.item(0).setSelected(True)
    view.item(1).setSelected(True)
    for number, label, action, numbers in [
        (18, "Bookmark", "add", [17, 18]),
        (19, "Remove Bookmark", "remove", [19]),
    ]:
        actions = right_click_torrent(page, qtbot, number)
        actions["Open in Browser"].trigger()
        open_url.assert_called_once_with(
            QUrl(f"{window.site()}/torrents.php?id={number}")
        )
        open_url.reset_mock()
        actions[label].trigger()
        page.item_menu.hide()
        _, operation, count, receive = start.call_args.args
        assert count == len(numbers)
        assert operation.func is tracker.change_bookmarks
        assert [row.number for row in operation.args[1]] == numbers
        assert operation.args[2] == action
        assert receive == window.pages[0].apply_bookmark_change


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_bookmark_indicator(window, qtbot, mode):
    from PySide6.QtGui import QPixmap

    bookmarks, search = window.by_kind("Bookmarks"), window.by_kind("Search")
    window.tabs.setCurrentWidget(search)
    search.layout_mode.setCurrentText(mode)
    view = search.view
    view.populate(grid_listing(window, [17]).rows)
    cover = QPixmap(208, 156)
    cover.fill(Qt.red)
    item = view.item(0)
    view.doItemsLayout()
    view.set_cover(17, "fixture", cover.size(), cover.toImage())
    view.setCurrentItem(item)
    qtbot.waitUntil(lambda: window.details.data is not None)
    tree = window.details.properties
    status = tree.findItems("Bookmarked", Qt.MatchExactly)[0]

    def color():
        rect = view.visualItemRect(item)
        image = view.viewport().grab(rect).toImage()
        scale = image.devicePixelRatio()
        return image.pixelColor(
            round((rect.width() - 18) * scale), round(14 * scale)
        ).name()

    assert status.text(1) == "No"
    assert color() == "#ff0000"
    bookmarks.scanned(grid_listing(window, [17]), index_missing=False)
    assert status.text(1) == "Yes"
    assert color() == "#ffcf40"
    bookmarks.scanned(grid_listing(window, []), index_missing=False)
    assert status.text(1) == "No"
    assert color() == "#ff0000"


def test_cover_layouts(window, qtbot):
    from PySide6.QtGui import QPixmap

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    view = page.view
    view.setFixedSize(500, 340)
    view.populate(grid_listing(window, [17, 18, 19]).rows)
    first, second, third = (view.item(i) for i in range(3))
    for item, height in zip((first, second, third), (200, 50, 100)):
        assert not view.indexFromItem(item).data(Qt.ToolTipRole)
        pixmap = QPixmap(100, height)
        pixmap.fill(Qt.red)
        view.set_cover(item.info.number, str(height), pixmap.size(), pixmap.toImage())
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
    first.hidden = True
    view.rebuild()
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
    assert all(search.view.item(i).cover_size is not None for i in range(2))
    download.assert_not_called()


def test_covers_appear_during_indexing(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    page = window.pages[0]
    listing = grid_listing(window, [21, 22, 23])
    listing.rows[0].cover = SITE + "/21"
    listing.rows[1].cover = SITE + "/22"
    release_image, release_index = Event(), Event()

    def open_image(url, timeout):
        if url == SITE + "/22":
            release_image.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    def read_bytes(cache, site, number, source, item, report):
        if number == 21:
            release_index.wait(5)
        return torrent_file(), True

    request = Mock(side_effect=open_image)
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(details, "torrent_bytes", read_bytes)
    page.render(listing)
    window.tabs.setCurrentWidget(page)
    items = page.view.numbers
    qtbot.waitUntil(
        lambda: page.index_job.isActive() and items[21].cover_size is not None
    )
    assert items[22].cover_size is None and items[23].cover_size is None
    assert page.view.loader.isActive()
    release_index.set()
    qtbot.waitUntil(lambda: page.index_position == 3)
    release_image.set()
    qtbot.waitUntil(lambda: all(item.cover_size is not None for item in items.values()))
    assert request.call_count == 3
    assert not page.view.loader.isActive()


def test_stop_restored_covers(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    page = window.pages[0]
    rows = grid_listing(window, range(100, 165)).rows
    for row in rows:
        row.cover = SITE + f"/{row.number}"
    account = tracker.urlsplit(window.site()).hostname + "/1"
    window.cache.store_bookmarks(account, rows)
    release = Event()

    def open_image(url, timeout):
        release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    request = Mock(side_effect=open_image)
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    page.restore()
    window.tabs.setCurrentWidget(page)
    qtbot.waitUntil(lambda: request.called)
    assert page.cover_queue
    assert not page.index_job.isActive() and not page.index_numbers
    window.activity.controls[0].stop.click()
    release.set()
    qtbot.waitUntil(lambda: not window.activity.active)
    assert not page.cover_queue
    assert request.call_count <= window.activity.image_threads
    assert all(item.cover_size is None for item in page.view.numbers.values())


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
        return tracker.Listing(url, rows, pages, account), number

    data = b"P6\n1 1\n255\nabc"

    def open_image(url, timeout):
        if url != SITE + "/18":
            assert download.wait(5)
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
    assert page.footer.itemAt(4).widget() is page.fetch_button
    assert [page.item_id(page.view.item(i)) for i in range(4)] == [18, 19, 20, 17]
    assert not page.index_numbers
    qtbot.waitUntil(lambda: page.view.numbers[17].cover_size is not None)
    qtbot.waitUntil(lambda: page.view.numbers[18].cover_size is not None)
    request.assert_called_once_with(SITE + "/18", timeout=20)
    page.title_filter.setText("18")
    page.fetch_button.click()
    qtbot.waitUntil(lambda: window.activity.progress.maximum() == 2)
    assert not page.fetch_button.isEnabled()
    download.set()
    qtbot.waitUntil(lambda: page.fetch_button.isEnabled())
    assert all(item.cover_size is not None for item in page.view.numbers.values())
    assert window.cache.thumbnail(SITE + "/20")[8:12] == b"WEBP"
    assert "[Fetch Images] Queued 2 of 4" in window.activity.log.toPlainText()
    page.fetch_button.click()
    assert not page.view.loader.isActive()
    assert request.call_count == 3


def test_fetch_images_resolves_missing_cover_urls(window, qtbot, monkeypatch):
    page = window.pages[0]
    page.listing = grid_listing(window, [18, 19])
    page.add_rows(page.listing.rows, index_missing=False)
    window.tabs.setCurrentWidget(page)

    client = Mock()

    def get(url, **kwargs):
        data = lt.bdecode(torrent_file())
        del data[b"metadata"][b"cover url"]
        if url.endswith("/19"):
            data[b"metadata"][b"cover url"] = b"https://test.invalid/cover"
        return Mock(
            headers={"content-disposition": "attachment"},
            status_code=200,
            content=lt.bencode(data),
        )

    client.get.side_effect = get
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    page.fetch_button.click()
    window.tabs.setCurrentWidget(window.status_page)
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    client.post.assert_not_called()
    assert sorted(call.args[0] for call in client.get.call_args_list) == [
        f"{window.site()}/get/{number}" for number in (18, 19)
    ]
    covers = {
        n: cover
        for n, _, cover, _ in window.cache.grid_details(window.site(), [18, 19])
    }
    assert not covers[18]
    assert covers[19] == SITE + "/cover"
    page.fetch_button.click()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert client.get.call_count == 2
    assert "No cover for torrent 18" in window.activity.log.toPlainText()
    assert page.view.numbers[19].cover_size is not None


@pytest.mark.parametrize("action", ["stop", "disable", "switch"])
def test_interrupt_background_images(window, qtbot, monkeypatch, action):
    from threading import Event

    from empremote import images

    rows = grid_listing(window, [40, 41, 42]).rows
    for row in rows:
        row.cover = SITE + f"/{row.number}"
    other = "https://other.invalid"
    window.cache.store_sources(window.site(), rows[:2])
    window.cache.store_sources(other, rows[2:])
    started = []
    release = Event()

    def open_image(url, timeout):
        started.append(url)
        release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    monkeypatch.setattr(images, "urlopen", open_image)
    monkeypatch.setattr(images, "sleep", Mock())
    prefs = window.preferences
    prefs.image_threads.setValue(1)
    prefs.background_images.click()
    prefs.save()
    qtbot.waitUntil(lambda: bool(started))
    if action == "stop":
        window.activity.controls[0].stop.click()
    elif action == "disable":
        prefs.background_images.click()
        prefs.save()
    else:
        window.host.setCurrentText(other)
    release.set()
    if action == "switch":
        qtbot.waitUntil(lambda: len(started) == 2)
        assert started[-1] == SITE + "/42"
    qtbot.waitUntil(lambda: not window.activity.active)
    assert SITE + "/41" not in started
    assert not window.background_images.timer.isActive()
    assert not window.background_images.queue


def test_background_skips_unreachable_covers(window, qtbot, monkeypatch):
    from http.client import RemoteDisconnected
    from urllib.error import URLError

    from empremote import images

    rows = grid_listing(window, range(40, 45)).rows
    for row in rows:
        row.cover = SITE + f"/{row.number}"
    window.cache.store_sources(window.site(), rows)
    window.preferences.image_threads.setValue(3)
    data = b"P6\n1 1\n255\nabc"

    def fetch(url, timeout):
        if url.endswith(("/40", "/41")):
            raise URLError("getaddrinfo failed")
        if url.endswith("/42"):
            raise RemoteDisconnected()
        return nullcontext(
            Mock(status=200, read=lambda: b"<html>" if url.endswith("/43") else data)
        )

    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(images, "urlopen", fetch)
    background = window.background_images
    window.preferences.background_images.click()
    window.preferences.save()
    qtbot.waitUntil(lambda: window.cache.thumbnail(rows[-1].cover) is not None)
    assert window.cache.thumbnail(rows[-1].cover)[8:12] == b"WEBP"
    qtbot.waitUntil(lambda: not window.activity.active)
    assert background.batch.done == 5
    assert "Failed" not in window.activity.log.toPlainText()
    assert "Skipped image" in window.activity.log.toPlainText()
    assert window.cache.missing_covers(window.site(), report=Mock()) == [
        (row.number, row.cover) for row in rows[:-1]
    ]
    request = Mock(return_value=nullcontext(Mock(status=200, read=lambda: data)))
    monkeypatch.setattr(images, "urlopen", request)
    background.refresh()
    qtbot.waitUntil(
        lambda: not background.timer.isActive() and not window.activity.active
    )
    assert request.call_count == 4
    assert not window.cache.missing_covers(window.site(), report=Mock())


def test_partial_scan_and_preview_continue(window, qtbot, monkeypatch):
    from empremote import gallery, images

    dock = window.details
    window.open_torrent(17)
    qtbot.waitUntil(lambda: dock.data is not None and not window.activity.active)
    links = [SITE + suffix for suffix in ("/broken", "/missing.jpg", "/image.jpg")]
    dock.data.links = links
    find = gallery.extractor.find

    def extract(link):
        if link == links[0]:
            raise TimeoutError()
        return find(link)

    monkeypatch.setattr(gallery.extractor, "find", extract)
    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(images, "urlopen", Mock(side_effect=TimeoutError()))
    dock.scan_links()
    qtbot.waitUntil(lambda: not window.activity.active)
    assert window.cache.previews(links) is None
    assert dock.properties.images.childCount() == 1
    assert not dock.properties.images.child(0).icon(1).isNull()
    assert "Failed" not in window.activity.log.toPlainText()


def test_skip_torrents_and_save_only_successes(window, tmp_path, monkeypatch):
    listing = grid_listing(window, range(40, 45))
    listing.rows[0].download = None
    client = Mock()
    headers = {"content-disposition": "attachment"}
    client.get.side_effect = [
        TimeoutError(),
        Mock(headers={}, status_code=302),
        Mock(headers=headers, content=b"invalid"),
        Mock(headers=headers, content=torrent_file(), status_code=200),
    ]
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    saved = tracker.download_torrents(
        listing, listing.rows, tmp_path, cache=window.cache, report=Mock()
    )
    assert saved == 1
    assert list(tmp_path.glob("*.torrent")) == [tmp_path / "44.torrent"]
    for row in listing.rows[1:-1]:
        assert window.cache.torrent_by_key(key(window.site() + row.download)) is None


def test_index_continues_and_revisits_missing_torrent(window, qtbot, monkeypatch):
    page = app.Collage(window)
    qtbot.addWidget(page)
    listing = grid_listing(window, [40, 41])
    for row in listing.rows:
        row.cover = SITE + "/cover"
    response = Mock(
        headers={"content-disposition": "attachment"},
        status_code=200,
        content=torrent_file(),
    )
    client = Mock()
    client.get.side_effect = [TimeoutError(), response, response]
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    page.render(listing)
    page.index_button.click()
    qtbot.waitUntil(
        lambda: client.get.call_count == 2 and not page.index_job.isActive()
    )
    assert page.tags.indexed == {41}
    assert page.index_button.isEnabled()
    page.index_button.click()
    qtbot.waitUntil(lambda: not page.index_job.isActive())
    assert page.tags.indexed == {40, 41}
    assert client.get.call_count == 3
    assert "Failed" not in window.activity.log.toPlainText()


def test_background_images_resolve_unknown_covers(window, qtbot, monkeypatch):
    from empremote import images

    store_fixture(window, 40, SITE + "/40")
    store_fixture(window, 41, None)
    rows = grid_listing(window, [40, 41]).rows
    # Older caches stored the tracker's no-artwork graphic as a download URL.
    rows[0].cover = "/static/common/noartwork/noimage.png"
    window.cache.store_sources(window.site(), rows)
    assert window.cache.torrent_source(window.site(), 40)[1].cover is None
    assert window.cache.missing_covers(window.site(), report=Mock()) == [
        (40, None),
        (41, None),
    ]
    window.cache.store_sources(SITE + "/other", grid_listing(window, [42]).rows)
    request = Mock(
        return_value=nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))
    )
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    window.preferences.background_images.click()
    window.preferences.save()
    qtbot.waitUntil(lambda: window.cache.thumbnail(SITE + "/40") is not None)
    qtbot.waitUntil(lambda: not window.activity.active)
    request.assert_called_once_with(SITE + "/40", timeout=20)
    assert window.cache.missing_covers(window.site(), report=Mock()) == []


def test_background_cover_fills_all_matching_rows(window, qtbot, monkeypatch):
    from empremote import images

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    rows = grid_listing(window, [50, 51]).rows
    for row in rows:
        row.cover = SITE + "/shared"
    page.add_rows(rows, index_missing=False)
    request = Mock(
        return_value=nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))
    )
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    window.preferences.background_images.click()
    window.preferences.save()
    qtbot.waitUntil(lambda: request.called)
    qtbot.waitUntil(lambda: not window.activity.active)
    request.assert_called_once()
    assert all(item.cover_size is not None for item in page.view.numbers.values())


def test_background_images_yield_to_grid(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    rows = grid_listing(window, range(20, 26)).rows
    for row in rows:
        row.cover = SITE + f"/{row.number}"
    rows[-1].cover = rows[3].cover
    window.cache.store_sources(window.site(), rows)
    prefs = window.preferences
    assert not prefs.background_images.isChecked()
    prefs.background_images.click()
    assert prefs.dirty()
    prefs.reset()
    assert not prefs.background_images.isChecked()
    started = []
    gates = {n: Event() for n in (20, 23)}
    data = b"P6\n1 1\n255\nabc"

    def open_image(url, timeout):
        number = int(url.rsplit("/", 1)[1])
        started.append(number)
        if number in gates:
            gates[number].wait(5)
        return nullcontext(Mock(status=200, read=lambda: data))

    monkeypatch.setattr(images, "urlopen", open_image)
    monkeypatch.setattr(images, "sleep", Mock())
    prefs.image_threads.setValue(1)
    prefs.background_images.click()
    prefs.save()
    assert window.settings.value("backgroundImages", type=bool)
    qtbot.waitUntil(lambda: started == [20])
    page.add_rows(rows[3:5], index_missing=False)
    qtbot.waitUntil(page.view.loader.isActive)
    gates[20].set()
    qtbot.waitUntil(lambda: started == [20, 23])
    gates[23].set()
    qtbot.waitUntil(lambda: window.cache.thumbnail(SITE + "/22") is not None)
    qtbot.waitUntil(lambda: not window.activity.active)
    assert started == [20, 23, 24, 21, 22]
    assert window.cache.missing_covers(window.site(), report=Mock()) == []

    new = grid_listing(window, [30, 31]).rows
    new[0].cover, new[1].cover = SITE + "/30", SITE + "/31"
    window.cache.store_sources(window.site(), new[:1])
    qtbot.waitUntil(lambda: started[-1] == 30)
    qtbot.waitUntil(lambda: not window.activity.active)
    prefs.background_images.click()
    prefs.save()
    window.cache.store_sources(window.site(), new[1:])
    assert not window.background_images.timer.isActive()


@pytest.mark.parametrize("automatic", [False, True])
def test_image_queue_follows_grid_sort(window, qtbot, monkeypatch, automatic):
    from threading import Event

    from empremote import images

    page = window.pages[2]
    window.preferences.image_threads.setValue(2)
    window.preferences.save()
    window.tabs.setCurrentWidget(page)
    rows = grid_listing(window, range(20, 26)).rows
    for row in rows:
        row.cover = SITE + f"/{row.number}"
        cache_tags(window, row.number, [])
    data = b"P6\n1 1\n255\nabc"
    window.cache.store_thumbnail(SITE + "/25", data)
    gates = {n: Event() for n in (20, 21, 24)}
    started = []

    def open_image(url, timeout):
        number = int(url.rsplit("/", 1)[1])
        started.append(number)
        if number in gates:
            gates[number].wait(5)
        return nullcontext(Mock(status=200, read=lambda: data))

    monkeypatch.setattr(images, "urlopen", open_image)
    monkeypatch.setattr(images, "sleep", Mock())
    page.add_rows(rows, index_missing=automatic)
    qtbot.waitUntil(lambda: not page.view.unchecked)
    if not automatic:
        page.fetch_button.click()
    qtbot.waitUntil(lambda: len(started) == 2)
    assert set(started) == {20, 21}
    page.sort_order.setCurrentText("Title Z–A")
    gates[21].set()
    qtbot.waitUntil(lambda: len(started) == 3)
    assert started[2] == 24
    page.title_filter.setText("22")
    gates[24].set()
    qtbot.waitUntil(lambda: len(started) == 5)
    assert started[3:] == [22, 23]
    gates[20].set()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert all(item.cover_size is not None for item in page.view.numbers.values())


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
    general_bar, overall = dock.bars
    assert "Busy" in general_bar.format()
    assert "Fetch Images" in overall.format()
    assert overall.maximum() == 4
    assert all("Worker" not in bar.format() for bar in dock.bars)
    window.preferences.image_threads.setValue(3)
    window.preferences.save()
    assert dock.image_pool_size == 2
    gates[0].set()
    qtbot.waitUntil(lambda: overall.value() == 2)
    assert page.view.numbers[22].cover_size is not None
    assert page.view.numbers[21].cover_size is None
    gates[1].set()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert all(item.cover_size is not None for item in page.view.numbers.values())
    assert dock.image_pool_size == 3 and dock.pool_size == 1
    assert general.future.running()
    release_general.set()
    qtbot.waitUntil(lambda: not dock.active)


def test_new_grid_loads_while_previous_fetch_cancels(window, qtbot, monkeypatch):
    from threading import Event

    from empremote import images

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    release = Event()

    def open_image(url, timeout):
        release.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nabc"))

    request = Mock(side_effect=open_image)
    monkeypatch.setattr(images, "urlopen", request)
    monkeypatch.setattr(images, "sleep", Mock())
    for number in (50, 51):
        cache_tags(window, number, [])
        listing = grid_listing(window, [number])
        listing.rows[0].cover = SITE + f"/{number}"
        page.render(listing)
        qtbot.waitUntil(lambda: request.called and not page.view.unchecked)
    release.set()
    qtbot.waitUntil(lambda: not page.view.loader.isActive())
    assert page.view.numbers[51].cover_size is not None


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
    assert page.view.item(0).cover_size is None
    assert "[Fetch Images] Cancelled" in window.activity.log.toPlainText()


def poster_bytes(width, quality, reverse=False):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage, QPainter

    image = QImage(width, width * 2, QImage.Format_RGB32)
    image.fill(QColor("#192742"))
    painter = QPainter(image)
    painter.scale(width / 200, width / 200)
    painter.setBrush(QColor("#e88328"))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(10 if reverse else 70, 35, 118, 150)
    painter.fillRect(14, 210, 120, 55, QColor("#eadfda"))
    painter.fillRect(20, 318, 160, 28, QColor("#26b69c"))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    assert image.save(buffer, "JPEG", quality)
    return bytes(buffer.data())


def test_poster_index_on_reopen(tmp_path, monkeypatch):
    from empremote import related
    from empremote.models import NO_ARTWORK

    path = tmp_path / "posters.duckdb"
    cache = app.Cache(path)
    rows = [
        tracker.Torrent(str(n), "1 GiB", "2", "0", f"/get/{n}", SITE + suffix, n)
        for n, suffix in enumerate(["/a", "/b", "/c", NO_ARTWORK, "/a"], 1)
    ]
    cache.store_sources(SITE, rows)
    for n in (1, 3):
        cache.store_details(SITE, n, {"links": [SITE + "/gallery"]})
    cache.store_thumbnail(SITE + "/a", poster_bytes(400, 95))
    cache.store_thumbnail(SITE + "/b", poster_bytes(137, 42))
    cache.store_thumbnail(SITE + "/c", poster_bytes(400, 90, True))
    cache.store_thumbnail(SITE + NO_ARTWORK, poster_bytes(400, 95))
    cache.store_thumbnail(SITE + "/gallery", poster_bytes(400, 95))
    cache.db.close()
    cache = app.Cache(path)
    records = related.read_posters(cache, SITE, list(related.poster_ids(cache, SITE)))
    assert set(records) == {1, 2, 3, 5}
    assert records[1][1] == records[5][1]
    assert related.similar(records[1][1], records[2][1])
    assert not related.similar(records[1][1], records[3][1])
    assert cache.db.execute("SELECT count(*) FROM poster_hashes").fetchone() == (3,)
    cache.db.close()
    monkeypatch.setattr(related, "fingerprint", Mock(side_effect=AssertionError))
    cache = app.Cache(path)
    assert (
        related.read_posters(cache, SITE, list(related.poster_ids(cache, SITE)))
        == records
    )
    cache.db.close()


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_related_navigation(window, qtbot, monkeypatch, mode):
    def lookup(cache, site, number, *, report, refresh=False):
        return details.Details(number, str(number), None, {"Tags": []}, [], "", [])

    monkeypatch.setattr("empremote.torrents.lookup", lookup)
    cache = window.cache
    site = window.site()
    page = app.Collage(window)
    window.add_closable(page, "Test")
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    listing = grid_listing(window, range(100, 201))
    for row in listing.rows:
        row.title = f"Middle {row.number}"
    first, last = listing.rows[0], listing.rows[-1]
    first.title = "A 720p"
    last.title = "Z 1080p"
    first.cover = SITE + "/a"
    last.cover = SITE + "/b"
    cache.store_thumbnail(first.cover, poster_bytes(400, 95))
    cache.store_thumbnail(last.cover, poster_bytes(512, 90))
    page.render(listing)
    page.sort_order.setCurrentText("Title A–Z")
    page.view.setCurrentItem(page.view.numbers[100])
    tree = window.details.properties

    def group():
        return tree.findItems("Related Torrents", Qt.MatchExactly)

    def badge():
        tile = page.view.visualItemRect(page.view.numbers[100])
        painted = page.view.viewport().grab(tile).toImage()
        return any(
            painted.pixelColor(x, y).name() == "#183956"
            for y in range(30)
            for x in range(painted.width())
        )

    qtbot.waitUntil(lambda: bool(group()))
    assert group()[0].text(1) == "1"
    assert "Z 1080p (1 GiB)" in group()[0].child(0).text(1)
    assert window.related.matches(200) == {100}
    assert badge()
    other = grid_listing(window, [201]).rows[0]
    other.cover = first.cover
    cache.store_sources("https://other.invalid", [other])
    cache.store_sources(site, [first, other])
    qtbot.waitUntil(lambda: group()[0].text(1) == "2")
    assert window.related.matches(201) == {100, 200}
    assert [window.related.count(n) for n in (100, 200, 201)] == [2, 2, 2]
    assert window.related.count(101) == 0
    assert page.view.covers.masonry == (mode == "Masonry")
    assert badge()
    assert 200 not in page.view.visible_numbers()
    other.cover = SITE + "/different"
    cache.store_thumbnail(other.cover, poster_bytes(400, 95, True))
    cache.store_sources(site, [other])
    qtbot.waitUntil(lambda: window.related.count(100) == 1)
    assert badge()
    assert window.related.matches(100) == {200}
    last.cover = other.cover
    cache.store_sources(site, [last])
    qtbot.waitUntil(lambda: window.related.count(100) == 0)
    assert not group() and not badge()
    last.cover = SITE + "/b"
    other.cover = first.cover
    cache.store_sources(site, [other, last])
    qtbot.waitUntil(lambda: window.related.count(100) == 2)

    def click(number):
        child = next(
            group()[0].child(i)
            for i in range(group()[0].childCount())
            if group()[0].child(i).data(1, Qt.UserRole) == number
        )
        tree.scrollToItem(child)
        qtbot.mouseClick(
            tree.viewport(), Qt.LeftButton, pos=tree.visualItemRect(child).center()
        )
        assert window.details.number == number
        assert not group()
        qtbot.waitUntil(lambda: bool(group()))

    click(200)
    assert 200 in page.view.visible_numbers()
    assert page.sort_order.currentText() == "Title A–Z"
    page.title_filter.setText("1080p")
    qtbot.waitUntil(lambda: page.view.numbers[100].isHidden())
    click(100)
    assert page.title_filter.text() == "1080p"
    assert window.tabs.currentWidget() is not page
    click(201)
    assert 201 in window.tabs.currentWidget().view.visible_numbers()
    cache.store_thumbnail(last.cover, poster_bytes(400, 90, True))
    qtbot.waitUntil(lambda: window.related.matches(201) == {100})
    assert group()[0].text(1) == "1"
    first.cover = last.cover
    cache.store_sources(site, [first])
    qtbot.waitUntil(lambda: not group())
    assert window.related.count(201) == 0
    assert window.related.matches(200) == {100}
    cache.clear("thumbnails", report=Mock())
    assert window.related.count(200) == 0
    assert not group()


def test_typed_details_reopen(tmp_path):
    from empremote.models import NO_ARTWORK

    path = tmp_path / "details.duckdb"
    cache = app.Cache(path)
    cache.store_torrent_by_key(key(SITE + "/a"), torrent_file())
    cache.store_details(
        SITE,
        1,
        {
            "properties": {"Tags": ["z", "a", "z", ""], "Uploaded": "Yesterday"},
            "cover": NO_ARTWORK,
        },
    )
    cache.store_details(SITE, 2, {"properties": {"Tags": []}, "cover": ""})
    cache.store_details(SITE, 3, {})
    cache.store_details("https://other.invalid", 1, {"properties": {"Tags": ["other"]}})
    cache.db.close()

    def compare(cache):
        expected = cache.db.execute(
            """
            SELECT id,json_extract(payload,'$.properties.Tags')::VARCHAR[],
                   nullif(json_extract_string(payload,'$.cover'),?),
                   json_extract_string(payload,'$.properties.Uploaded')
            FROM details WHERE site=? ORDER BY id""",
            [NO_ARTWORK, SITE],
        ).fetchall()
        assert sorted(cache.grid_details(SITE, [1, 2, 3])) == expected
        counts = cache.db.execute(
            """
            SELECT tag,count(*) FROM (
                SELECT unnest(list_distinct(json_extract(payload,'$.properties.Tags')::VARCHAR[])) tag
                FROM details WHERE site=?
            ) WHERE tag <> '' GROUP BY tag""",
            [SITE],
        ).fetchall()
        assert cache.tag_counts(SITE) == dict(counts)

    for _ in range(2):
        cache = app.Cache(path)
        compare(cache)
        assert cache.tag_counts(SITE) == {"z": 1, "a": 1}
        cache.db.close()
    cache = app.Cache(path)
    cache.store_details(SITE, 1, {"properties": {"Tags": ["x", "x"]}, "cover": "img"})
    compare(cache)
    assert cache.tag_counts(SITE) == {"x": 1}
    cache.store_sources(SITE, [tracker.Torrent("Demo", "1 KiB", "5", "2", "/a", "", 1)])
    data = details.lookup(cache, SITE, 1, report=Mock())
    assert data.title == "Demo Unicode ✓"
    assert cache.detail_source(SITE, 1)[3] is not None
    compare(cache)
    cache.clear("details", report=Mock())
    compare(cache)
    assert cache.grid_details(SITE, [1]) == []
    cache.db.close()


def test_cached_details_concurrent_restart_and_refresh(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "cached.duckdb"
    cache = app.Cache(path)
    row = tracker.Torrent("Demo", "1 KiB", "5", "2", "/file", "", 17)
    cache.store_sources(SITE, [row])
    source = key(SITE + row.download)
    cache.store_torrent_by_key(source, torrent_file())
    parse = Mock(wraps=details.torrent_details)
    monkeypatch.setattr(details, "torrent_details", parse)

    def read(_):
        return details.lookup(cache, SITE, 17, report=Mock())

    with ThreadPoolExecutor(4) as pool:
        result = list(pool.map(read, range(8)))
    assert all(r == result[0] for r in result)
    parse.assert_called_once()
    cache.db.close()
    cache = app.Cache(path)
    row.snatched = True
    row.grabbed = False
    row.seeds = "19"
    row.peers = "7"
    cache.store_sources(SITE, [row])
    with monkeypatch.context() as m:
        blocked = Mock(side_effect=AssertionError)
        m.setattr(details, "torrent_bytes", blocked)
        m.setattr(cache, "store_details", blocked)
        m.setattr(details.lt, "load_torrent_buffer", blocked)
        hit = read(0)
        assert hit.properties == result[0].properties | {
            "Grabbed": "No",
            "Snatched": "Yes",
            "Seeders": "19",
            "Leechers": "7",
        }
        hit.properties["Bookmarked"] = "Yes"
        assert "Bookmarked" not in read(0).properties
        blocked.assert_not_called()
        parse.assert_called_once()
    details.lookup(cache, SITE, 17, report=Mock(), refresh=True)
    assert parse.call_count == 2
    row.download = "/new"
    cache.store_sources(SITE, [row])
    read(0)
    assert parse.call_count == 3
    changed = lt.bdecode(torrent_file())
    changed[b"metadata"][b"title"] = b"New title"
    cache.store_torrent_by_key(source, lt.bencode(changed))
    assert read(0).title == "New title"
    assert parse.call_count == 4
    cache.clear("torrent_files", report=Mock())
    assert cache.detail_source(SITE, 17)[3] is None
    cache.db.close()


def test_torrent_storage_and_offline_migration(tmp_path, monkeypatch):
    import duckdb

    from empremote.storage import STORAGE

    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))
    path = tmp_path / "mixed.duckdb"
    blob = torrent_file()
    automatic = key(SITE + "/get/0")
    cache = app.Cache(path, torrent_storage="auto")
    cache.store_torrent_by_key(automatic, blob)
    cache.db.close()
    cache = app.Cache(path)
    assert cache.torrent_storage == "zstd-1"
    assert cache.migration_needed()
    assert cache.torrent_by_key(automatic) == blob
    rows = []
    contents = {automatic: blob}
    for n, mode in enumerate(STORAGE, 1):
        entry = lt.bdecode(blob)
        entry[b"metadata"][b"title"] = f"Demo {n}".encode()
        data = lt.bencode(entry)
        source = key(SITE + f"/get/{n}")
        contents[source] = data
        cache.torrent_storage = mode
        cache.store_torrent_by_key(source, data)
    for n in range(len(contents)):
        rows.append(tracker.Torrent(str(n), "1 KiB", "1", "0", f"/get/{n}", "", n))
    cache.store_sources(SITE, rows)
    cache.store_thumbnail("unchanged", b"image")
    cache.db.execute("CHECKPOINT")
    assert cache.db.execute(
        "SELECT DISTINCT compression FROM pragma_storage_info('torrent_files') WHERE column_name='encoded' AND segment_type='BLOB'"
    ).fetchall() == [("Uncompressed",)]
    assert dict(
        cache.db.execute("SELECT source,storage FROM torrent_files").fetchall()
    ) == dict(zip(contents, ["auto", *STORAGE]))
    cache.db.close()

    def verify(folder):
        folder.mkdir()
        for n, (source, expected) in enumerate(contents.items()):
            assert cache.torrent_by_key(source) == expected
            assert details.lookup(cache, SITE, n, report=Mock()).title == (
                "Demo Unicode ✓" if n == 0 else f"Demo {n}"
            )
        tracker.download_torrents(
            tracker.Listing(SITE, rows, {}), rows, folder, report=Mock(), cache=cache
        )
        assert [
            (folder / f"{n}.torrent").read_bytes() for n in range(len(rows))
        ] == list(contents.values())
        assert cache.thumbnail("unchanged") == b"image"

    cache = app.Cache(path)
    verify(tmp_path / "mixed")
    writes = Mock(wraps=cache.write_torrent)
    monkeypatch.setattr(cache, "write_torrent", writes)
    cache.migrate_torrents(report=Mock())
    assert writes.call_count == len(contents) - 1
    assert all(call.args[1] != key(SITE + "/get/1") for call in writes.call_args_list)
    assert not cache.migration_needed()
    cache.migrate_torrents(report=Mock())
    assert writes.call_count == len(contents) - 1
    cache.db.close()
    compact = tmp_path / "compact.duckdb"
    with duckdb.connect() as db:
        db.execute(
            f"ATTACH '{path.as_posix()}' AS original; ATTACH '{compact.as_posix()}' AS compacted; COPY FROM DATABASE original TO compacted; CHECKPOINT compacted"
        )
    compact.replace(path)
    cache = app.Cache(path)
    verify(tmp_path / "compacted")
    for mode in [
        "files",
        "gzip-1",
        "gzip-6",
        "auto",
        "raw",
        "zip-6",
        "lz4",
        "zstd-3",
        "zstd-1",
    ]:
        cache.torrent_storage = mode
        assert cache.migration_needed()
        cache.migrate_torrents(report=Mock())
        assert not cache.migration_needed()
        cache.db.close()
        cache = app.Cache(path, torrent_storage=mode)
        verify(tmp_path / mode)
    cache.torrent_storage = "files"
    cache.migrate_torrents(report=Mock())
    cache.discard_torrent(automatic)
    assert not cache.torrent_path(automatic).exists()
    cache.clear("torrent_files", report=Mock())
    assert not list(cache.torrent_folder.iterdir())
    assert not cache.migration_needed()
    cache.db.close()


@pytest.mark.parametrize("cross_tab", [False, True])
def test_linked_selection_snapshot(window, qtbot, monkeypatch, cross_tab):
    from threading import Event

    from empremote import grid

    page = window.by_kind("Search")
    page.add_rows(grid_listing(window, [31, 32, 33, 40]).rows, index_missing=False)
    page.title_filter.setText("3")
    assert page.view.numbers[40].isHidden()
    assert not page.linked_button.isEnabled() and page.all_linked_button.isEnabled()
    assert (
        page.footer.indexOf(page.all_linked_button)
        == page.footer.indexOf(page.linked_button) + 1
    )
    started, release = Event(), Event()
    seen = []

    def batch(cache, site, rows, *, report):
        started.set()
        release.wait(5)
        seen.append({r.number for r in rows})

    monkeypatch.setattr(grid, "fetch_linked_images", batch)
    for n in (31, 32):
        page.view.numbers[n].setSelected(True)
    page.linked_button.click()
    qtbot.waitUntil(started.is_set)
    page.view.clearSelection()
    other = window.pages[1] if cross_tab else page
    if cross_tab:
        other.add_rows(grid_listing(window, [32, 33]).rows, index_missing=False)
    window.tabs.setCurrentWidget(other)
    other.view.numbers[32].setSelected(True)
    assert not other.linked_button.isEnabled()
    job = page.linked_job
    assert other.linked_job is job
    job.set_paused(True)
    other.view.numbers[33].setSelected(True)
    assert other.linked_button.isEnabled()
    other.linked_button.click()
    assert not other.linked_button.isEnabled()
    assert window.activity.active[job].total == 3
    assert not job.ready.is_set()
    release.set()
    qtbot.waitUntil(lambda: job.future is None)
    assert seen == [{31, 32}]
    job.set_paused(False)
    qtbot.waitUntil(lambda: not job.isActive())
    assert seen == [{31, 32}, {33}]
    page.view.clearSelection()
    assert not page.linked_button.isEnabled()
    page.all_linked_button.click()
    qtbot.waitUntil(lambda: not page.linked_job.isActive())
    assert seen == [{31, 32}, {33}, {31, 32, 33, 40}]


def test_linked_cutoff_and_gallery(window, qtbot, monkeypatch):
    from empremote import gallery, images

    prefs = window.preferences
    prefs.linked_size.setValue(10)
    prefs.save()
    cache = window.cache
    cache.clear("thumbnails", report=Mock())
    cover = SITE + "/cover"
    links = [SITE + "/image.jpg"]
    urls = [SITE + f"/{n}.jpg" for n in (10239, 10240, 10241)]
    cache.store_previews(links, urls)
    sizes = dict(zip(urls, [10239, 10240, 10241]))
    sizes[cover] = 25

    def download(url, timeout):
        data = b"P6\n1 1\n255\nabc".ljust(sizes[url], b" ")
        return nullcontext(Mock(status=200, read=lambda: data))

    monkeypatch.setattr(images, "sleep", Mock())
    monkeypatch.setattr(images, "urlopen", download)
    monkeypatch.setattr(gallery, "scan_links", lambda links, *, report: (urls, 0))
    window.open_torrent(17)
    dock = window.details
    tab = window.tabs.currentWidget()

    def complete():
        return (
            dock.data is not None
            and dock.preview_job is None
            and not dock.loader.isActive()
        )

    qtbot.waitUntil(complete)
    assert cache.thumbnail(urls[0]) is None
    assert [cache.image_entry(url)[1] for url in urls[1:]] == [10240, 10241]
    assert len(cache.thumbnail(urls[1])) < 10240
    assert tab.gallery.count() == dock.properties.images.childCount() == 2
    assert dock.cover.urls == set(urls[1:])
    assert len(dock.cover.frames) == 3
    prefs.linked_size.setValue(11)
    prefs.save()
    tab.scan.click()
    qtbot.waitUntil(complete)
    assert dock.properties.images is None and tab.gallery.count() == 0
    assert dock.cover.navigation.isHidden() and len(dock.cover.frames) == 1
    assert cache.image_entry(cover)[1] == 25
    prefs.linked_size.setValue(0)
    prefs.save()
    tab.scan.click()
    qtbot.waitUntil(complete)
    assert tab.gallery.count() == 3 and len(dock.cover.frames) == 4


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_painted_poster_totals(window, qtbot, mode):
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import QStyleOptionViewItem

    class BadgePainter(QPainter):
        def drawText(self, rect, flags, text):
            labels.append(text)
            super().drawText(rect, flags, text)

    page = window.by_kind("Search")
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    rows = grid_listing(window, [101, 102, 103]).rows
    shared = SITE + "/shared"
    unique = SITE + "/different"
    window.cache.store_thumbnail(shared, poster_bytes(400, 90))
    window.cache.store_thumbnail(unique, poster_bytes(400, 90, True))
    for row in rows:
        row.cover = shared
    page.add_rows(rows, index_missing=False)
    qtbot.waitUntil(lambda: shared in window.cover_cache.images)

    def check(expected):
        qtbot.waitUntil(
            lambda: (
                [window.related.count(row.number) for row in rows]
                == [len(ids) for ids in expected]
            )
        )
        for row, ids in zip(rows, expected, strict=True):
            assert window.related.matches(row.number) == ids
            labels.clear()
            tile = QPixmap(208, 312)
            option = QStyleOptionViewItem()
            option.rect = tile.rect()
            index = page.view.indexFromItem(page.view.numbers[row.number])
            painter = BadgePainter(tile)
            page.view.covers.paint(painter, option, index)
            painter.end()
            assert labels == ([str(len(ids) + 1)] if ids else []) + [row.size]

    labels = []
    check([{102, 103}, {101, 103}, {101, 102}])
    rows[-1].cover = unique
    window.cache.store_sources(window.site(), [rows[0], rows[0], rows[-1]])
    check([{102}, {101}, set()])
    window.cache.clear("thumbnails", report=Mock())
    check([set(), set(), set()])


def test_shared_decoded_cache(window, qtbot, monkeypatch):
    from PySide6.QtGui import QImage

    from empremote import images
    from empremote.covers import MIB

    monkeypatch.setattr(images, "urlopen", Mock(side_effect=AssertionError))
    memory = window.cover_cache
    monkeypatch.setattr(app.CachedGrid, "restore", Mock())
    pages = [window.pages[0], window.pages[2]]
    data = QImage(400, 600, QImage.Format_RGB32)
    data.fill(Qt.red)
    blob = images.encode_image(data, "Medium")
    urls = [SITE + f"/art/{i}" for i in range(7)]
    for url in urls:
        window.cache.store_thumbnail(url, blob)
    for i, page in enumerate(pages):
        window.tabs.setCurrentWidget(page)
        page.layout_mode.setCurrentIndex(i)
        rows = grid_listing(window, range(101 + i * 3, 105 + i * 3)).rows
        for row in rows:
            row.cover = urls[row.number - 101]
        page.add_rows(rows, index_missing=False)
        qtbot.waitUntil(lambda i=i: len(memory.images) == 4 + 3 * i)
    assert (
        memory.used
        == sum(image.sizeInBytes() for image in memory.images.values())
        > 4 * MIB
    )
    window.open_settings()
    tab = window.preferences
    qtbot.waitUntil(lambda: not tab.job.isActive())
    assert tab.image_usage.text() == f"{memory.used / MIB:.2f} MiB used"
    tab.image_memory.setValue(4)
    tab.save_button.click()
    assert 0 < memory.used <= 4 * MIB
    assert window.settings.value("imageMemoryMiB", type=int) == 4
    tab.clear_images.click()
    assert not memory.images and memory.used == 0
    assert tab.image_usage.text() == "0.00 MiB used"
    assert window.cache.thumbnails(urls) == dict.fromkeys(urls, blob)
    for page in pages:
        window.tabs.setCurrentWidget(page)
        qtbot.waitUntil(
            lambda page=page: all(
                item.cover_url in memory.images for item in page.view.numbers.values()
            )
        )
        assert all(i.orientation == "Portrait" for i in page.view.numbers.values())
        page.fetch_images()
        assert not page.view.loader.isActive()
        assert memory.used <= 4 * MIB


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_paged_grid_large_snapshot(window, qtbot, monkeypatch, mode):
    from threading import Event

    from empremote import grid, grid_model
    from empremote.grid_model import RESIDENT

    monkeypatch.setattr(app.CachedGrid, "restore", Mock())
    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))
    window.details.delay.setInterval(60000)
    page = window.pages[0]
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    view = page.view
    model = view.model()
    listing = grid_listing(window, range(10000, 20000))
    page.render(listing, cached_details={})
    assert model.rowCount() == 10000
    qtbot.waitUntil(lambda: 0 in model.pages)
    first = view.numbers[10000]
    view.setCurrentItem(first)
    page.select_mode.click()
    bar = view.verticalScrollBar()
    for fraction in [1, 0.5, 0.75, 0.25, 0.1, 0.9, 0.4, 0.2, 1]:
        bar.setValue(int(bar.maximum() * fraction))
        qtbot.waitUntil(
            lambda: all(
                view.indexFromItem(view.numbers[n]).data(Qt.UserRole) is not None
                for n in view.visible_numbers()
            )
        )
        assert len(model.pages) <= RESIDENT and len(model.wanted) <= RESIDENT
    assert 0 not in model.pages and first.isSelected()
    assert 19999 in view.visible_numbers()
    last = view.numbers[19999]
    qtbot.mouseClick(
        view.viewport(), Qt.LeftButton, pos=view.visualItemRect(last).center()
    )
    assert {r.number for r in page.selected()} == {10000, 19999}
    page.sort_order.setCurrentText("Title Z–A")
    assert model.tiles[0] is last and first.isSelected() and last.isSelected()
    page.title_filter.setText("1999")
    assert [tile.info.number for tile in model.tiles] == list(
        range(19999, 19989, -1)
    ) + [11999]
    assert [r.number for r in page.selected()] == [19999]
    view.invert_selection()
    assert {r.number for r in page.selected()} == set(range(19990, 19999)) | {11999}
    targets = []
    monkeypatch.setattr(
        grid,
        "fetch_linked_images",
        lambda cache, site, rows, report: targets.extend(r.number for r in rows),
    )
    page.fetch_linked(True)
    qtbot.waitUntil(lambda: not page.linked_job.isActive())
    assert targets == list(range(10000, 20000))
    page.clear_filters_button.click()
    view.selectAll()
    assert len(view.selectedItems()) == 10000
    view.clearSelection()
    qtbot.keyClick(view, Qt.Key_End)
    assert view.currentItem() is first
    qtbot.keyClick(view, Qt.Key_Home)
    assert view.currentItem() is last
    qtbot.waitUntil(lambda: model.future is None)
    original = grid_model.read_page
    started = Event()
    resume = Event()

    def pause(entries):
        started.set()
        assert resume.wait(5)
        return original(entries)

    monkeypatch.setattr(grid_model, "read_page", pause)
    bar.setValue(bar.maximum() // 2)
    qtbot.waitUntil(started.is_set)
    page.render(grid_listing(window, [30000, 30001]), cached_details={})
    resume.set()
    qtbot.waitUntil(lambda: 0 in model.pages)
    assert model.rowCount() == 2 and model.index(0).data(Qt.UserRole).number == 30001
    assert not view.selectedItems() and set(model.pages) == {0}


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
@pytest.mark.parametrize("dimensions", [(100, 180), (200, 100)])
def test_cover_badge_status(window, qtbot, mode, dimensions, monkeypatch):
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

    view = window.pages[2].view
    window.tabs.setCurrentWidget(window.pages[2])
    view.set_layout(mode)
    rows = grid_listing(window, [901, 902]).rows
    rows[0].size = "4.2 GB"
    rows[0].grabbed = True
    rows[1].size = ""
    view.populate(rows)
    window.bookmark_ids.add(901)
    monkeypatch.setattr(view.covers.related, "count", lambda n: 2)
    cover = QImage(*dimensions, QImage.Format_RGB32)
    cover.fill(Qt.red)
    for row in rows:
        view.set_cover(row.number, str(row.number), cover.size(), cover)
    view.doItemsLayout()

    class Painter(QPainter):
        def drawText(self, rect, flags, text):
            labels[text] = rect
            super().drawText(rect, flags, text)

        def drawEllipse(self, center, x, y):
            checks.append(center)
            super().drawEllipse(center, x, y)

    labels = {}
    checks = []

    def render(n):
        labels.clear()
        checks.clear()
        item = view.numbers[n]
        option = QStyleOptionViewItem()
        option.state = QStyle.State_Selected
        surface = QImage(view.visualItemRect(item).size(), QImage.Format_RGB32)
        option.rect = surface.rect()
        painter = Painter(surface)
        view.covers.paint(painter, option, view.indexFromItem(item))
        painter.end()
        return surface

    render(901)
    assert not checks
    window.cache.statuses_changed.emit(window.site(), {901: (True, True)})
    window.pages[2].sort_order.setCurrentText("Title Z–A")
    render(902)
    assert list(labels) == ["3"] and not checks
    window.pages[2].title_filter.setText("901")
    surface = render(901)
    assert labels["3"].bottom() < labels["4.2 GB"].top()
    assert checks[0].x() - 10 > labels["3"].right()
    assert surface.pixelColor(checks[0].x() + 25, checks[0].y()).name() == "#ffcf40"
    assert surface.rect().adjusted(3, 3, -3, -3).contains(labels["4.2 GB"])
    window.cache.statuses_changed.emit(window.site(), {901: (False, True)})
    render(901)
    assert not checks


@pytest.mark.parametrize("mode", ["Grid", "Masonry"])
def test_visible_cover_downloads(window, qtbot, monkeypatch, mode):
    from threading import Event

    from empremote import grid, images

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    page.layout_mode.setCurrentText(mode)
    view = page.view
    view.setFixedSize(210, 120)
    rows = grid_listing(window, range(400, 800)).rows
    for row in rows:
        row.cover = SITE + f"/art/{row.number}"
    rows[2].cover = ""
    store_fixture(window, 402, SITE + "/art/402")
    window.cache.store_thumbnail(rows[0].cover, b"P6\n1 1\n255\nabc")
    monkeypatch.setattr(grid, "fetch_linked_images", Mock(side_effect=AssertionError))
    monkeypatch.setattr(tracker, "session", Mock(side_effect=AssertionError))
    monkeypatch.setattr(images, "sleep", Mock())
    gate = Event()
    calls = []

    def download(url, timeout):
        calls.append(url)
        if url == rows[-1].cover:
            assert gate.wait(5)
        return nullcontext(Mock(status=200, read=lambda: b"P6\n1 1\n255\nxyz"))

    monkeypatch.setattr(images, "urlopen", download)
    page.add_rows(rows, index_missing=False)
    qtbot.waitUntil(lambda: rows[0].cover in window.cover_cache.images)
    qtbot.waitUntil(lambda: not view.unchecked)
    assert not calls
    bar = view.verticalScrollBar()
    for fraction in (0.2, 0.5, 0.9, 1):
        bar.setValue(int(bar.maximum() * fraction))
    qtbot.waitUntil(lambda: calls == [rows[-1].cover])
    page.title_filter.setText("402")
    qtbot.waitUntil(lambda: 402 in page.requested_covers)
    gate.set()
    qtbot.waitUntil(lambda: SITE + "/art/402" in window.cover_cache.images)
    qtbot.waitUntil(lambda: not view.loader.isActive())
    assert view.numbers[402].cover_url == SITE + "/art/402"
    assert view.numbers[799].cover_url == rows[-1].cover
    page.title_filter.clear()
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: rows[-1].cover in window.cover_cache.images)
    bar.setValue(0)
    qtbot.wait(180)
    assert calls == [rows[-1].cover, SITE + "/art/402"]
    assert not view.loader.isActive()
    assert window.cover_cache.used <= window.cover_cache.limit * 1024**2


def test_linked_append_at_completion(window, qtbot, monkeypatch):
    from empremote import grid

    page = window.pages[2]
    page.add_rows(grid_listing(window, [51, 52, 53]).rows, index_missing=False)
    seen = []

    def download(cache, site, rows, *, report):
        seen.extend(row.number for row in rows)
        report("Downloaded", len(rows), len(rows))

    monkeypatch.setattr(grid, "fetch_linked_images", download)
    job = window.linked_job
    page.view.numbers[51].setSelected(True)
    page.linked_button.click()
    job.future.result(timeout=3)
    page.all_linked_button.click()
    assert job.total == 3 and len(job.waiting) == 1
    qtbot.waitUntil(lambda: not job.isActive())
    assert seen == [51, 52, 53]
    page.linked_button.click()
    job.future.result(timeout=3)
    page.all_linked_button.click()
    job.clear_sequence()
    qtbot.waitUntil(lambda: not job.isActive())
    assert seen == [51, 52, 53, 51] and not job.targets


def test_queue_bookmark_edits(window, qtbot, monkeypatch):
    from threading import Event

    page, other, bookmarks = window.pages[2], window.pages[1], window.pages[0]
    rows = grid_listing(window, [61, 62, 63]).rows
    for grid in (page, other):
        grid.add_rows(rows, index_missing=False)
    started, release = Event(), Event()
    calls = []
    account = tracker.urlsplit(window.site()).hostname + "/1"

    def change(site, items, action, cache, *, report):
        calls.append((action, [r.number for r in items]))
        started.set()
        assert release.wait(5)
        if action == "add":
            cache.store_bookmarks(account, items)
        else:
            cache.remove_bookmarks(account, items)
        report("changed", len(items), len(items))
        return tracker.cached_bookmarks(site, cache)

    monkeypatch.setattr(tracker, "change_bookmarks", change)

    def submit(grid, n, action):
        window.tabs.setCurrentWidget(grid)
        grid.view.numbers[n].setSelected(True)
        grid.change_bookmarks(action)
        grid.view.clearSelection()

    submit(page, 61, "add")
    qtbot.waitUntil(started.is_set)
    submit(other, 62, "add")
    submit(other, 61, "remove")
    job = bookmarks.pages_job
    assert job.accepting and window.activity.active[job].total == 3
    assert calls == [("add", [61])]
    release.set()
    qtbot.waitUntil(lambda: not job.isActive())
    assert calls == [("add", [61]), ("add", [62]), ("remove", [61])]
    assert window.bookmark_ids == window.cache.bookmark_ids(account) == {62}
    submit(page, 63, "add")
    assert job.total == 1
    qtbot.waitUntil(lambda: not job.isActive())
    assert window.bookmark_ids == {62, 63}


def test_queue_notification_overlap(window, qtbot, monkeypatch):
    from threading import Event

    page = window.notifications
    rows = grid_listing(window, [71, 72, 73, 74]).rows
    listing = tracker.Listing(
        window.site() + tracker.NOTIFICATIONS,
        [("Group", rows)],
        {},
        tracker.urlsplit(window.site()).hostname + "/1",
        {r.download: f"/clear/{r.number}" for r in rows},
    )
    window.cache.store_notifications(listing)
    page.render(listing)
    window.tabs.setCurrentWidget(page)
    page.collection.setCurrentIndex(1)
    page.open_collection()
    group = window.tabs.currentWidget()
    started, release = Event(), Event()
    calls = []

    def get(url, **kwargs):
        calls.append(url)
        started.set()
        assert release.wait(5)
        return Mock()

    client = Mock()
    client.get.side_effect = get
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    for n in (71, 72):
        group.view.numbers[n].setSelected(True)
    group.clear_button.click()
    qtbot.waitUntil(started.is_set)
    page.view.numbers[72].setSelected(True)
    assert not page.clear_action.isEnabled()
    page.view.numbers[73].setSelected(True)
    assert page.clear_action.isEnabled()
    page.clear_action.trigger()
    assert not page.clear_button.isEnabled()
    assert window.batches == {page.clear_job}
    assert window.activity.active[page.clear_job].total == 3
    group.view.clearSelection()
    release.set()
    qtbot.waitUntil(lambda: not window.batches)
    assert calls == [window.site() + f"/clear/{n}" for n in (71, 72, 73)]
    assert set(page.view.numbers) == set(group.view.numbers) == {74}
    assert tracker.cached_notifications(window.site(), window.cache) == page.listing
    page.view.numbers[74].setSelected(True)
    page.clear_button.click()
    qtbot.waitUntil(lambda: not window.batches)
    assert len(calls) == 4 and not group.view.numbers and not page.view.numbers


@pytest.mark.parametrize("stop", [True, False])
def test_interrupt_bookmark_queue(window, qtbot, monkeypatch, stop):
    from threading import Event

    page = window.pages[2]
    window.tabs.setCurrentWidget(page)
    rows = grid_listing(window, [81, 82, 83]).rows
    for row in rows:
        row.cover = SITE + "/cover"
    page.add_rows(rows, index_missing=False)
    started, release = Event(), Event()
    calls = []

    def get(url, **kwargs):
        if url == window_site + tracker.BOOKMARKS:
            return Mock(
                content=b'<div id="userinfo_username"><a href="/user.php?id=1">Test</a></div><div id="content"><input name="auth" value="fixture"></div>'
            )
        calls.append(kwargs["params"]["id"])
        started.set()
        assert release.wait(5)
        return Mock()

    window_site = window.site()
    client = Mock()
    client.get.side_effect = get
    monkeypatch.setattr(tracker, "session", lambda: nullcontext(client))
    monkeypatch.setattr(tracker, "sleep", Mock())
    for n in (81, 82):
        page.view.numbers[n].setSelected(True)
    page.change_bookmarks("add")
    qtbot.waitUntil(started.is_set)
    page.view.clearSelection()
    page.view.numbers[83].setSelected(True)
    page.change_bookmarks("add")
    job = window.pages[0].pages_job
    if stop:
        job.cancel_sequence()
    else:
        job.clear_sequence()
    release.set()
    qtbot.waitUntil(lambda: not job.isActive())
    assert calls == [81]
    assert window.bookmark_ids == {81}
    assert [
        r.number for r in tracker.cached_bookmarks(window_site, window.cache).rows
    ] == [81]
