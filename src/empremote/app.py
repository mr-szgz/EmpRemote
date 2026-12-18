import sys
from functools import partial
from hashlib import sha256
from importlib.metadata import distribution, version

import qt_themes
from PySide6.QtCore import QEvent, QLockFile, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QIcon
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStyle,
    QSystemTrayIcon,
    QTabBar,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import APP, tracker
from .activity import Activity
from .browser import SITE, login
from .cache import Cache, cache_path
from .grid import Browser, TorrentGrid, button
from .jobs import Job
from .settings import Settings
from .status import Status
from .torrents import DetailDock, Torrents, TorrentTab
from .updates import UpdateDialog


class Collages(Browser):
    kind = "Collages"

    def __init__(self, window):
        super().__init__(window)
        button(self.row, "Refresh", self.refresh)
        self.view = QTreeWidget(alternatingRowColors=True)
        self.view.setHeaderLabels(["Subscribed collages"])
        self.view.setExpandsOnDoubleClick(False)
        self.body.addWidget(self.view, 1)
        self.connect_view()
        self.add_navigation()

    def refresh(self):
        self.request(
            self.listing.url if self.listing else self.window.site() + tracker.COLLAGES
        )

    def reset(self):
        self.listing = None
        self.view.clear()
        self.reset_navigation()

    def show_rows(self, listing):
        self.update_navigation(listing)
        for title, torrents in listing.rows:
            group = QTreeWidgetItem(self.view, [title])
            for torrent in torrents:
                item = QTreeWidgetItem(group, [torrent.title])
                item.setData(0, Qt.UserRole, torrent.number)

    def item_id(self, item):
        return item.data(0, Qt.UserRole)

    def open_item(self, item, column):
        if item.parent():
            self.window.open_torrent(self.item_id(item))
        else:
            title, rows = self.listing.rows[self.view.indexOfTopLevelItem(item)]
            tab = Collage(self.window)
            tab.render(tracker.Listing(self.listing.url, rows, {}, {}))
            self.window.add_closable(tab, title)
            self.window.tabs.setCurrentWidget(tab)


class Collage(TorrentGrid):
    kind = "Collage"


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
        self.add_navigation()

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


class Bookmarks(TorrentGrid):
    page_received = Signal(list)
    kind = "Bookmarks"
    index_title = "Index bookmark details"

    def __init__(self, window):
        super().__init__(window)
        row = self.row
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(lambda: self.refresh(index_missing=False))
        self.footer.insertWidget(1, self.refresh_button)
        self.bulk_remove = button(
            self.footer, "Bulk remove bookmarks…", self.show_removal_options
        )
        self.bulk_remove.setToolTip(
            "Choose a tracker rule, then confirm removal across all pages. "
            "Filters and selection do not limit removal."
        )
        self.removal_menu = QMenu(self.bulk_remove)
        row.addStretch()
        self.count_label = QLabel()
        row.addWidget(self.count_label)
        self.pages_job = Job(self.toolbar, window.activity)
        self.page_received.connect(self.show_batch)
        self.pages_job.finished.connect(lambda: self.refresh_button.setEnabled(True))
        self.pages_job.finished.connect(self.update_fetch_button)
        self.pages_job.finished.connect(self.update_count)
        self.pages_job.finished.connect(lambda: window.connection.setEnabled(True))
        self.reset()

    def reset(self):
        super().reset()
        self.update_count()

    def restore(self):
        result = tracker.cached_bookmarks(self.window.site(), self.window.cache)
        if result.rows:
            self.listing = result
            self.add_rows(result.rows, index_missing=False)
            self.update_count()
            self.window.activity.write(
                f"[Bookmarks] Restored {self.view.count():,} bookmarks from DuckDB"
            )

    def show_batch(self, rows):
        if self.listing is None:
            self.listing = tracker.Listing(
                self.window.site() + tracker.BOOKMARKS, [], {}, {}
            )
        self.add_rows(
            rows, prepend=True, offset=self.streamed, index_missing=self.index_scan
        )
        self.streamed += len(rows)
        self.update_count()

    def scanned(self, listing, streamed=0, index_missing=True):
        if self.listing is None and not streamed and index_missing:
            self.render(listing)
            return
        previous = self.listing.rows if self.listing else []
        added = len(listing.rows) - len(previous)
        if added < streamed or listing.rows[added:] != previous:
            self.render(listing)
            return
        self.listing = listing
        if added > streamed:
            self.add_rows(
                listing.rows[streamed:added],
                prepend=True,
                offset=streamed,
                index_missing=index_missing,
            )
        self.update_count()

    def refresh(self, *, index_missing=True):
        self.index_scan = index_missing
        self.streamed = 0
        self.refresh_button.setEnabled(False)
        self.bulk_remove.setEnabled(False)
        self.fetch_button.setEnabled(False)
        self.window.connection.setEnabled(False)
        self.pages_job.start(
            "Scan bookmarks",
            partial(
                tracker.scan_bookmarks,
                self.window.site(),
                self.window.cache,
                self.page_received.emit,
            ),
            lambda listing: self.scanned(listing, self.streamed, self.index_scan),
        )

    def show_removal_options(self):
        self.window.job.start(
            "Read bookmark removal options",
            partial(tracker.bookmark_actions, self.window.site()),
            self.populate_removal_menu,
        )

    def populate_removal_menu(self, listing):
        menu = self.removal_menu
        menu.clear()
        for label in listing.cleanup:
            menu.addAction(label + "…", partial(self.confirm_removal, listing, label))
        if not listing.cleanup:
            menu.addAction("No bulk removal options available").setEnabled(False)
        menu.popup(self.bulk_remove.mapToGlobal(self.bulk_remove.rect().bottomLeft()))

    def show_rows(self, listing):
        super().show_rows(listing)
        self.update_count()

    def update_count(self):
        count = self.view.count()
        self.count_label.setText(
            f"{count:,} bookmark" if count == 1 else f"{count:,} bookmarks"
        )
        self.bulk_remove.setEnabled(bool(count) and not self.pages_job.isActive())

    def confirm_removal(self, listing, label):
        if (
            QMessageBox.question(
                self,
                "Bulk remove bookmarks",
                f"Apply “{label}” to bookmarks on {listing.account}?\n\n"
                "This removes all matching bookmarks from the tracker across "
                "all pages, including hidden and unselected bookmarks.",
                defaultButton=QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.window.job.start(
                label,
                partial(
                    tracker.act,
                    listing,
                    [],
                    cleanup=label,
                    cache=self.window.cache,
                ),
                self.render,
            )


class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings(APP, APP)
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
        self.cache = Cache(
            cache_path(), self.settings.value("cacheMinutes", 60, type=int)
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
        )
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
        row.addWidget(self.host, 1)
        button(row, "Sign in…", self.sign_in)
        self.tabs = QTabWidget()
        self.tabs.setMovable(True)
        layout.addWidget(self.tabs)
        self.status_page = Status(self.activity)
        self.status_page.kind = "Status"
        self.tabs.addTab(self.status_page, "Status")
        self.pages = []
        for page in (Bookmarks(self), Collages(self), Search(self)):
            self.pages.append(page)
            self.tabs.addTab(page, page.kind)
        self.torrents = Torrents(self)
        self.tabs.addTab(self.torrents, "Torrents")
        self.details = DetailDock(self)
        self.addDockWidget(Qt.RightDockWidgetArea, self.details)
        self.resizeDocks([self.details], [342], Qt.Horizontal)
        view_menu.addAction(self.details.toggleViewAction())
        self.tray_action = view_menu.addAction("Minimize to Tray")
        self.tray_action.setCheckable(True)
        self.tray_action.setChecked(
            self.settings.value("minimizeToTray", True, type=bool)
        )
        self.tray_action.toggled.connect(
            lambda checked: self.settings.setValue("minimizeToTray", checked)
        )
        self.preferences = Settings(self)
        view_menu.addAction("Settings", self.open_settings)
        self.host.currentTextChanged.connect(self.reset)
        self.host.currentTextChanged.connect(self.pages[0].restore)
        self.job = Job(panel, self.activity)
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
            self.restoreState(self.settings.value("layout"))
            self.pages[2].field.setCurrentIndex(
                self.settings.value("searchMode", type=int)
            )
        if self.settings.contains("tabOrder"):
            for index, kind in enumerate(self.settings.value("tabOrder", type=list)):
                if kind == "Settings":
                    self.add_closable(self.preferences, kind)
                if kind.isdecimal():
                    self.add_torrent(int(kind))
                self.tabs.tabBar().moveTab(self.tabs.indexOf(self.by_kind(kind)), index)
            self.tabs.setCurrentWidget(self.by_kind(self.settings.value("activeTab")))
            self.details.content.restoreState(self.settings.value("detailsLayout"))
        self.pages[0].restore()
        self.tabs.currentChanged.connect(self.open_tab)
        self.open_tab(self.tabs.currentIndex())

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
        if not self.preferences.can_close():
            event.ignore()
            return
        self.tray.hide()
        self.settings.setValue("geometry", self.saveGeometry())
        self.settings.setValue("layout", self.saveState())
        self.settings.setValue("searchMode", self.pages[2].field.currentIndex())
        order = [page.kind for page in self.tab_widgets() if page.kind != "Collage"]
        self.settings.setValue("tabOrder", order)
        active = self.tabs.currentWidget().kind
        self.settings.setValue(
            "activeTab", "Collages" if active == "Collage" else active
        )
        self.settings.setValue("detailsLayout", self.details.content.saveState())
        self.settings.setValue("site", self.host.currentText().strip().rstrip("/"))
        self.settings.sync()
        super().closeEvent(event)

    def theme(self, name, theme):
        qt_themes.set_theme(theme)
        self.settings.setValue("theme", name)

    def reset(self):
        self.details.select(None)
        self.torrents.view.clear()
        self.tabs.blockSignals(True)
        for tab in self.tab_widgets():
            if isinstance(tab, TorrentTab) or tab.kind == "Collage":
                self.close_tab(tab)
        self.tabs.blockSignals(False)
        for page in self.pages:
            page.reset()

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
        if tab is self.preferences and not tab.can_close():
            return
        self.tabs.removeTab(self.tabs.indexOf(tab))
        if isinstance(tab, TorrentGrid):
            tab.reset()
        if tab is not self.preferences:
            self.dispose_tab(tab)

    def dispose_tab(self, tab):
        for job in tab.findChildren(Job):
            if job.isActive():
                job.finished.connect(partial(self.dispose_tab, tab))
                return
        tab.deleteLater()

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
        elif isinstance(tab, (Browser, Torrents)):
            item = tab.view.currentItem()
            if item and item.isSelected():
                number = (
                    tab.item_id(item)
                    if isinstance(tab, Browser)
                    else item.data(0, Qt.UserRole)
                )
        self.details.select(number)

    def open_tab(self, index):
        tab = self.tabs.widget(index)
        if tab in (self.torrents, self.preferences):
            tab.refresh()
        self.selection_changed()
        if (
            isinstance(tab, Browser)
            and tab.kind in ("Bookmarks", "Collages")
            and not (isinstance(tab, Bookmarks) and tab.pages_job.isActive())
            and not tab.listing
        ):
            tab.refresh()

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
    path = cache_path().with_suffix(".lock")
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
    lock, server = start_instance()
    icon = distribution("empremote").locate_file("empremote/EmpRemote.ico")
    app.setWindowIcon(QIcon(str(icon)))
    window = Window()

    def restore():
        server.nextPendingConnection().deleteLater()
        window.restore_from_tray()

    server.newConnection.connect(restore)
    window.show()
    result = app.exec()
    server.close()
    lock.unlock()
    sys.exit(result)
