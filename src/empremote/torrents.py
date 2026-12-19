from collections import Counter
from functools import partial
from pathlib import PurePosixPath

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QPainter, QPixmap, QShortcut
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
    QToolTip,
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
        self.view.setHeaderLabels(
            ["ID", "Torrent", ".torrent", "Grab", "Snatch", "Image", "Files", "Links"]
        )
        header = self.view.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.setSectionsMovable(True)
        header.setFirstSectionMovable(True)
        header.resizeSection(1, 420)
        header.setSortIndicator(-1, Qt.AscendingOrder)
        if window.settings.contains("torrentsHeader"):
            header.restoreState(window.settings.value("torrentsHeader"))
        if not header.sectionsMoved():
            header.moveSection(6, 3)
            header.moveSection(7, 4)
        self.view.setSortingEnabled(True)
        self.view.itemSelectionChanged.connect(window.selection_changed)
        self.view.itemDoubleClicked.connect(
            lambda item, col: window.open_torrent(item.data(0, Qt.UserRole))
        )
        layout.addWidget(self.view)

    def open(self):
        self.window.open_torrent(torrent_id(self.query.text()))
        self.query.clear()

    def refresh(self):
        self.view.setSortingEnabled(False)
        self.view.clear()
        labels = {True: "Yes", False: "No", None: "Unknown"}
        for number, title, *flags, files, links in self.window.cache.history(
            self.window.site()
        ):
            item = QTreeWidgetItem(
                self.view, ["", title, *(labels[flag] for flag in flags)]
            )
            item.setData(0, Qt.DisplayRole, number)
            item.setData(0, Qt.UserRole, number)
            item.setData(6, Qt.DisplayRole, files)
            item.setData(7, Qt.DisplayRole, links)
        self.view.setSortingEnabled(True)


class TorrentTab(QWidget):
    def __init__(self, window, number):
        super().__init__()
        self.number = number
        self.kind = str(number)
        self.window = window
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.title = QLabel(wordWrap=True, textFormat=Qt.PlainText)
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        row.addWidget(self.title, 1)
        self.scan = QPushButton("Scan links")
        self.scan.setEnabled(False)
        self.scan.clicked.connect(window.details.scan_links)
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

    def render(self, data):
        self.scan.setEnabled(bool(data.links))
        self.gallery.populate([])
        self.title.setText(data.title)
        self.body.setMarkdown(data.description)
        self.body.setVisible(bool(data.description))
        self.files.clear()
        for name, size in data.files:
            item = QTreeWidgetItem(self.files, [name, size])
            item.setToolTip(0, name)
        self.files.setVisible(bool(data.files))


class PropertyList(QTreeWidget):
    def __init__(self, cache, settings):
        super().__init__(alternatingRowColors=True)
        self.cache = cache
        self.settings = settings
        self.itemExpanded.connect(self.save_expansion)
        self.itemCollapsed.connect(self.save_expansion)
        self.setIconSize(QSize(80, 60))
        self.setHeaderLabels(["Property", "Value"])
        self.header().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.setIndentation(14)
        self.setTextElideMode(Qt.ElideMiddle)
        self.setVerticalScrollMode(QTreeWidget.ScrollPerPixel)
        copy = QShortcut(QKeySequence.Copy, self)
        copy.setContext(Qt.WidgetShortcut)
        copy.activated.connect(self.copy_value)

    def viewportEvent(self, event):
        if event.type() == QEvent.ToolTip:
            item = self.itemAt(event.pos())
            if item and not item.icon(1).isNull():
                pixmap = QPixmap()
                pixmap.loadFromData(self.cache.thumbnail(item.text(1)))
                preview = pixmap.scaled(
                    self.screen().availableGeometry().size() * 0.6,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
                buffer = QBuffer()
                buffer.open(QIODevice.WriteOnly)
                preview.save(buffer, "PNG")
                encoded = bytes(buffer.data().toBase64()).decode("ascii")
                QToolTip.showText(
                    event.globalPos(),
                    f'<img src="data:image/png;base64,{encoded}">',
                    self.viewport(),
                    self.visualItemRect(item),
                )
                return True
        return super().viewportEvent(event)

    def copy_value(self):
        for item in self.selectedItems():
            QApplication.clipboard().setText(item.toolTip(1))

    def add_value(self, label, value):
        item = QTreeWidgetItem(self, [label, value])
        item.setToolTip(1, value)
        return item

    def save_expansion(self, item):
        if item.parent() is None:
            self.settings.setValue(
                f"properties/{item.text(0)}/expanded", item.isExpanded()
            )

    def restore_expansion(self, group):
        label = group.text(0)
        expanded = self.settings.value(
            f"properties/{label}/expanded",
            label not in {"Tags", "Files", "Extensions"},
            type=bool,
        )
        group.setExpanded(expanded)

    def add_group(self, label, singular, values, *, before=None):
        if not values:
            return
        group = QTreeWidgetItem([label, str(len(values))])
        group.setToolTip(1, str(len(values)))
        if before is None:
            self.addTopLevelItem(group)
        else:
            self.insertTopLevelItem(self.indexOfTopLevelItem(before), group)
        for index, value in enumerate(values, 1):
            item = QTreeWidgetItem(group, [f"{singular} {index}", value])
            item.setToolTip(1, value)
        self.restore_expansion(group)
        return group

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
        self.add_group(
            "Extensions",
            "Extension",
            [f"{ext} × {count}" for ext, count in types.most_common()],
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
        self.restore_expansion(group)

    def populate(self, data, *, show_title):
        self.clear()
        if show_title:
            self.add_value("Title", data.title)
        for label, value in data.properties.items():
            if isinstance(value, list):
                self.add_group(label, label.removesuffix("s"), value)
            elif value:
                self.add_value(label, value)
        self.links = self.add_group("Links", "Link", data.links)
        self.images = None
        self.add_files(data.files)

    def add_images(self, urls):
        QToolTip.hideText()
        if self.images:
            self.takeTopLevelItem(self.indexOfTopLevelItem(self.images))
        self.images = self.add_group("Images", "Image", urls, before=self.links)

    def show_image(self, index, pixmap):
        thumbnail = pixmap.scaled(
            self.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        self.images.child(index).setIcon(1, QIcon(thumbnail))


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
        self.properties = PropertyList(window.cache, window.settings)
        self.preview_job = None
        self.previews_started = False
        self.content.addWidget(self.properties)
        self.content.setSizes([240, 380])
        self.content.hide()
        self.visibilityChanged.connect(self.load_cover)
        self.visibilityChanged.connect(self.load_previews)

    def select(self, number):
        self.stop_previews()
        self.previews_started = False
        current = self.window.tabs.currentWidget()
        if isinstance(current, TorrentTab):
            current.scan.setEnabled(False)
        QToolTip.hideText()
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
        if data is None:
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
        self.load_previews()

    def load_previews(self):
        if not self.data or not self.data.links or self.previews_started:
            return
        if not self.isVisible() and not isinstance(
            self.window.tabs.currentWidget(), TorrentTab
        ):
            return
        self.previews_started = True
        urls = self.window.cache.previews(self.data.links)
        if urls is None:
            self.scan_links()
        else:
            self.show_previews(urls)

    def stop_previews(self):
        if self.preview_job and self.preview_job.isActive():
            self.preview_job.cancel_sequence()
        self.preview_job = None

    def start_previews(self, name, operation, receive, *, advance=None, pool=None):
        job = Job(self, self.window.activity, background=True, pool=pool)
        self.preview_job = job
        job.finished.connect(job.deleteLater)
        job.finished.connect(partial(self.preview_finished, job))
        job.start(name, operation, receive, advance=advance)

    def preview_finished(self, job):
        if self.preview_job is job:
            self.preview_job = None

    def scan_links(self):
        self.stop_previews()
        self.start_previews(
            f"Scan links for {self.number}",
            partial(scan_links, self.data.links),
            self.scanned,
        )

    def scanned(self, result):
        urls, skipped = result
        if not skipped:
            self.window.cache.store_previews(self.data.links, urls)
        self.show_previews(urls)
        if not urls and not skipped:
            self.window.statusBar().showMessage("No supported images", 4000)

    def show_previews(self, urls):
        self.properties.add_images(urls)
        current = self.window.tabs.currentWidget()
        if isinstance(current, TorrentTab):
            current.gallery.populate(urls)
        if not urls:
            return
        self.window.background_images.refresh()
        pending = dict(enumerate(urls))
        index = 0

        def operation():
            nonlocal index
            index = next(iter(pending))
            if isinstance(current, TorrentTab) and current.gallery.isVisible():
                gallery = current.gallery
                for row in pending:
                    if gallery.visualItemRect(gallery.item(row)).intersects(
                        gallery.viewport().rect()
                    ):
                        index = row
                        break
            done = len(urls) - len(pending)
            url = pending.pop(index)
            return partial(image, self.window.cache, url, self.number, done, len(urls))

        def advance(result):
            if result is not None:
                pixmap = QPixmap()
                pixmap.loadFromData(result[0])
                self.properties.show_image(index, pixmap)
                if isinstance(current, TorrentTab):
                    current.gallery.display(index, pixmap)
            if pending:
                return operation(), 0

        self.start_previews(
            "Torrent previews",
            operation(),
            None,
            advance=advance,
            pool=self.window.activity.image_pool,
        )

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
        if result is None:
            return
        data, _ = result
        pixmap = QPixmap()
        pixmap.loadFromData(data)
        self.cover.setPixmap(pixmap)
