from collections import Counter
from functools import partial
from pathlib import PurePosixPath

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QTextBrowser,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .details import lookup, torrent_id
from .gallery import Gallery, scan_links
from .images import image
from .jobs import Job


class Torrents(QWidget):
    kind = "Torrents"

    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.query = QLineEdit(placeholderText="Torrent ID or URL")
        row.addWidget(self.query)
        button = QPushButton("Open")
        button.clicked.connect(self.open)
        self.query.returnPressed.connect(self.open)
        row.addWidget(button)
        self.view = QTreeWidget(rootIsDecorated=False, alternatingRowColors=True)
        self.view.setHeaderLabels(["ID", "Torrent"])
        self.view.itemSelectionChanged.connect(window.selection_changed)
        self.view.itemDoubleClicked.connect(
            lambda item, col: window.open_torrent(item.data(0, Qt.UserRole))
        )
        layout.addWidget(self.view)

    def open(self):
        self.window.open_torrent(torrent_id(self.query.text()))
        self.query.clear()

    def refresh(self):
        self.view.clear()
        for number, title in self.window.cache.history(self.window.site()):
            item = QTreeWidgetItem(self.view, [str(number), title])
            item.setData(0, Qt.UserRole, number)


class TorrentTab(QWidget):
    def __init__(self, window, number):
        super().__init__()
        self.number = number
        self.kind = str(number)
        self.window = window
        self.links = []
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.title = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.title, 1)
        self.scan = QPushButton("Scan links")
        self.scan.setEnabled(False)
        self.scan.clicked.connect(self.scan_links)
        row.addWidget(self.scan)
        refresh = QPushButton("Refresh")
        refresh.clicked.connect(lambda: window.details.select(number))
        row.addWidget(refresh)
        content = QSplitter(Qt.Vertical)
        layout.addWidget(content)
        self.body = QTextBrowser(openLinks=False)
        content.addWidget(self.body)
        self.gallery = Gallery(window, number)
        content.addWidget(self.gallery)
        self.files = QTreeWidget(rootIsDecorated=False, alternatingRowColors=True)
        self.files.setHeaderLabels(["File", "Size"])
        self.files.setTextElideMode(Qt.ElideMiddle)
        self.files.header().setStretchLastSection(False)
        self.files.header().setSectionResizeMode(0, QHeaderView.Stretch)
        content.addWidget(self.files)

    def scan_links(self):
        links = tuple(self.links)
        self.window.job.start(
            f"Scan links for {self.number}",
            partial(scan_links, links),
            partial(self.scanned, links),
        )

    def scanned(self, links, urls):
        self.window.cache.store_previews(links, urls)
        if links != tuple(self.links):
            return
        self.gallery.populate(urls)
        if not urls:
            self.window.statusBar().showMessage("No supported images", 4000)

    def render(self, data):
        self.scan.setEnabled(bool(data.links))
        if self.links != data.links:
            self.links = data.links
            self.gallery.populate(self.window.cache.previews(self.links))
        self.title.setText(data.title)
        self.body.setMarkdown(data.description)
        self.body.setVisible(bool(data.description))
        self.files.clear()
        for name, size in data.files:
            item = QTreeWidgetItem(self.files, [name, size])
            item.setToolTip(0, name)
        self.files.setVisible(bool(data.files))


class PropertyList(QTreeWidget):
    def __init__(self):
        super().__init__(alternatingRowColors=True, uniformRowHeights=True)
        self.setHeaderLabels(["Property", "Value"])
        self.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.setIndentation(14)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setVerticalScrollMode(QTreeWidget.ScrollPerPixel)
        copy = QShortcut(QKeySequence.Copy, self)
        copy.setContext(Qt.WidgetShortcut)
        copy.activated.connect(self.copy_value)

    def copy_value(self):
        for item in self.selectedItems():
            QApplication.clipboard().setText(item.toolTip(1))

    def add_value(self, label, value):
        item = QTreeWidgetItem(self, [label, value])
        item.setToolTip(1, value)
        return item

    def add_group(self, label, singular, values):
        if not values:
            return
        group = self.add_value(label, str(len(values)))
        for index, value in enumerate(values, 1):
            item = QTreeWidgetItem(group, [f"{singular} {index}", value])
            item.setToolTip(1, value)
        group.setExpanded(True)

    def add_files(self, files):
        paths = [
            (PurePosixPath(name.replace("\\", "/")), size)
            for name, size in files
            if (name, size) != ("File Name", "Size")
        ]
        if not paths:
            return
        types = Counter(
            path.suffix[1:].upper() if path.suffix else "No extension"
            for path, _ in paths
        )
        self.add_value(
            "Extensions",
            ", ".join(f"{ext} × {count}" for ext, count in types.most_common()),
        )
        group = self.add_value("Files", str(len(paths)))
        folders = {}
        counts = Counter()
        for index, (path, size) in enumerate(paths, 1):
            parent = group
            for folder in reversed(path.parents[:-1]):
                if folder not in folders:
                    folders[folder] = QTreeWidgetItem(parent, ["Folder"])
                counts[folder] += 1
                parent = folders[folder]
            item = QTreeWidgetItem(parent, [f"File {index}", f"{path.name}  ({size})"])
            item.setToolTip(1, f"{path}  ({size})")
        for folder, item in folders.items():
            item.setText(1, f"{folder.name}/  ({counts[folder]})")
            item.setToolTip(1, f"{folder}/")
        group.setExpanded(True)

    def populate(self, data, *, show_title):
        self.clear()
        if show_title:
            self.add_value("Title", data.title)
        for label, value in data.properties.items():
            if isinstance(value, list):
                self.add_group(label, label.removesuffix("s"), value)
            elif value:
                self.add_value(label, value)
        self.add_group("Links", "Link", data.links)
        self.add_files(data.files)


class CoverPreview(QLabel):
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)

    def paintEvent(self, event):
        pixmap = self.pixmap()
        area = self.contentsRect()
        size = pixmap.size().scaled(area.size(), Qt.KeepAspectRatio)
        target = QStyle.alignedRect(self.layoutDirection(), Qt.AlignCenter, size, area)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(target, pixmap)


class DetailDock(QDockWidget):
    def __init__(self, window):
        super().__init__("Torrent Details", window)
        self.setObjectName("torrentDetails")
        self.window = window
        self.job = Job(self, window.activity, background=True)
        self.loader = Job(self, window.activity, background=True)
        self.delay = QTimer(self, interval=500, singleShot=True)
        self.delay.timeout.connect(self.fetch)
        window.activity.stop_requested.connect(self.delay.stop)
        self.number = None
        self.data = None
        self.generation = 0
        self.content = QSplitter(Qt.Vertical)
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.content)
        self.setWidget(panel)
        self.cover = CoverPreview()
        self.content.addWidget(self.cover)
        self.properties = PropertyList()
        self.content.addWidget(self.properties)
        self.content.setSizes([240, 380])
        self.content.hide()
        self.visibilityChanged.connect(self.load_cover)

    def select(self, number):
        self.delay.stop()
        self.generation += 1
        self.number = number
        self.data = None
        self.cover.clear()
        self.properties.clear()
        self.content.hide()
        if number is not None:
            self.delay.start()

    def fetch(self):
        if self.number is not None and not self.job.isActive():
            self.job.start(
                f"Torrent {self.number}",
                partial(
                    lookup,
                    self.window.cache,
                    self.window.site(),
                    self.number,
                ),
                partial(self.receive, self.generation),
            )

    def receive(self, generation, data):
        if generation != self.generation:
            self.delay.start()
            return
        self.data = data
        current = self.window.tabs.currentWidget()
        in_tab = isinstance(current, TorrentTab)
        if in_tab:
            current.render(data)
            self.window.tabs.setTabToolTip(
                self.window.tabs.indexOf(current), data.title
            )
        self.properties.populate(data, show_title=not in_tab)
        self.cover.setVisible(bool(data.cover))
        self.content.show()
        self.load_cover()

    def load_cover(self):
        if (
            self.data
            and self.data.cover
            and self.isVisible()
            and not self.loader.isActive()
            and self.cover.pixmap().isNull()
        ):
            self.window.background_images.refresh()
            self.loader.start(
                "Torrent cover",
                partial(image, self.window.cache, self.data.cover, self.number, 0, 1),
                partial(self.display, self.generation),
            )

    def display(self, generation, result):
        if generation != self.generation:
            self.load_cover()
            return
        data, _ = result
        pixmap = QPixmap()
        pixmap.loadFromData(data)
        self.cover.setPixmap(pixmap)
