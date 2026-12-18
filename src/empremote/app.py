import sys
from functools import partial
from importlib.metadata import distribution, version
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import qt_themes
from PySide6.QtCore import QEvent, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QActionGroup, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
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
from .details import index_detail
from .images import image
from .jobs import Job
from .settings import Settings
from .status import Status
from .torrents import DetailDock, Torrents, TorrentTab
from .updates import UpdateDialog


def button(layout, text, slot):
    control = QPushButton(text)
    control.clicked.connect(slot)
    layout.addWidget(control)
    return control


class Grid(QListWidget):
    def __init__(self, window):
        super().__init__()
        self.setViewMode(QListWidget.IconMode)
        self.setMovement(QListWidget.Static)
        self.setResizeMode(QListWidget.Adjust)
        self.setSelectionMode(QListWidget.ExtendedSelection)
        self.setWordWrap(True)
        self.setUniformItemSizes(True)
        self.setIconSize(QSize(208, 156))
        self.setGridSize(QSize(236, 270))
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.cache = window.cache
        self.loader = Job(self, window.activity, background=True)
        self.timer = QTimer(self, singleShot=True, interval=750)
        self.timer.timeout.connect(self.load_visible)
        self.verticalScrollBar().valueChanged.connect(lambda: self.timer.start())
        self.pending = {}
        self.numbers = set()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.timer.start()

    def populate(self, rows, append):
        if not append:
            self.clear()
            self.pending = {}
            self.numbers.clear()
        for row in rows:
            if row.number in self.numbers:
                continue
            self.numbers.add(row.number)
            item = QListWidgetItem(
                f"{row.size}    ↑ {row.seeds}    ↓ {row.peers}\n{row.title}", self
            )
            item.setToolTip(row.title)
            item.setSizeHint(QSize(228, 262))
            item.setData(Qt.UserRole, row)
            self.pending[self.row(item)] = row.cover
        self.timer.start()

    def load_visible(self):
        if self.isVisible() and not self.loader.isActive():
            visible = [
                i
                for i in range(self.count())
                if self.visualItemRect(self.item(i)).intersects(self.viewport().rect())
            ]
            remaining = [i for i in visible if i in self.pending]
            if remaining:
                index = remaining[0]
                number = self.item(index).data(Qt.UserRole).number
                url = self.pending.pop(index)
                self.loader.start(
                    "Visible covers",
                    partial(
                        image,
                        self.cache,
                        url,
                        number,
                        len(visible) - len(remaining),
                        len(visible),
                    ),
                    partial(self.display, self.pending, index),
                )

    def display(self, page, index, result):
        data, cached = result
        if page is self.pending:
            pixmap = QPixmap()
            pixmap.loadFromData(data)
            self.item(index).setIcon(QIcon(pixmap))
        if cached:
            self.load_visible()
        else:
            self.timer.start()


class Browser(QWidget):
    def __init__(self, window, kind):
        super().__init__()
        self.window = window
        self.kind = kind
        self.listing = None
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        toolbar = QWidget()
        toolbar.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(toolbar)
        if kind == "Search":
            self.field = QComboBox()
            self.field.addItem("Torrents", "searchtext")
            self.field.addItem("Tags", "taglist")
            row.addWidget(self.field)
            self.query = QLineEdit()
            row.addWidget(self.query, 1)
            self.query.returnPressed.connect(self.search)
            button(row, "Search", self.search)
        else:
            button(row, "Refresh", self.refresh)
        if kind != "Collages":
            self.download = button(row, "Download…", self.save)
        if kind == "Bookmarks":
            self.view = Grid(window)
            self.remove = button(row, "Remove selected", self.remove_selected)
            self.cleanup = QPushButton("Cleanup")
            row.addWidget(self.cleanup)
            self.menu = QMenu(self.cleanup)
            self.cleanup.setMenu(self.menu)
            self.cleanup.setEnabled(False)
        else:
            self.view = QTreeWidget(alternatingRowColors=True)
            if kind == "Search":
                self.view.setRootIsDecorated(False)
                self.view.setHeaderLabels(["Torrent", "Size", "Seeders", "Leechers"])
                self.view.setSelectionMode(QTreeWidget.ExtendedSelection)
                self.view.header().setStretchLastSection(False)
                self.view.header().setSectionResizeMode(0, QHeaderView.Stretch)
            else:
                self.view.setHeaderLabels(["Subscribed collages"])
        if kind != "Collages":
            self.view.itemSelectionChanged.connect(self.selection)
            self.selection()
        self.view.itemSelectionChanged.connect(window.selection_changed)
        self.view.currentItemChanged.connect(lambda: window.selection_changed())
        self.view.itemDoubleClicked.connect(self.open_item)
        layout.addWidget(self.view)
        row.addStretch()
        if kind == "Bookmarks":
            self.more = button(row, "Load more", self.load_more)
            self.all = button(row, "Load All", self.load_all)
            self.pages_job = Job(toolbar, window.activity)
            self.pages_job.finished.connect(lambda: window.connection.setEnabled(True))
            self.index_job = Job(self, window.activity, background=True)
            self.index_job.finished.connect(self.update_load_all)
        else:
            self.previous = button(row, "Previous", lambda: self.go(self.current - 1))
            self.number = QSpinBox(minimum=1, maximum=999999, prefix="Page ")
            self.number.lineEdit().returnPressed.connect(self.jump)
            row.addWidget(self.number)
            self.jump_button = button(row, "Go", self.jump)
            self.next = button(row, "Next", lambda: self.go(self.current + 1))
        self.reset()

    def reset(self):
        self.view.clear()
        self.listing = None
        if self.kind == "Bookmarks":
            if self.index_job.isActive():
                self.index_job.cancel_sequence()
            self.cleanup.setEnabled(False)
            self.more.setEnabled(False)
            self.all.setEnabled(False)
            self.view.numbers.clear()
            self.view.pending = {}
        else:
            self.previous.setEnabled(False)
            self.next.setEnabled(False)
            self.number.setEnabled(False)
            self.jump_button.setEnabled(False)

    def open_item(self, item, *args):
        if self.kind == "Collages" and not item.parent():
            return
        self.window.open_torrent(self.item_id(item))

    def item_id(self, item):
        if self.kind == "Bookmarks":
            return item.data(Qt.UserRole).number
        if self.kind == "Search":
            return item.data(0, Qt.UserRole).number
        return item.data(0, Qt.UserRole)

    def selection(self):
        selected = bool(self.view.selectedItems())
        self.download.setEnabled(selected)
        if self.kind == "Bookmarks":
            self.remove.setEnabled(selected)

    def selected(self):
        if self.kind == "Bookmarks":
            return [i.data(Qt.UserRole) for i in self.view.selectedItems()]
        return [i.data(0, Qt.UserRole) for i in self.view.selectedItems()]

    def save(self):
        folder = QFileDialog.getExistingDirectory(self, "Download torrents")
        if folder:
            self.window.job.start(
                "Download torrents",
                partial(
                    tracker.act,
                    self.listing,
                    self.selected(),
                    Path(folder),
                    cache=self.window.cache,
                ),
                lambda n: self.window.statusBar().showMessage(
                    f"Saved {n} to {folder}", 5000
                ),
            )

    def remove_selected(self):
        items = self.selected()
        if (
            QMessageBox.question(
                self,
                APP,
                f"Remove {len(items)} selected bookmarks?",
                defaultButton=QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.window.job.start(
                "Remove bookmarks",
                partial(tracker.act, self.listing, items, cache=self.window.cache),
                self.render,
            )

    def clean(self, label):
        target = label.removeprefix("Remove ").lower()
        if (
            QMessageBox.question(
                self,
                APP,
                f"Remove {target} bookmarks across all pages?",
                defaultButton=QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.window.job.start(
                label,
                partial(
                    tracker.act,
                    self.listing,
                    [],
                    cleanup=label,
                    cache=self.window.cache,
                ),
                self.render,
            )

    def search(self):
        self.request(
            tracker.search_url(
                self.window.site(), self.field.currentData(), self.query.text()
            )
        )

    def load_more(self):
        self.request(
            urljoin(self.listing.url, self.listing.pages["Next >"]), append=True
        )

    def update_load_all(self):
        self.all.setEnabled(
            self.listing is not None
            and not self.index_job.isActive()
            and (self.view.count() > 0 or "Next >" in self.listing.pages)
        )

    def load_all(self):
        if "Next >" not in self.listing.pages:
            self.start_index()
            return
        self.last_page = 0
        self.window.connection.setEnabled(False)
        self.pages_job.start(
            "Load all bookmarks",
            self.next_page(),
            self.start_index,
            advance=self.append_page,
        )

    def next_page(self):
        pages = self.listing.pages
        if "Last >>" in pages:
            self.last_page = int(
                dict(parse_qsl(urlsplit(pages["Last >>"]).query))["page"]
            )
        return partial(
            tracker.fetch_bookmark_page,
            urljoin(self.listing.url, pages["Next >"]),
            self.current,
            self.last_page,
            self.window.cache,
        )

    def append_page(self, listing):
        self.render(listing, append=True)
        more = "Next >" in listing.pages
        self.window.activity.update_task(
            self.pages_job,
            f"Loaded page {self.current} - {self.view.count():,} unique bookmarks",
            self.current,
            self.last_page if more else self.current,
        )
        if more:
            return self.next_page(), 1000

    def start_index(self, listing=None):
        if self.view.count():
            self.index_site = self.window.site()
            self.index_numbers = tuple(
                self.item_id(self.view.item(i)) for i in range(self.view.count())
            )
            self.index_position = 0
            self.all.setEnabled(False)
            self.index_job.start(
                "Index bookmark details",
                self.next_detail(),
                self.indexed,
                advance=self.advance_index,
            )

    def next_detail(self):
        return partial(
            index_detail,
            self.window.cache,
            self.index_site,
            self.index_numbers[self.index_position],
            self.index_position,
            len(self.index_numbers),
        )

    def advance_index(self, cached):
        self.index_position += 1
        if self.index_position < len(self.index_numbers):
            return self.next_detail(), 1 if cached else 1000

    def indexed(self, cached):
        if self.window.tabs.currentWidget() is self.window.torrents:
            self.window.torrents.refresh()

    def refresh(self):
        if self.listing and self.kind != "Bookmarks":
            self.request(self.listing.url)
        else:
            path = {"Bookmarks": tracker.BOOKMARKS, "Collages": tracker.COLLAGES}[
                self.kind
            ]
            self.request(self.window.site() + path)

    def jump(self):
        if self.listing and self.number.value() != self.current:
            self.go(self.number.value())

    def go(self, number):
        url = urlsplit(self.listing.url)
        params = dict(parse_qsl(url.query))
        params["page"] = number
        self.request(url._replace(query=urlencode(params)).geturl())

    def request(self, url, append=False):
        self.window.job.start(
            self.kind,
            partial(tracker.fetch, url, self.kind, cache=self.window.cache),
            partial(self.render, append=append),
        )

    def render(self, listing, append=False):
        self.listing = listing
        params = dict(parse_qsl(urlsplit(listing.url).query))
        self.current = int(params["page"]) if "page" in params else 1
        if self.kind != "Bookmarks":
            self.number.setEnabled(True)
            self.jump_button.setEnabled(True)
            if "Last >>" in listing.pages:
                last = dict(parse_qsl(urlsplit(listing.pages["Last >>"]).query))
                self.number.setMaximum(int(last["page"]))
            elif "Next >" not in listing.pages:
                self.number.setMaximum(self.current)
            else:
                self.number.setMaximum(self.current + 1)
            self.number.setValue(self.current)
            self.previous.setEnabled(self.current > 1)
            self.next.setEnabled("Next >" in listing.pages)
            self.view.clear()
        if self.kind == "Bookmarks":
            if not append and self.index_job.isActive():
                self.index_job.cancel_sequence()
            self.view.populate(listing.rows, append)
            self.more.setEnabled("Next >" in listing.pages)
            self.update_load_all()
            self.menu.clear()
            for label in listing.cleanup:
                self.menu.addAction(label, partial(self.clean, label))
            self.cleanup.setEnabled(bool(listing.cleanup))
        elif self.kind == "Collages":
            for title, torrents in listing.rows:
                group = QTreeWidgetItem(self.view, [title])
                for name, number in torrents:
                    item = QTreeWidgetItem(group, [name])
                    item.setData(0, Qt.UserRole, number)
        else:
            for row in listing.rows:
                item = QTreeWidgetItem(
                    self.view, [row.title, row.size, row.seeds, row.peers]
                )
                item.setData(0, Qt.UserRole, row)
        self.window.activity.write(
            f"[{self.kind}] Rendered {len(listing.rows)} rows on page {self.current}"
        )
        if not listing.rows:
            self.window.statusBar().showMessage("No results", 4000)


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
            self, self.settings.value("workerThreads", 1, type=int)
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
        for kind in ("Bookmarks", "Collages", "Search"):
            page = Browser(self, kind)
            self.pages.append(page)
            self.tabs.addTab(page, kind)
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
        self.job = Job(panel, self.activity)
        if self.settings.contains("geometry"):
            self.restoreGeometry(self.settings.value("geometry"))
            self.restoreState(self.settings.value("layout"))
            self.pages[2].field.setCurrentIndex(
                self.settings.value("searchMode", type=int)
            )
            self.pages[2].view.header().restoreState(
                self.settings.value("searchColumns")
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
        self.settings.setValue("searchColumns", self.pages[2].view.header().saveState())
        self.settings.setValue("tabOrder", [page.kind for page in self.tab_widgets()])
        self.settings.setValue("activeTab", self.tabs.currentWidget().kind)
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
            if isinstance(tab, TorrentTab):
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
        if isinstance(tab, TorrentTab):
            if tab.gallery.loader.isActive():
                tab.gallery.loader.finished.connect(tab.deleteLater)
            else:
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
            and not tab.listing
        ):
            tab.refresh()

    def sign_in(self):
        self.reset()
        self.job.start(
            "Sign in",
            partial(login, self.site()),
            lambda result: self.open_tab(self.tabs.currentIndex()),
        )


def main():
    if sys.platform == "win32":
        from ctypes import windll

        windll.shell32.SetCurrentProcessExplicitAppUserModelID("EmpRemote.Desktop")
    app = QApplication(sys.argv)
    icon = distribution("empremote").locate_file("empremote/EmpRemote.ico")
    app.setWindowIcon(QIcon(str(icon)))
    window = Window()
    window.show()
    sys.exit(app.exec())
