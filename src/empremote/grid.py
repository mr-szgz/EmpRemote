from functools import partial
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from . import tracker
from .details import index_detail
from .images import image
from .jobs import Job
from .tags import Tags


def button(layout, text, slot):
    control = QPushButton(text)
    control.clicked.connect(slot)
    layout.addWidget(control)
    return control


class CoverDelegate(QStyledItemDelegate):
    width = 208
    masonry = False

    def sizeHint(self, option, index):
        icon = index.data(Qt.DecorationRole)
        if self.masonry and icon:
            size = icon.availableSizes()[0]
            return QSize(self.width, round(self.width * size.height() / size.width()))
        return QSize(self.width, self.width * 3 // 4)

    def paint(self, painter, option, index):
        rect = option.rect
        selected = option.state & QStyle.State_Selected
        painter.fillRect(
            rect,
            option.palette.highlight() if selected else option.palette.alternateBase(),
        )
        icon = index.data(Qt.DecorationRole)
        if icon:
            area = rect.adjusted(3, 3, -3, -3) if selected else rect
            pixmap = icon.pixmap(icon.availableSizes()[0])
            size = pixmap.size().scaled(area.size(), Qt.KeepAspectRatio)
            target = QStyle.alignedRect(option.direction, Qt.AlignCenter, size, area)
            painter.save()
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(target, pixmap)
            painter.restore()


class Grid(QListWidget):
    def __init__(self, window):
        super().__init__()
        self.setViewMode(QListWidget.IconMode)
        self.setMovement(QListWidget.Free)
        self.setDragDropMode(QListWidget.NoDragDrop)
        self.setResizeMode(QListWidget.Adjust)
        self.setSelectionMode(QListWidget.ExtendedSelection)
        self.covers = CoverDelegate(self)
        self.setItemDelegate(self.covers)
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.cache = window.cache
        self.loader = Job(self, window.activity, background=True)
        self.timer = QTimer(self, singleShot=True, interval=180)
        self.timer.timeout.connect(self.load_visible)
        self.verticalScrollBar().valueChanged.connect(lambda: self.timer.start())
        self.pending = {}
        self.numbers = {}

    def set_layout(self, mode):
        self.covers.masonry = mode == "Masonry"
        self.doItemsLayout()
        self.timer.start()

    def doItemsLayout(self):
        gap = 6
        width = self.viewport().width()
        columns = max(1, round((width + gap) / (208 + gap)))
        self.covers.width = (width + gap) // columns - gap
        super().doItemsLayout()
        heights = [0] * columns
        for row in range(self.count()):
            if self.isRowHidden(row):
                continue
            index = self.model().index(row, 0)
            column = heights.index(min(heights))
            x = column * (self.covers.width + gap)
            self.setPositionForIndex(QPoint(x, heights[column]), index)
            heights[column] += self.rectForIndex(index).height() + gap
        self.resizeContents(width, max(0, max(heights) - gap))
        self.updateGeometries()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.timer.isActive():
            self.timer.start()

    def clear_rows(self):
        self.clear()
        self.pending = {}
        self.numbers.clear()
        self.timer.stop()

    def populate(self, rows, *, prepend=False):
        added = []
        for row in rows:
            if row.number in self.numbers:
                continue
            item = QListWidgetItem()
            item.setData(Qt.AccessibleTextRole, row.title)
            item.setData(Qt.UserRole, row)
            if prepend:
                self.insertItem(len(added), item)
            else:
                self.addItem(item)
            added.append(row.number)
            self.numbers[row.number] = item
            if row.cover:
                self.pending[row.number] = row.cover
        self.timer.start()
        return added

    def load_visible(self):
        if self.loader.isActive():
            self.timer.start()
            return
        if not self.isVisible() or not self.pending:
            return
        rect = self.viewport().rect()
        visible = {
            number: url
            for number, url in self.pending.items()
            if self.in_view(number, rect)
        }
        if not visible:
            return
        cached = self.cache.thumbnails(visible.values())
        self.visible_queue = []
        for number, url in visible.items():
            if url in cached:
                self.set_cover(number, cached[url])
                del self.pending[number]
            else:
                self.visible_queue.append(number)
        self.visible_total = len(self.visible_queue)
        self.load_next_cover()

    def in_view(self, number, rect):
        item = self.numbers[number]
        return not item.isHidden() and self.visualItemRect(item).intersects(rect)

    def set_cover(self, number, data):
        pixmap = QPixmap()
        pixmap.loadFromData(data)
        self.numbers[number].setIcon(QIcon(pixmap))
        if self.covers.masonry:
            self.scheduleDelayedItemsLayout()
            self.timer.start()

    def load_next_cover(self):
        if not self.visible_queue or not self.isVisible():
            return
        number = self.visible_queue.pop()
        if not self.in_view(number, self.viewport().rect()):
            self.timer.start()
            return
        self.loader.start(
            "Visible covers",
            partial(
                image,
                self.cache,
                self.pending.pop(number),
                number,
                self.visible_total - len(self.visible_queue) - 1,
                self.visible_total,
            ),
            partial(self.display, self.pending, number),
        )

    def display(self, page, number, result):
        if page is self.pending:
            self.set_cover(number, result[0])
            self.load_next_cover()
        else:
            self.timer.start()


class Browser(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.listing = None
        self.toolbar = QWidget()
        self.row = QHBoxLayout(self.toolbar)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.body = QVBoxLayout(self)
        self.body.addWidget(self.toolbar)

    def connect_view(self):
        self.view.itemSelectionChanged.connect(self.window.selection_changed)
        self.view.currentItemChanged.connect(lambda: self.window.selection_changed())
        self.view.itemDoubleClicked.connect(self.open_item)

    def add_navigation(self):
        row = self.row
        row.addStretch()
        self.previous = button(row, "Previous", lambda: self.go(self.current - 1))
        self.number = QSpinBox(minimum=1, maximum=999999, prefix="Page ")
        self.number.lineEdit().returnPressed.connect(self.jump)
        row.addWidget(self.number)
        self.jump_button = button(row, "Go", self.jump)
        self.next = button(row, "Next", lambda: self.go(self.current + 1))
        self.reset_navigation()

    def reset_navigation(self):
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        self.number.setEnabled(False)
        self.jump_button.setEnabled(False)

    def update_navigation(self, listing):
        params = dict(parse_qsl(urlsplit(listing.url).query))
        self.current = int(params["page"]) if "page" in params else 1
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

    def jump(self):
        if self.listing and self.number.value() != self.current:
            self.go(self.number.value())

    def go(self, number):
        url = urlsplit(self.listing.url)
        params = dict(parse_qsl(url.query))
        params["page"] = number
        self.request(url._replace(query=urlencode(params)).geturl())

    def request(self, url):
        self.window.job.start(
            self.kind,
            partial(tracker.fetch, url, self.kind),
            self.render,
        )

    def render(self, listing):
        self.reset()
        self.listing = listing
        self.show_rows(listing)
        if not listing.rows:
            self.window.statusBar().showMessage("No results", 4000)


class TorrentGrid(Browser):
    index_title = "Index torrent details"

    def __init__(self, window):
        super().__init__(window)
        self.view = Grid(window)
        self.connect_view()
        self.layout_mode = QComboBox()
        self.layout_mode.addItems(["Grid", "Masonry"])
        self.layout_mode.currentTextChanged.connect(self.view.set_layout)
        self.row.addWidget(self.layout_mode)
        self.favourites = QMenu(self.view)
        for label, action in (
            ("Add to Favourites", "add"),
            ("Remove from Favourites", "remove"),
        ):
            self.favourites.addAction(label, partial(self.change_favourites, action))
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.show_favourites)
        self.view.itemSelectionChanged.connect(self.selection)
        self.tags = Tags()
        self.tags.changed.connect(self.filter_rows)
        self.title_filter = QLineEdit(
            placeholderText="Filter by torrent title…", clearButtonEnabled=True
        )
        self.title_query = ""
        self.title_filter.textChanged.connect(self.filter_titles)
        results = QWidget()
        layout = QVBoxLayout(results)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.title_filter)
        layout.addWidget(self.view, 1)
        splitter = QSplitter()
        splitter.addWidget(results)
        splitter.addWidget(self.tags)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([800, 265])
        self.body.addWidget(splitter, 1)
        self.footer = QHBoxLayout()
        self.body.addLayout(self.footer)
        self.download = button(self.footer, "Download…", self.save)
        self.download.setEnabled(False)
        self.footer.addStretch()
        self.index_job = Job(self, window.activity, background=True)
        self.index_timer = QTimer(self, singleShot=True, interval=250)
        self.index_timer.timeout.connect(self.start_index)
        self.index_job.finished.connect(self.index_finished)
        self.index_numbers = []
        self.index_position = 0

    def reset(self):
        self.index_timer.stop()
        self.index_numbers = []
        self.index_position = 0
        if self.index_job.isActive():
            self.index_job.cancel_sequence()
        self.view.clear_rows()
        self.title_filter.clear()
        self.tags.reset()
        self.listing = None

    def showEvent(self, event):
        super().showEvent(event)
        self.index_timer.start()

    def show_rows(self, listing):
        self.add_rows(listing.rows)

    def add_rows(self, rows, *, prepend=False, index_missing=True):
        added = self.view.populate(rows, prepend=prepend)
        if not added:
            return
        cached = self.window.cache.grid_details(self.window.site(), added)
        self.apply_details(cached)
        if index_missing:
            self.index_numbers.extend(n for n in added if n not in self.tags.indexed)
        if self.title_query or self.tags.included or self.tags.excluded:
            for number in added:
                self.filter_item(number)
        if self.isVisible():
            self.index_timer.start()

    def filter_titles(self, text):
        self.title_query = text.strip().casefold()
        self.filter_rows()

    def filter_item(self, number):
        item = self.view.numbers[number]
        hidden = not self.tags.matches(number)
        if self.title_query:
            hidden = (
                hidden
                or self.title_query not in item.data(Qt.UserRole).title.casefold()
            )
        if hidden and item.isSelected():
            item.setSelected(False)
        item.setHidden(hidden)

    def filter_rows(self):
        for number in self.view.numbers:
            self.filter_item(number)
        self.view.timer.start()

    def open_item(self, item):
        self.window.open_torrent(self.item_id(item))

    def item_id(self, item):
        return item.data(Qt.UserRole).number

    def selection(self):
        self.download.setEnabled(bool(self.view.selectedItems()))

    def selected(self):
        return [item.data(Qt.UserRole) for item in self.view.selectedItems()]

    def show_favourites(self, position):
        item = self.view.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            self.view.clearSelection()
            self.view.setCurrentItem(item)
            item.setSelected(True)
        self.favourites.popup(self.view.viewport().mapToGlobal(position))

    def change_favourites(self, action):
        self.window.job.start(
            "Update favourites",
            partial(
                tracker.change_favourites,
                self.window.site(),
                self.selected(),
                action,
                self.window.cache,
            ),
            self.window.pages[0].scanned,
        )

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

    def start_index(self):
        if (
            self.index_position < len(self.index_numbers)
            and not self.index_job.isActive()
        ):
            self.index_site = self.window.site()
            self.index_job.start(
                self.index_title,
                self.next_detail(),
                self.indexed,
                advance=self.advance_index,
            )

    def index_finished(self):
        if self.index_job.cancelled and self.isVisible() and self.listing:
            self.index_timer.start()

    def next_detail(self):
        return partial(
            index_detail,
            self.window.cache,
            self.index_site,
            self.index_numbers[self.index_position],
            self.index_position,
            len(self.index_numbers),
        )

    def apply_details(self, rows):
        self.tags.add_many((number, names) for number, names, cover in rows)
        for number, names, cover in rows:
            item = self.view.numbers[number]
            if cover and not item.data(Qt.UserRole).cover:
                self.view.pending[number] = cover

    def advance_index(self, result):
        data, cached = result
        self.apply_details([(data.number, data.properties["Tags"], data.cover)])
        self.filter_item(data.number)
        if not self.view.timer.isActive():
            self.view.timer.start()
        self.index_position += 1
        if self.index_position < len(self.index_numbers):
            return self.next_detail(), 1 if cached else 1000

    def indexed(self, result):
        if self.window.tabs.currentWidget() is self.window.torrents:
            self.window.torrents.refresh()
