import sys
from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from hashlib import sha256
from importlib.metadata import distribution, version
from itertools import batched
from urllib.parse import urljoin, urlsplit

import qt_themes
from PySide6.QtCore import (
    QEvent,
    QEventLoop,
    QItemSelectionModel,
    QLockFile,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QActionGroup, QDesktopServices, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSpinBox,
    QStyle,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import APP, NO_PROFILE, tracker
from .activity import Activity
from .background import BackgroundImages
from .browser import SITE, login
from .cache import DEFAULT_LINKED_KB, DEFAULT_MEMORY_GIB, Cache, cache_path
from .covers import CoverCache
from .grid import Browser, TorrentGrid, button
from .grid_records import PackedRows
from .jobs import Job, QueueJob
from .related import Related
from .settings import SessionSettings, Settings
from .shutdown import CachePool, Shutdown, start_monitor
from .status import Status
from .storage import DEFAULT_STORAGE
from .tags import TagsDock
from .torrents import DetailDock, Torrents, TorrentTab
from .updates import UpdateDialog


class Collage(TorrentGrid):
    kind = "Collage"
    parent_kind = "Collages"
    index_title = "Index collage details"

    def __init__(self, window):
        super().__init__(window)
        self.row.addStretch()
        self.count_label = QLabel()
        self.row.addWidget(self.count_label)
        self.index_button = QPushButton("Fetch Details")
        self.footer.insertWidget(
            self.footer.indexOf(self.all_linked_button) + 1, self.index_button
        )
        self.index_button.clicked.connect(self.index_missing)
        self.index_job.finished.connect(self.update_index_button)
        self.tags.indexed_changed.connect(self.update_index_button)
        self.update_count()

    def restore_view(self, category, name):
        identity = f"{self.window.site()}\0{category}\0{name}"
        self.settings_key = "views/" + sha256(identity.encode()).hexdigest()
        self.restore_settings(self.window.settings)

    def reset(self):
        super().reset()
        self.update_count()

    def show_rows(self, listing):
        self.listing = replace(listing, rows=PackedRows.pack(listing.rows))
        listing = self.listing
        if self.cached_details is not None:
            self.cached_rows(listing.rows)
        else:
            self.add_rows(listing.rows, index_missing=False)
        self.update_count()

    def update_count(self):
        count = self.total_rows()
        self.count_label.setText("1 torrent" if count == 1 else f"{count:,} torrents")
        self.update_index_button()

    def update_index_button(self):
        self.index_button.setEnabled(
            not self.index_job.isActive() and len(self.tags.indexed) < self.total_rows()
        )

    def index_missing(self):
        self.index_numbers = [
            n for n in self.view.numbers if n not in self.tags.indexed
        ]
        self.start_index()
        self.update_index_button()


class Collages(Collage):
    kind = "Collages"
    paginated = True
    all_groups = "All subscribed collages"
    group_tab = Collage

    def __init__(self, window):
        super().__init__(window)
        self.selected_group = self.all_groups
        self.collection = QComboBox()
        self.collection.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.collection.currentIndexChanged.connect(self.choose_group)
        self.collection.textActivated.connect(self.remember_group)
        self.open_button = QPushButton("Open in New Tab")
        self.open_button.clicked.connect(self.open_collection)
        selector = QHBoxLayout()
        selector.addWidget(self.collection, 1)
        self.selector = selector
        selector.addWidget(self.open_button)
        self.body.insertLayout(1, selector)
        self.refresh_button = QPushButton(f"Fetch {self.kind}")
        self.refresh_button.clicked.connect(self.refresh)
        self.footer.insertWidget(3, self.refresh_button)
        if self.paginated:
            self.add_navigation(selector)
        self.reset()

    def refresh(self):
        self.request(
            self.listing.url if self.listing else self.window.site() + tracker.COLLAGES
        )

    def reset(self):
        super().reset()
        if self.paginated:
            self.reset_navigation()
        self.collection.clear()
        self.collection.addItem(self.all_groups)
        self.collection.setEnabled(False)
        self.open_button.setEnabled(False)

    def restore_settings(self, settings):
        super().restore_settings(settings)
        key = f"grids/{self.kind}/group"
        if settings.contains(key):
            self.selected_group = settings.value(key)

    def save_settings(self, settings):
        super().save_settings(settings)
        settings.setValue(f"grids/{self.kind}/group", self.selected_group)

    def remember_group(self, title):
        self.selected_group = title

    def choose_group(self, index):
        if self.listing is not None:
            self.remember_group(self.collection.currentText())
            self.select_collection(index)

    def show_rows(self, listing):
        self.listing = replace(
            listing, rows=[(name, PackedRows.pack(rows)) for name, rows in listing.rows]
        )
        if self.paginated:
            self.update_navigation(listing)
        self.collection.addItems([title for title, _ in listing.rows])
        self.collection.setEnabled(bool(listing.rows))
        self.collection.setCurrentText(self.selected_group)
        if self.collection.currentIndex() == 0:
            self.select_collection(0)

    def select_collection(self, index):
        self.clear_grid()
        self.open_button.setEnabled(index > 0)
        rows = (
            self.listing.rows[index - 1][1]
            if index
            else PackedRows(
                [
                    entry
                    for _, torrents in self.listing.rows
                    for entry in torrents.entries
                ]
            )
        )
        if self.cached_details is not None:
            self.cached_rows(rows)
        else:
            self.add_rows(rows, index_missing=False)
        self.update_count()

    def open_collection(self):
        title, rows = self.listing.rows[self.collection.currentIndex() - 1]
        tab = self.group_tab(self.window)
        tab.group_name = title
        tab.restore_view(self.kind, title)
        tab.render(
            replace(self.listing, rows=rows, pages={}),
            cached_details=self.cached_details,
        )
        self.window.add_closable(tab, title)
        self.window.tabs.setCurrentWidget(tab)


class RankingGroup(Collage):
    parent_kind = "Top 10"
    index_title = "Index ranked torrent details"


class Top10(RankingGroup):
    kind = "Top 10"
    display_name = "Top Torrents"

    def __init__(self, window):
        super().__init__(window)
        self.ranking = ""
        self.collection = QComboBox()
        self.collection.setAccessibleName("Ranking")
        self.collection.currentIndexChanged.connect(self.select_collection)
        self.limit = QSpinBox(minimum=1, maximum=500, value=100, keyboardTracking=False)
        self.limit.setAccessibleName("Limit")
        self.limit.valueChanged.connect(self.select_collection)
        selector = QHBoxLayout()
        selector.addWidget(self.collection, 1)
        selector.addWidget(QLabel("Limit"))
        selector.addWidget(self.limit)
        self.open_button = button(selector, "Open in New Tab", self.open_collection)
        self.body.insertLayout(1, selector)
        self.refresh_button = QPushButton("Fetch Rankings")
        self.footer.insertWidget(3, self.refresh_button)
        self.refresh_button.clicked.connect(self.refresh)
        self.reset()

    def restore_settings(self, settings):
        super().restore_settings(settings)
        prefix = f"grids/{self.kind}/"
        if settings.contains(prefix + "ranking"):
            self.ranking = settings.value(prefix + "ranking")
        if settings.contains(prefix + "limit"):
            self.limit.setValue(settings.value(prefix + "limit", type=int))

    def save_settings(self, settings):
        super().save_settings(settings)
        prefix = f"grids/{self.kind}/"
        settings.setValue(prefix + "ranking", self.ranking)
        settings.setValue(prefix + "limit", self.limit.value())

    def reset(self):
        super().reset()
        self.collection.clear()
        self.collection.setEnabled(False)
        self.open_button.setEnabled(False)
        self.rankings = {}
        self.catalog = None

    def refresh(self):
        self.request(self.window.site() + tracker.TOP10)

    def render(self, listing, *, cached_details=None):
        self.reset()
        listing = replace(
            listing, rows=[(name, PackedRows.pack(rows)) for name, rows in listing.rows]
        )
        self.catalog = listing
        self.rankings = {name: (10, rows) for name, rows in listing.rows}
        self.collection.blockSignals(True)
        self.collection.addItems(list(self.rankings))
        self.collection.setCurrentText(self.ranking)
        self.collection.blockSignals(False)
        self.collection.setEnabled(bool(self.rankings))
        self.select_collection()

    def select_collection(self):
        if self.collection.currentIndex() < 0:
            return
        title = self.collection.currentText()
        self.ranking = title
        size = self.limit.value()
        loaded, rows = self.rankings[title]
        self.clear_grid()
        self.update_count()
        self.open_button.setEnabled(False)
        if size <= loaded:
            self.display_ranking(rows)
            return
        capacity = min(
            n for name, n in self.catalog.pages if name == title and n >= size
        )
        url = urljoin(self.catalog.url, self.catalog.pages[title, capacity])
        self.window.job.start(
            f"Top {size} {title}",
            partial(tracker.fetch_ranking, url, capacity),
            partial(self.receive_ranking, title, capacity),
        )

    def receive_ranking(self, title, capacity, rows):
        if not self.window.job.cleared:
            self.rankings[title] = capacity, PackedRows.pack(rows)
        self.display_ranking(rows)

    def display_ranking(self, rows):
        self.listing = replace(self.catalog, rows=rows[: self.limit.value()], pages={})
        self.show_rows(self.listing)
        self.open_button.setEnabled(bool(self.listing.rows))

    def open_collection(self):
        tab = RankingGroup(self.window)
        tab.restore_view(self.kind, self.collection.currentText())
        tab.render(self.listing)
        self.window.add_closable(tab, self.collection.currentText())
        self.window.tabs.setCurrentWidget(tab)


class NotificationActions:
    index_title = "Index notification details"

    def __init__(self, window):
        super().__init__(window)
        self.clear_button = button(self.footer, "", self.clear_selected)
        self.item_menu.addSeparator()
        self.clear_action = self.item_menu.addAction("", self.clear_button.click)
        self.view.itemSelectionChanged.connect(self.update_clear_button)
        self.update_clear_button()

    def update_clear_button(self):
        selected = self.selected()
        count = len(selected)
        enabled = False
        if count and not NO_PROFILE and self.listing and self.listing.clear_links:
            notifications = self.window.notifications
            queue = notifications.clear_job
            enabled = (
                not notifications.pages_job.isActive()
                and queue.accepting
                and any(
                    self.listing.clear_links[item.download] not in queue.targets
                    for item in selected
                )
            )
        for control in (self.clear_button, self.clear_action):
            control.setText(f"Clear Notifications ({count:,})")
            control.setEnabled(enabled)

    def clear_selected(self):
        downloads = [item.download for item in self.selected()]
        self.window.notifications.start_clear(self.listing, downloads)


class NotificationGroup(NotificationActions, Collage):
    parent_kind = "Notifications"


class CachedGrid:
    def __init__(self, window):
        super().__init__(window)
        self.restore_job = Job(self, window.activity, pool=window.cache_pool)

    def restore(self, *, scan=True):
        if self.restore_job.isActive():
            return
        site = self.window.site()
        cache = self.window.cache
        notifications = self.kind == "Notifications"
        reader = (
            tracker.cached_notifications if notifications else tracker.cached_bookmarks
        )

        def read(*, report):
            report("Reading cached rows")
            listing = reader(site, cache)
            if notifications:
                listing.rows = [
                    (name, PackedRows.pack(group)) for name, group in listing.rows
                ]
                rows = [entry for _, group in listing.rows for entry in group.entries]
            else:
                listing.rows = PackedRows.pack(listing.rows)
                rows = listing.rows.entries
            numbers = list(dict.fromkeys(row.number for row in rows))
            if not numbers:
                return listing, {}
            report(f"Reading details for {len(numbers):,} torrents")
            details = {
                number: (tags, cover, uploaded)
                for number, tags, cover, uploaded in cache.grid_details(site, numbers)
            }
            statuses = {
                number: (snatched, grabbed)
                for number, snatched, grabbed in cache.source_statuses(site, numbers)
            }
            for row in rows:
                if row.number in statuses:
                    snatched, grabbed = statuses[row.number]
                    if snatched is not None:
                        row.snatched = snatched
                    if grabbed is not None:
                        row.grabbed = grabbed
            missing = [row for row in rows if row.number not in statuses]
            for batch in batched(PackedRows(missing), 256):
                cache.store_sources(site, batch)
            return listing, details

        def restored(result):
            if self.listing is not None:
                return
            if site != self.window.site():
                if self.window.tabs.currentWidget() is self:
                    self.restore(scan=False)
                return
            listing, details = result
            if listing.rows:
                self.render(listing, cached_details=details)
                self.window.activity.write(
                    f"[{self.kind}] Restored {self.total_rows():,} torrents from DuckDB"
                )
            elif scan and self.window.tabs.currentWidget() is self:
                self.refresh()

        self.restore_job.start(f"Read cached {self.kind.lower()}", read, restored)


class Notifications(CachedGrid, NotificationActions, Collages):
    kind = "Notifications"
    paginated = False
    all_groups = "All notifications"
    group_tab = NotificationGroup
    page_received = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self.completed_clears = set()
        self.clear_job = QueueJob(self, window.activity)
        self.clear_job.changed.connect(self.update_clear_buttons)
        self.clear_job.finished.connect(self.finish_clear)
        self.pages_job = Job(self.refresh_button, window.activity)
        self.page_received.connect(self.show_batch)
        self.pages_job.finished.connect(self.scan_finished)

    def start_clear(self, listing, downloads):
        job = self.clear_job
        links = list(
            dict.fromkeys(
                listing.clear_links[d]
                for d in downloads
                if listing.clear_links[d] not in job.targets
            )
        )
        if not links:
            return
        self.window.batches.add(job)
        self.window.update_connection()
        self.refresh_button.setEnabled(False)
        job.enqueue(
            "Clear selected notifications",
            partial(
                tracker.clear_notifications,
                listing,
                links,
                self.window.cache,
                self.completed_clears.add,
            ),
            len(links),
            self.apply_clears,
            keys=links,
        )

    def apply_clears(self, result=None):
        if self.completed_clears:
            completed = self.completed_clears.copy()
            self.completed_clears.clear()
            self.cleared(completed)

    def finish_clear(self):
        self.window.batches.remove(self.clear_job)
        self.window.update_connection()
        self.refresh_button.setEnabled(True)
        self.apply_clears()
        self.update_clear_buttons()

    def update_clear_buttons(self):
        for tab in self.window.tab_widgets():
            if isinstance(tab, NotificationActions):
                tab.update_clear_button()

    def refresh(self):
        self.seen = {
            (name, row.download)
            for name, rows in (self.listing.rows if self.listing else [])
            for row in rows
        }
        self.window.connection.setEnabled(False)
        self.pages_job.start(
            "Scan notifications",
            partial(
                tracker.scan_notifications,
                self.window.site(),
                self.window.cache,
                self.page_received.emit,
            ),
            self.render,
        )
        self.update_clear_buttons()

    def show_batch(self, page):
        if self.pages_job.cancelled or not self.pages_job.isActive():
            return
        if self.listing is None:
            self.listing = tracker.Listing(
                self.window.site() + tracker.NOTIFICATIONS, [], {}, page.account
            )
        groups = dict(self.listing.rows)
        visible = []
        for name, rows in page.rows:
            if name not in groups:
                groups[name] = PackedRows([])
                self.listing.rows.append((name, groups[name]))
                self.collection.addItem(name)
            for row in rows:
                key = (name, row.download)
                if key in self.seen:
                    continue
                self.seen.add(key)
                groups[name].append(row)
                self.listing.clear_links[row.download] = page.clear_links[row.download]
                if (
                    not self.collection.currentIndex()
                    or self.collection.currentText() == name
                ):
                    visible.append(row)
        if (
            self.collection.currentText() != self.selected_group
            and self.selected_group in groups
        ):
            self.collection.setCurrentText(self.selected_group)
        elif visible:
            self.add_rows(visible, index_missing=False)
        self.collection.setEnabled(bool(groups))
        self.update_count()

    def scan_finished(self):
        self.seen.clear()
        if self.pages_job.cancelled:
            self.render(
                tracker.cached_notifications(self.window.site(), self.window.cache)
            )
        self.window.update_connection()
        self.update_clear_buttons()

    def cleared(self, links):
        if not links:
            return
        listing = self.listing
        remaining = []
        for name, rows in listing.rows:
            rows = [
                row for row in rows if listing.clear_links[row.download] not in links
            ]
            if rows:
                remaining.append((name, rows))
        with ExitStack() as views:
            for tab in self.window.tab_widgets():
                if isinstance(tab, NotificationActions):
                    views.enter_context(tab.preserve_view())
            self.render(
                replace(
                    listing,
                    rows=remaining,
                    clear_links={
                        download: link
                        for download, link in listing.clear_links.items()
                        if link not in links
                    },
                ),
                cached_details=self.cached_details,
            )

    def render(self, listing, *, cached_details=None):
        super().render(listing, cached_details=cached_details)
        groups = dict(listing.rows)
        for tab in self.window.tab_widgets():
            if isinstance(tab, NotificationGroup):
                tab.render(
                    replace(listing, rows=groups.get(tab.group_name, [])),
                    cached_details=cached_details,
                )


class Search(TorrentGrid):
    kind = "Search"

    def __init__(self, window):
        super().__init__(window)
        self.field = QComboBox()
        self.field.addItem("Torrents", "searchtext")
        self.field.addItem("Tags", "taglist")
        self.row.insertWidget(0, self.field)
        self.query = QLineEdit()
        self.row.insertWidget(1, self.query, 1)
        self.query.returnPressed.connect(self.search)
        button(self.row, "Search", self.search)
        self.add_navigation(self.row)

    def reset(self):
        super().reset()
        self.reset_navigation()

    def show_rows(self, listing):
        super().show_rows(listing)
        self.update_navigation(listing)

    def search(self):
        self.request(
            tracker.search_url(
                self.window.site(), self.field.currentData(), self.query.text()
            )
        )


class Bookmarks(CachedGrid, TorrentGrid):
    page_received = Signal(list)
    kind = "Bookmarks"
    index_title = "Index bookmark details"

    def __init__(self, window):
        super().__init__(window)
        row = self.row
        self.refresh_button = QPushButton("Fetch Bookmarks")
        self.refresh_button.clicked.connect(lambda: self.refresh(index_missing=False))
        self.footer.insertWidget(3, self.refresh_button)
        self.remove_snatched_button = button(
            self.footer, "Remove Snatched", self.remove_snatched
        )
        self.hide_snatched = QCheckBox("Hide Snatched")
        self.hide_snatched.setChecked(
            window.settings.value("hideSnatched", True, type=bool)
        )
        self.hide_snatched.toggled.connect(self.filter_rows)
        row.addWidget(self.hide_snatched)
        self.hide_grabbed = QCheckBox("Hide Grabbed")
        self.hide_grabbed.setChecked(
            window.settings.value("hideGrabbed", False, type=bool)
        )
        self.hide_grabbed.toggled.connect(self.filter_rows)
        self.status_filter.currentIndexChanged.connect(self.hide_snatched.setDisabled)
        self.status_filter.currentIndexChanged.connect(self.hide_grabbed.setDisabled)
        row.addWidget(self.hide_grabbed)
        row.addStretch()
        self.count_label = QLabel()
        row.addWidget(self.count_label)
        self.pages_job = QueueJob(self.toolbar, window.activity, background=False)
        self.page_received.connect(self.show_batch)
        self.pages_job.finished.connect(lambda: self.refresh_button.setEnabled(True))
        self.pages_job.finished.connect(
            lambda: self.remove_snatched_button.setEnabled(True)
        )
        self.pages_job.finished.connect(self.sync_stopped_changes)
        self.pages_job.finished.connect(self.update_fetch_button)
        self.pages_job.finished.connect(self.update_count)
        self.pages_job.finished.connect(window.update_connection)
        self.reset()

    def reset(self):
        super().reset()
        self.update_count()

    def show_batch(self, rows):
        if self.pages_job.cancelled:
            return
        if self.listing is None:
            self.listing = tracker.Listing(
                self.window.site() + tracker.BOOKMARKS, [], {}
            )
        self.add_rows(
            rows, prepend=True, offset=self.streamed, index_missing=self.index_scan
        )
        self.streamed += len(rows)
        self.update_count()

    def start_update(self, name, operation, receive, count=None):
        self.refresh_button.setEnabled(False)
        self.remove_snatched_button.setEnabled(False)
        self.window.connection.setEnabled(False)
        if count is None:
            self.pages_job.start(name, operation, receive, lock_ui=False)
        else:
            self.pages_job.enqueue(name, operation, count, receive)

    def sync_stopped_changes(self):
        job = self.pages_job
        if job.cancelled and job.advance == job.advance_batch:
            self.apply_bookmark_change(
                tracker.cached_bookmarks(self.window.site(), self.window.cache)
            )

    def apply_bookmark_change(self, listing):
        if self.listing is None and self.window.tabs.currentWidget() is not self:
            if self.restore_job.isActive():
                self.restore_job.cancel_sequence()
            self.window.bookmark_ids = {row.number for row in listing.rows}
            self.window.bookmarks_changed.emit()
            return
        self.scanned(listing)

    def scanned(self, listing, streamed=0, index_missing=True):
        if self.listing is None and not streamed and index_missing:
            self.render(listing)
            return
        previous = self.listing.rows if self.listing else []
        added = len(listing.rows) - len(previous)
        # Other grids can update tracker status between bookmark scans.
        incoming = PackedRows.pack(listing.rows)
        changes = []
        rebuild = added < streamed
        if not rebuild:
            current = PackedRows(
                [
                    self.view.numbers[entry.number].info
                    for entry in PackedRows.pack(previous).entries
                ]
            )
            for old, row in zip(current, PackedRows(incoming.entries[added:])):
                if old == row:
                    continue
                if replace(old, grabbed=row.grabbed, snatched=row.snatched) != row:
                    rebuild = True
                    break
                changes.append(row)
        if rebuild:
            # Removing a bookmark changes row positions without making the
            # remaining bookmarks new downloads.
            existing = set(self.view.numbers)
            # Publish membership only after the replacement rows are in place.
            with self.preserve_view():
                super().reset()
                self.listing = replace(listing, rows=incoming)
                self.add_rows(self.listing.rows, index_missing=False)
                if index_missing:
                    self.index_numbers.extend(
                        n
                        for n in self.view.numbers
                        if n not in existing and n not in self.tags.indexed
                    )
                self.update_count()
            return
        for row in changes:
            item = self.view.numbers[row.number]
            item.info = replace(item.info, snatched=row.snatched, grabbed=row.grabbed)
            self.view.model().update_status(item)
            self.filter_item(row.number)
        for batch in batched(changes, 512):
            self.window.cache.store_sources(self.window.site(), batch)
        self.listing = replace(listing, rows=incoming)
        if added > streamed:
            self.add_rows(
                PackedRows(incoming.entries[streamed:added]),
                prepend=True,
                offset=streamed,
                index_missing=index_missing,
            )
        elif changes and self.sort_order.currentData()[0] in ("snatched", "grabbed"):
            self.sort_rows()
        self.update_count()

    def clear_filters(self):
        self.hide_snatched.setChecked(False)
        self.hide_grabbed.setChecked(False)
        super().clear_filters()

    def matches(self, torrent):
        if self.status_filter.currentIndex():
            return super().matches(torrent)
        return (
            not (self.hide_snatched.isChecked() and torrent.snatched)
            and not (self.hide_grabbed.isChecked() and torrent.grabbed)
            and super().matches(torrent)
        )

    def start_scan(self, title, operation, index_missing):
        self.index_scan = index_missing
        self.streamed = 0
        self.refresh_button.setEnabled(False)
        self.remove_snatched_button.setEnabled(False)
        self.fetch_button.setEnabled(False)
        self.linked_button.setEnabled(False)
        self.all_linked_button.setEnabled(False)
        self.window.connection.setEnabled(False)
        self.pages_job.start(
            title,
            operation,
            lambda listing: self.scanned(listing, self.streamed, self.index_scan),
        )

    def remove_snatched(self):
        if (
            QMessageBox.question(
                self,
                APP,
                "Remove snatched bookmarks across all pages?",
                defaultButton=QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.start_update(
                self.remove_snatched_button.text(),
                partial(tracker.remove_snatched, self.window.site(), self.window.cache),
                partial(self.scanned, index_missing=False),
            )

    def refresh(self, *, index_missing=True):
        self.start_scan(
            "Scan bookmarks",
            partial(
                tracker.scan_bookmarks,
                self.window.site(),
                self.window.cache,
                self.page_received.emit,
            ),
            index_missing,
        )

    def show_rows(self, listing):
        self.listing = replace(listing, rows=PackedRows.pack(listing.rows))
        listing = self.listing
        if self.cached_details is not None:
            self.cached_rows(listing.rows)
        else:
            super().show_rows(listing)
        self.update_count()

    def update_count(self):
        count = self.total_rows()
        self.count_label.setText(
            f"{count:,} bookmark" if count == 1 else f"{count:,} bookmarks"
        )
        if self.listing is not None:
            self.window.bookmark_ids = set(self.view.numbers)
        self.window.bookmarks_changed.emit()


class StartupProgress(QProgressDialog):
    ready = Signal()

    def __init__(self, window):
        super().__init__("", "", 0, 400, window)
        self.setWindowTitle("Starting EmpRemote")
        self.setCancelButton(None)
        self.setMinimumDuration(500)
        self.setAutoReset(False)
        self.pool = window.cache_pool
        self.loop = QEventLoop(self)
        self.ready.connect(self.loop.quit, Qt.QueuedConnection)

    def step(self, number, message, percent=0):
        self.setLabelText(f"Step {number} of 4 - {message}")
        self.setValue((number - 1) * 100 + percent)
        QApplication.processEvents()

    def run(self, operation, *args):
        future = self.pool.submit(operation, *args)
        future.add_done_callback(lambda _: self.ready.emit())
        self.loop.exec()
        return future.result()

    def finish(self):
        self.setValue(self.maximum())
        self.reset()
        self.deleteLater()


class Window(QMainWindow):
    shutdown = None
    deciding = False
    monitor = None
    bookmarks_changed = Signal()
    detail_cover_loaded = Signal(int, object)

    def is_bookmarked(self, number):
        return number in self.bookmark_ids

    def __init__(self):
        super().__init__()
        self.settings = SessionSettings() if NO_PROFILE else QSettings(APP, APP)
        self.setWindowTitle(APP)
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip(APP)
        tray_menu = QMenu(self)
        tray_menu.addAction(f"Show {APP}", self.restore_from_tray)
        tray_menu.addAction("Quit", self.quit_from_tray)
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self.tray_activated)
        self.resize(
            min(1420, self.screen().availableGeometry().width() - 40),
            min(890, self.screen().availableGeometry().height() - 80),
        )
        self.activity = Activity(
            self,
            self.settings.value("workerThreads", 1, type=int),
            self.settings.value("imageThreads", 4, type=int),
            self.settings.value("indexThreads", 1, type=int),
        )
        self.addDockWidget(Qt.BottomDockWidgetArea, self.activity)
        self.resizeDocks([self.activity], [160], Qt.Vertical)
        view_menu = self.menuBar().addMenu("View")
        view_menu.addAction(self.activity.toggleViewAction())
        self.activity.write(f"EmpRemote {version('empremote')} started")
        self.cover_cache = CoverCache(self)
        self.cache_pool = CachePool()
        self.destroyed.connect(partial(self.cache_pool.shutdown, wait=False))
        self.startup = StartupProgress(self)
        self.startup.step(1, "Opening DuckDB cache")
        self.cache = Cache(
            ":memory:" if NO_PROFILE else cache_path(),
            self.settings.value("cacheMinutes", 60, type=int),
            image_quality=self.settings.value("imageCacheQuality", "Medium"),
            linked_kb=self.settings.value(
                "minimumLinkedKB", DEFAULT_LINKED_KB, type=int
            ),
            torrent_storage=self.settings.value("torrentStorage", DEFAULT_STORAGE),
            memory_gib=self.settings.value(
                "cacheMemoryGiB", DEFAULT_MEMORY_GIB, type=int
            ),
            startup=self.startup,
        )
        self.activity.write("Opened DuckDB cache")
        themes = self.menuBar().addMenu("Theme")
        group = QActionGroup(self)
        for name, theme in qt_themes.get_themes().items():
            action = themes.addAction(name.replace("_", " ").title())
            action.setCheckable(True)
            group.addAction(action)
            action.triggered.connect(partial(self.theme, name, theme))
            if name == self.settings.value("theme", "github_dark"):
                action.setChecked(True)
                qt_themes.set_theme(theme)
        self.menuBar().addMenu("Help").addAction(
            "Check for updates…", lambda: UpdateDialog(self).exec()
        ).setEnabled(not NO_PROFILE)
        panel = QWidget()
        self.setCentralWidget(panel)
        layout = QVBoxLayout(panel)
        row = QHBoxLayout()
        self.connection = QWidget()
        self.connection.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.connection)
        row.addWidget(QLabel("Tracker"))
        self.host = QComboBox(editable=True)
        self.host.addItems([SITE, "https://www.emparadise.rs"])
        self.host.setCurrentText(self.settings.value("site", SITE))
        self.related = Related(self)
        row.addWidget(self.host, 1)
        button(row, "Sign In", self.sign_in).setEnabled(not NO_PROFILE)
        button(row, "Launch", lambda: QDesktopServices.openUrl(QUrl(self.site())))
        self.tabs = QTabWidget()
        self.tabs.setMovable(True)
        layout.addWidget(self.tabs)
        self.linked_job = QueueJob(self, self.activity, pool=self.activity.linked_pool)
        self.status_page = Status(self.activity)
        self.status_page.kind = "Status"
        self.tabs.addTab(self.status_page, "Status")
        self.bookmark_ids = set()
        self.pages = []
        self.notifications = Notifications(self)
        for page in (
            Bookmarks(self),
            Collages(self),
            Search(self),
            self.notifications,
            Top10(self),
        ):
            page.restore_settings(self.settings)
            self.pages.append(page)
            self.tabs.addTab(page, page.display_name)
        self.torrents = Torrents(self)
        self.tabs.addTab(self.torrents, "Torrents")
        self.details = DetailDock(self)
        self.addDockWidget(Qt.RightDockWidgetArea, self.details)
        self.tags_dock = TagsDock(self)
        self.splitDockWidget(self.details, self.tags_dock, Qt.Vertical)
        self.resizeDocks([self.details], [342], Qt.Horizontal)
        self.resizeDocks([self.details, self.tags_dock], [560, 200], Qt.Vertical)
        view_menu.addAction(self.details.toggleViewAction())
        view_menu.addAction(self.tags_dock.toggleViewAction())
        self.tray_action = view_menu.addAction("Minimize to Tray")
        self.tray_action.setCheckable(True)
        self.tray_action.setChecked(
            self.settings.value("minimizeToTray", True, type=bool)
        )
        self.tray_action.toggled.connect(
            lambda checked: self.settings.setValue("minimizeToTray", checked)
        )
        self.background_images = BackgroundImages(self)
        self.preferences = Settings(self)
        view_menu.addAction("Settings", self.open_settings)
        self.host.currentTextChanged.connect(self.reset)
        self.host.currentTextChanged.connect(self.change_site)
        self.job = Job(panel, self.activity)
        self.batches = set()
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
            self.restoreState(self.settings.value("layout"))
            self.pages[2].field.setCurrentIndex(
                self.settings.value("searchMode", type=int)
            )
        self.startup.step(2, "Reading bookmark IDs")
        self.bookmark_ids = self.startup.run(
            self.cache.site_bookmark_ids, urlsplit(self.site()).hostname
        )
        self.startup.step(3, "Checking saved torrent tabs")
        if self.settings.contains("tabOrder"):
            saved = self.settings.value("tabOrder", type=list)
            numbers = [int(kind) for kind in saved if kind.isdecimal()]
            available = (
                self.startup.run(self.cache.source_ids, self.site(), numbers)
                if numbers
                else set()
            )
            order = [
                kind for kind in saved if not kind.isdecimal() or int(kind) in available
            ]
            for index, kind in enumerate(order):
                self.startup.step(
                    4,
                    f"Restoring tab {index + 1} of {len(order)}",
                    index * 100 // len(order),
                )
                if kind == "Settings":
                    self.add_closable(self.preferences, kind)
                if kind.isdecimal():
                    self.add_torrent(int(kind))
                self.tabs.tabBar().moveTab(self.tabs.indexOf(self.by_kind(kind)), index)
            active = self.settings.value("activeTab")
            if active in order:
                self.tabs.setCurrentWidget(self.by_kind(active))
            self.details.content.restoreState(self.settings.value("detailsLayout"))
        self.startup.finish()
        self.startup = None
        self.tabs.currentChanged.connect(self.open_tab)
        self.open_tab(self.tabs.currentIndex())
        self.background_images.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized():
            QTimer.singleShot(0, self, self.minimize_to_tray)

    def minimize_to_tray(self):
        if (
            self.isVisible()
            and self.isMinimized()
            and self.tray_action.isChecked()
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            self.tray.show()
            self.hide()

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.restore_from_tray()

    def restore_from_tray(self):
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()
        self.tray.hide()

    def quit_from_tray(self):
        if self.close():
            QApplication.quit()

    def closeEvent(self, event):
        if self.shutdown is None and not self.request_shutdown():
            event.ignore()
            return
        super().closeEvent(event)

    def request_shutdown(self, installer=None):
        if self.deciding or self.shutdown is not None:
            return False
        self.deciding = True
        allowed = self.preferences.can_close()
        self.deciding = False
        if not allowed:
            return False
        self.shutdown = Shutdown(self, installer, self.monitor)
        self.tray.hide()
        self.shutdown.stop()
        self.torrents.model.clear()
        if not NO_PROFILE:
            self.save_settings()
        if self.monitor is not None:
            QApplication.exit()
        return True

    def save_settings(self):
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("layout", self.saveState())
        self.settings.setValue("searchMode", self.pages[2].field.currentIndex())
        self.settings.setValue("hideSnatched", self.pages[0].hide_snatched.isChecked())
        self.settings.setValue("hideGrabbed", self.pages[0].hide_grabbed.isChecked())
        for page in self.tab_widgets():
            if isinstance(page, TorrentGrid):
                page.save_settings(self.settings)
        order = [page.kind for page in self.tab_widgets() if page.kind != "Collage"]
        self.settings.setValue("tabOrder", order)
        active = self.tabs.currentWidget()
        self.settings.setValue(
            "activeTab", active.parent_kind if active.kind == "Collage" else active.kind
        )
        self.settings.setValue("detailsLayout", self.details.content.saveState())
        self.settings.setValue(
            "torrentsHeader", self.torrents.view.horizontalHeader().saveState()
        )
        self.settings.setValue("site", self.host.currentText().strip().rstrip("/"))
        self.settings.sync()

    def theme(self, name, theme):
        qt_themes.set_theme(theme)
        self.settings.setValue("theme", name)

    def reset(self):
        self.bookmark_ids.clear()
        self.details.select(None)
        self.torrents.model.clear()
        self.tabs.blockSignals(True)
        if self.linked_job.isActive():
            self.linked_job.cancel_sequence()
        for tab in self.tab_widgets():
            if isinstance(tab, TorrentTab) or tab.kind == "Collage":
                self.close_tab(tab)
        self.tabs.blockSignals(False)
        for page in self.pages:
            page.reset()
            page.title_filter.clear()
            page.tags.clear_filters()
            page.tags.query = ""
        tab = self.tabs.currentWidget()
        self.tags_dock.set_page(tab if isinstance(tab, TorrentGrid) else None)

    def change_site(self):
        self.tags_dock.change_site()
        self.bookmark_ids = self.cache.site_bookmark_ids(urlsplit(self.site()).hostname)
        self.bookmarks_changed.emit()
        tab = self.tabs.currentWidget()
        if isinstance(tab, (Bookmarks, Notifications)):
            tab.restore(scan=False)

    def start_batch(self, name, operation, receive):
        job = Job(self.centralWidget(), self.activity)
        self.batches.add(job)
        self.update_connection()
        job.finished.connect(self.batch_finished)
        job.start(name, operation, receive, lock_ui=False)
        return job

    def batch_finished(self):
        job = self.sender()
        self.batches.remove(job)
        self.update_connection()
        job.deleteLater()

    def update_connection(self):
        self.connection.setEnabled(
            not self.batches
            and not self.pages[0].pages_job.isActive()
            and not self.notifications.pages_job.isActive()
        )

    def site(self):
        site = self.host.currentText().strip().rstrip("/")
        self.settings.setValue("site", site)
        return site

    def tab_widgets(self):
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    def by_kind(self, kind):
        return next(t for t in self.tab_widgets() if t.kind == kind)

    def add_torrent(self, number):
        tab = TorrentTab(self, number)
        return self.add_closable(tab, f"Torrent {number}")

    def open_settings(self):
        if self.tabs.indexOf(self.preferences) < 0:
            self.add_closable(self.preferences, "Settings")
        self.tabs.setCurrentWidget(self.preferences)

    def add_closable(self, tab, title):
        index = self.tabs.addTab(tab, title)
        close = QToolButton()
        close.setAutoRaise(True)
        close.setIcon(self.style().standardIcon(QStyle.SP_TitleBarCloseButton))
        close.setToolTip("Close tab")
        close.clicked.connect(partial(self.close_tab, tab))
        self.tabs.tabBar().setTabButton(index, QTabBar.RightSide, close)
        return tab

    def close_tab(self, tab):
        if tab is self.preferences and (tab.busy() or not tab.can_close()):
            return
        self.tabs.removeTab(self.tabs.indexOf(tab))
        if isinstance(tab, TorrentGrid):
            tab.save_settings(self.settings)
            tab.reset()
        if tab is not self.preferences:
            self.dispose_tab(tab)

    def dispose_tab(self, tab):
        for job in tab.findChildren(Job):
            if job.isActive():
                job.finished.connect(partial(self.dispose_tab, tab))
                return
        tab.deleteLater()

    def jump_related(self, number):
        page = self.tabs.currentWidget()
        if (
            not isinstance(page, TorrentGrid)
            or number not in page.view.numbers
            or page.view.numbers[number].isHidden()
        ):
            _, row = self.cache.torrent_source(self.site(), number)
            origin = page.parent_kind if page.kind == "Collage" else page.kind
            page = Collage(self)
            page.parent_kind = origin
            page.restore_view("Related Torrents", number)
            page.render(tracker.Listing(self.site(), [row], {}))
            self.add_closable(page, "Related Torrents")
            self.tabs.setCurrentWidget(page)
        view = page.view
        item = view.numbers[number]
        view.setCurrentItem(item, QItemSelectionModel.ClearAndSelect)
        view.doItemsLayout()
        view.scrollTo(view.indexFromItem(item), view.ScrollHint.PositionAtCenter)
        view.setFocus()

    def open_torrent(self, number):
        for tab in self.tab_widgets():
            if isinstance(tab, TorrentTab) and tab.number == number:
                self.tabs.setCurrentWidget(tab)
                return
        self.tabs.setCurrentWidget(self.add_torrent(number))

    def selection_changed(self):
        tab = self.tabs.currentWidget()
        number = None
        if isinstance(tab, TorrentTab):
            number = tab.number
        elif isinstance(tab, Browser):
            item = tab.view.currentItem()
            if item and item.isSelected():
                number = tab.item_id(item)
        elif isinstance(tab, Torrents):
            index = tab.view.currentIndex()
            if tab.view.selectionModel().isSelected(index):
                number = index.data(Qt.UserRole)
        if self.details.number != number:
            self.details.select(number)

    def open_tab(self, index):
        tab = self.tabs.widget(index)
        self.tags_dock.set_page(tab if isinstance(tab, TorrentGrid) else None)
        if tab is not self.torrents and self.torrents.model.snapshot is not None:
            self.torrents.model.clear()
        if tab in (self.torrents, self.preferences):
            tab.refresh()
        if isinstance(tab, Collage):
            self.details.select(None)
        else:
            self.selection_changed()
        if (
            isinstance(tab, (Bookmarks, Notifications))
            and not tab.pages_job.isActive()
            and not tab.listing
        ):
            tab.restore()

    def sign_in(self):
        self.reset()
        self.job.start(
            "Sign in",
            partial(login, self.site()),
            self.signed_in,
        )

    def signed_in(self, result):
        self.pages[0].refresh()
        self.open_tab(self.tabs.currentIndex())


def start_instance():
    path = cache_path().with_name("empremote.lock")
    name = f"{APP}-{sha256(str(path).encode()).hexdigest()[:24]}"
    # Serialize launches until the first process is listening for restore requests.
    startup = QLockFile(str(path.with_suffix(".startup.lock")))
    if not startup.lock():
        sys.exit(startup.error().value)
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        if lock.error() != QLockFile.LockError.LockFailedError:
            sys.exit(lock.error().value)
        socket = QLocalSocket()
        socket.connectToServer(name)
        if not socket.waitForConnected():
            sys.exit(socket.errorString())
        sys.exit(0)

    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(name):
        sys.exit(server.errorString())
    startup.unlock()
    return lock, server


def main():
    if sys.platform == "win32":
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID("EmpRemote.Desktop")
    app = QApplication(sys.argv)
    if not NO_PROFILE:
        lock, server = start_instance()
    icon = distribution("empremote").locate_file("empremote/EmpRemote.ico")
    app.setWindowIcon(QIcon(str(icon)))
    window = Window()
    window.monitor = start_monitor

    def restore():
        server.nextPendingConnection().deleteLater()
        window.restore_from_tray()

    if not NO_PROFILE:
        server.newConnection.connect(restore)
    window.show()
    result = app.exec()
    window.monitor = None
    if window.shutdown is not None:
        window.shutdown.drain()
    if not NO_PROFILE:
        server.close()
        lock.unlock()
    if sys.platform != "win32" and window.shutdown and window.shutdown.installer:
        import os

        os.execv(
            sys._base_executable,
            [sys._base_executable, "-I", str(window.shutdown.installer)],
        )
    sys.exit(result)
