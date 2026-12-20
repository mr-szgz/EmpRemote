from collections import Counter, OrderedDict
from contextlib import ExitStack
from functools import partial
from pathlib import PurePosixPath

from PySide6.QtCore import (
    QAbstractTableModel,
    QBuffer,
    QEvent,
    QIODevice,
    QModelIndex,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QTableView,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .cache import HistorySnapshot
from .details import STATUS_LABELS, lookup, torrent_id
from .gallery import Gallery, resolve_links
from .images import cover_orientation, image
from .jobs import Job


class HistoryModel(QAbstractTableModel):
    columns = ("ID", "Torrent", ".torrent", "Grab", "Snatch", "Image", "Files", "Links")
    page_size = 128

    def __init__(self, tab):
        super().__init__(tab)
        self.tab = tab
        self.pages = OrderedDict()
        self.pending = OrderedDict()
        self.count = 0
        self.snapshot = None
        self.generation = 0
        self.column = -1
        self.descending = False
        self.future = None
        self.timer = QTimer(self, interval=20)
        self.timer.timeout.connect(self.poll)
        self.progress = QWidget(tab)
        progress_row = QHBoxLayout(self.progress)
        progress_row.setContentsMargins(0, 0, 0, 0)
        self.message = QLabel()
        progress_row.addWidget(self.message)
        bar = QProgressBar()
        bar.setRange(0, 0)
        bar.setFixedWidth(100)
        progress_row.addWidget(bar)
        self.progress.hide()
        self.delay = QTimer(self, singleShot=True, interval=500)
        self.delay.timeout.connect(self.progress.show)

    def stop_progress(self):
        self.delay.stop()
        self.progress.hide()

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else self.count

    def columnCount(self, parent=None):
        return len(self.columns)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.columns[section]

    def data(self, index, role):
        if role not in (Qt.DisplayRole, Qt.UserRole) or not index.isValid():
            return
        page, position = divmod(index.row(), self.page_size)
        if page not in self.pages:
            self.request(page)
            return
        self.pages.move_to_end(page)
        row = self.pages[page][position]
        if role == Qt.UserRole:
            return row[0]
        column = index.column()
        return STATUS_LABELS[row[column]] if 2 <= column <= 5 else row[column]

    def sort(self, column, order):
        self.column = column
        self.descending = order == Qt.DescendingOrder
        if self.snapshot is not None:
            self.tab.view.clearSelection()
            self.refresh(self.snapshot.site)

    def clear(self):
        self.beginResetModel()
        if self.snapshot is not None:
            self.tab.window.cache_pool.submit(self.scope.close)
        self.generation += 1
        self.snapshot = None
        self.count = 0
        self.pages.clear()
        self.pending.clear()
        self.stop_progress()
        self.endResetModel()

    def refresh(self, site):
        self.clear()
        self.scope = ExitStack()
        cursor = self.scope.enter_context(self.tab.window.cache.cursor())
        self.snapshot = HistorySnapshot(cursor, site)
        self.message.setText("Counting torrents (1 of 2)")
        self.delay.start()
        self.request(-1)

    def request(self, page):
        key = (self.generation, page)
        if self.future is not None and key == self.active:
            return
        self.pending[key] = None
        if len(self.pending) > 3:
            self.pending.popitem(last=False)
        if self.future is None:
            self.submit_request()

    def submit_request(self):
        self.active, _ = self.pending.popitem()
        _, page = self.active
        window = self.tab.window
        if page == -1:
            operation = self.snapshot.count
        else:
            operation = partial(
                self.snapshot.page,
                offset=page * self.page_size,
                limit=self.page_size,
                column=self.column,
                descending=self.descending,
            )
            if self.pages:
                first = page * self.page_size + 1
                last = min(first + self.page_size - 1, self.count)
                self.message.setText(
                    f"Loading torrents {first:,} to {last:,} of {self.count:,}"
                )
                self.delay.start()
        self.future = window.cache_pool.submit(operation)
        self.timer.start()

    def poll(self):
        if not self.future.done():
            return
        self.timer.stop()
        result = self.future.result()
        generation, page = self.active
        if generation == self.generation:
            if page == -1 and result:
                self.message.setText(
                    f"Loading first {min(result, self.page_size):,} of {result:,} torrents (2 of 2)"
                )
                self.beginInsertRows(QModelIndex(), 0, result - 1)
                self.count = result
                self.endInsertRows()
                self.request(0)
            elif page == -1:
                self.stop_progress()
            else:
                self.stop_progress()
                self.pages[page] = result
                if len(self.pages) > 3:
                    self.pages.popitem(last=False)
                start = page * self.page_size
                self.dataChanged.emit(
                    self.index(start, 0), self.index(start + len(result) - 1, 7)
                )
        self.future = None
        if self.pending:
            self.submit_request()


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
        self.view = QTableView(alternatingRowColors=True)
        self.view.verticalHeader().hide()
        self.view.setShowGrid(False)
        self.view.setSelectionBehavior(QTableView.SelectRows)
        self.view.setSelectionMode(QTableView.SingleSelection)
        self.view.setEditTriggers(QTableView.NoEditTriggers)
        self.model = HistoryModel(self)
        row.addWidget(self.model.progress)
        self.view.setModel(self.model)
        header = self.view.horizontalHeader()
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
        self.view.selectionModel().selectionChanged.connect(window.selection_changed)
        self.model.dataChanged.connect(self.loaded)
        self.view.doubleClicked.connect(self.open_row)
        layout.addWidget(self.view)

    def open(self):
        self.window.open_torrent(torrent_id(self.query.text()))
        self.query.clear()

    def loaded(self, first, last):
        if first.row() <= self.view.currentIndex().row() <= last.row():
            self.window.selection_changed()

    def open_row(self, index):
        number = index.data(Qt.UserRole)
        if number is not None:
            self.window.open_torrent(number)

    def refresh(self):
        self.model.refresh(self.window.site())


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
        refresh.clicked.connect(lambda: window.details.select(number, refresh=True))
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
        self.gallery.reset_images()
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
        extensions = self.add_value("Extensions", str(len(types)))
        for ext, count in types.most_common():
            item = QTreeWidgetItem(extensions, [ext, str(count)])
            item.setToolTip(1, str(count))
        self.restore_expansion(extensions)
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
            elif value or label == "Orientation":
                self.add_value(label, value)
        self.links = self.add_group("Links", "Link", data.links)
        self.images = None
        self.add_files(data.files)

    def reset_images(self):
        QToolTip.hideText()
        if self.images:
            self.takeTopLevelItem(self.indexOfTopLevelItem(self.images))
        self.images = None

    def show_image(self, url, pixmap):
        if self.images is None:
            self.images = self.add_group("Images", "Image", [url], before=self.links)
            item = self.images.child(0)
        else:
            count = str(self.images.childCount() + 1)
            self.images.setText(1, count)
            self.images.setToolTip(1, count)
            item = QTreeWidgetItem(self.images, [f"Image {count}", url])
            item.setToolTip(1, url)
        thumbnail = pixmap.scaled(
            self.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
        item.setIcon(1, QIcon(thumbnail))


class CoverPreview(QLabel):
    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.navigation = QWidget(self)
        self.navigation.setAutoFillBackground(True)
        row = QHBoxLayout(self.navigation)
        row.setContentsMargins(2, 2, 2, 2)
        self.previous = QToolButton(
            arrowType=Qt.LeftArrow, toolTip="Previous", accessibleName="Previous"
        )
        self.next = QToolButton(
            arrowType=Qt.RightArrow, toolTip="Next", accessibleName="Next"
        )
        self.position = QLabel()
        row.addWidget(self.previous)
        row.addWidget(self.position)
        row.addWidget(self.next)
        self.previous.clicked.connect(lambda: self.move_by(-1))
        self.next.clicked.connect(lambda: self.move_by(1))
        self.clear()

    def clear(self):
        super().clear()
        self.frames = []
        self.urls = set()
        self.index = 0
        self.navigation.hide()

    def set_primary(self, data):
        self.frames.insert(0, data)
        self.show_frame()

    def reset_linked(self):
        primary = self.frames[0] if len(self.frames) > len(self.urls) else None
        self.clear()
        if primary:
            self.set_primary(primary)

    def add_linked(self, url, data, *, has_cover):
        if url in self.urls:
            return
        self.urls.add(url)
        self.frames.append(data)
        if not has_cover and len(self.frames) == 1:
            self.show()
            self.show_frame()
        elif not self.pixmap().isNull():
            self.update_navigation()

    def show_frame(self):
        pixmap = QPixmap()
        pixmap.loadFromData(self.frames[self.index])
        self.setPixmap(pixmap)
        self.update_navigation()

    def update_navigation(self):
        self.position.setText(f"{self.index + 1} / {len(self.frames)}")
        self.navigation.setVisible(len(self.frames) > 1)
        self.navigation.adjustSize()
        self.place_navigation()

    def place_navigation(self):
        self.navigation.move(
            (self.width() - self.navigation.width()) // 2,
            self.height() - self.navigation.height(),
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_navigation()

    def move_by(self, step):
        self.index = (self.index + step) % len(self.frames)
        self.show_frame()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if len(self.frames) > 1 and not self.pixmap().isNull() and delta:
            self.move_by(1 if delta < 0 else -1)
            event.accept()
        else:
            super().wheelEvent(event)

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
        self.properties.itemClicked.connect(self.follow_related)
        window.related.changed.connect(self.update_related)
        window.bookmarks_changed.connect(self.update_bookmark)
        window.cache.statuses_changed.connect(self.update_statuses)
        self.preview_job = None
        self.previews_started = False
        self.content.addWidget(self.properties)
        self.content.setSizes([240, 380])
        self.content.hide()
        self.visibilityChanged.connect(self.load_cover)
        self.visibilityChanged.connect(self.load_previews)

    def follow_related(self, item, column):
        number = item.data(1, Qt.UserRole)
        if number is not None:
            self.window.jump_related(number)

    def update_related(self):
        if self.data is None:
            return
        related = self.window.related
        numbers = sorted(related.matches(self.number))
        tree = self.properties
        labels = [related.records[n][2] for n in numbers]
        if self.related_rows == (numbers, labels):
            return
        self.related_rows = numbers, labels
        for group in tree.findItems("Related Torrents", Qt.MatchExactly):
            tree.takeTopLevelItem(tree.indexOfTopLevelItem(group))
        group = tree.add_group(
            "Related Torrents",
            "Torrent",
            labels,
            before=tree.links,
        )
        for index, number in enumerate(numbers):
            item = group.child(index)
            item.setData(1, Qt.UserRole, number)
            item.setForeground(1, tree.palette().link())
            font = item.font(1)
            font.setUnderline(True)
            item.setFont(1, font)

    def select(self, number, *, refresh=False):
        self.refresh_requested = refresh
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
                    refresh=self.refresh_requested,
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
        data.properties["Bookmarked"] = STATUS_LABELS[
            self.window.is_bookmarked(data.number)
        ]
        if data.cover:
            data.properties["Orientation"] = ""
        self.properties.populate(data, show_title=not in_tab)
        self.related_rows = None
        self.update_related()
        self.cover.setVisible(bool(data.cover))
        self.content.show()
        self.load_cover()
        self.load_previews()

    def update_statuses(self, site, statuses):
        if (
            site != self.window.site()
            or self.number not in statuses
            or self.data is None
        ):
            return
        snatched, grabbed = statuses[self.number]
        if snatched is not None:
            self.update_property("Snatched", snatched)
        if grabbed is not None:
            self.update_property("Grabbed", grabbed)

    def update_bookmark(self):
        if self.data is None:
            return
        self.update_property("Bookmarked", self.window.is_bookmarked(self.data.number))

    def update_property(self, label, status):
        self.set_property_value(label, STATUS_LABELS[status])

    def set_property_value(self, label, value):
        self.data.properties[label] = value
        item = self.properties.findItems(label, Qt.MatchExactly)[0]
        item.setText(1, value)
        item.setToolTip(1, value)

    def load_previews(self):
        if not self.data or not self.data.links or self.previews_started:
            return
        if not self.isVisible() and not isinstance(
            self.window.tabs.currentWidget(), TorrentTab
        ):
            return
        self.previews_started = True
        self.scan_links(rescan=False)

    def stop_previews(self):
        if self.preview_job and self.preview_job.isActive():
            self.preview_job.cancel_sequence()
        self.preview_job = None

    def start_previews(self, name, operation, receive, *, advance=None):
        activity = self.window.activity
        job = Job(self, activity, background=True, pool=activity.linked_pool)
        self.preview_job = job
        job.finished.connect(job.deleteLater)
        job.finished.connect(partial(self.preview_finished, job))
        job.start(name, operation, receive, advance=advance)

    def preview_finished(self, job):
        if self.preview_job is job:
            self.preview_job = None

    def scan_links(self, *, rescan=True):
        self.stop_previews()
        self.start_previews(
            f"Scan links for {self.number}",
            partial(resolve_links, self.window.cache, self.data.links, rescan=rescan),
            partial(self.scanned, self.generation),
        )

    def scanned(self, generation, result):
        if generation != self.generation:
            return
        urls, skipped = result
        self.show_previews([url for url in urls if url != self.data.cover])
        if not urls and not skipped:
            self.window.statusBar().showMessage("No supported images", 4000)

    def show_previews(self, urls):
        self.properties.reset_images()
        self.cover.reset_linked()
        self.cover.setVisible(bool(self.data.cover))
        current = self.window.tabs.currentWidget()
        if isinstance(current, TorrentTab):
            current.gallery.reset_images()
        if not urls:
            return
        generation = self.generation
        cached = self.window.cache.cached_images(urls)
        urls = sorted(urls, key=lambda url: url not in cached)
        index = -1

        def operation():
            nonlocal index
            index += 1
            return partial(
                image,
                self.window.cache,
                urls[index],
                self.number,
                index,
                len(urls),
                linked=True,
            )

        def advance(result):
            if generation != self.generation:
                return
            if result is not None:
                pixmap = QPixmap()
                pixmap.loadFromData(result[0])
                self.properties.show_image(urls[index], pixmap)
                self.cover.add_linked(
                    urls[index], result[0], has_cover=bool(self.data.cover)
                )
                if isinstance(current, TorrentTab):
                    current.gallery.display(urls[index], pixmap)
            if index + 1 < len(urls):
                return operation(), 0

        self.start_previews(
            "Torrent previews",
            operation(),
            None,
            advance=advance,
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
        self.cover.set_primary(data)
        self.set_property_value("Orientation", cover_orientation(self.cover.pixmap()))
        self.window.detail_cover_loaded.emit(
            self.number, (self.data.cover, self.cover.pixmap().size())
        )
