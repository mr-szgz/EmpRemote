import json
from bisect import bisect_right
from collections import deque
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from itertools import batched, islice, pairwise
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

from PySide6.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QPainter,
    QPen,
    QPolygon,
    QRegion,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QSpinBox,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from . import NO_PROFILE, tracker
from .covers import decode_cover, read_covers
from .details import index_detail, lookup
from .gallery import fetch_linked_images
from .grid_model import GridModel, RowState
from .grid_records import PackedRows
from .images import cover_orientation, image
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
    bookmark = QPolygon(
        [QPoint(0, 0), QPoint(16, 0), QPoint(16, 22), QPoint(8, 16), QPoint(0, 22)]
    )

    def __init__(self, view, window):
        super().__init__(view)
        self.view = view
        self.is_bookmarked = window.is_bookmarked
        self.related = window.related
        self.related.changed.connect(view.viewport().update)

    def sizeHint(self, option, index):
        size = self.masonry and self.view.model().tiles[index.row()].cover_size
        if size:
            return QSize(self.width, round(self.width * size.height() / size.width()))
        return QSize(self.width, self.width * 3 // 4)

    @staticmethod
    def badge(painter, bounds, text, bottom=False):
        metrics = painter.fontMetrics()
        badge = QRect(
            0,
            0,
            max(metrics.height() + 4, metrics.horizontalAdvance(text) + 10),
            metrics.height() + 4,
        )
        badge.moveLeft(bounds.left() + 5)
        if bottom:
            badge.moveBottom(bounds.bottom() - 5)
        else:
            badge.moveTop(bounds.top() + 5)
        painter.setBrush(QColor("#183956"))
        painter.setPen(QColor("white"))
        painter.drawRoundedRect(badge, 6, 6)
        painter.drawText(badge, Qt.AlignCenter, text)

    def paint(self, painter, option, index):
        rect = option.rect
        selected = option.state & QStyle.State_Selected
        painter.fillRect(
            rect,
            option.palette.highlight() if selected else option.palette.alternateBase(),
        )
        item = self.view.model().tiles[index.row()]
        icon = self.view.memory.get(item.cover_url)
        if not icon:
            painter.save()
            painter.setPen(
                option.palette.highlightedText().color()
                if option.state & QStyle.State_Selected
                else option.palette.text().color()
            )
            painter.drawText(
                rect.adjusted(10, 8, -10, -8),
                Qt.AlignCenter | Qt.TextWordWrap | Qt.TextWrapAnywhere,
                index.data(Qt.AccessibleTextRole) or "",
            )
            painter.restore()
        if icon:
            area = rect.adjusted(3, 3, -3, -3) if selected else rect
            size = icon.size().scaled(area.size(), Qt.KeepAspectRatio)
            target = QStyle.alignedRect(option.direction, Qt.AlignCenter, size, area)
            painter.save()
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawImage(target, icon)
            painter.restore()
        bounds = target if icon else rect.adjusted(3, 3, -3, -3)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        if icon:
            matches = self.related.count(item.info.number)
            metrics = painter.fontMetrics()
            width = max(
                metrics.horizontalAdvance(str(matches + 1)) + 72,
                metrics.horizontalAdvance(item.info.size) + 20 if item.info.size else 0,
            )
            if bounds.width() < width:
                bounds.setLeft(area.left())
                bounds.setRight(area.right())
            if bounds.height() < 2 * metrics.height() + 22:
                bounds.setTop(area.top())
                bounds.setBottom(area.bottom())
            if matches:
                self.badge(painter, bounds, str(matches + 1))
            if item.info.size and item.info.size[0].isdigit():
                self.badge(painter, bounds, item.info.size, bottom=True)
        if item.info.snatched is True:
            center = QPoint(bounds.right() - 40, bounds.top() + 16)
            painter.setBrush(QColor("#08745c"))
            painter.setPen(QPen(QColor("white"), 1))
            painter.drawEllipse(center, 10, 10)
            painter.setPen(
                QPen(QColor("white"), 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            )
            painter.drawPolyline(
                QPolygon(
                    [
                        center + QPoint(-5, 0),
                        center + QPoint(-1, 4),
                        center + QPoint(5, -4),
                    ]
                )
            )
        if self.is_bookmarked(item.info.number):
            painter.translate(bounds.right() - 22, bounds.top() + 6)
            painter.setPen(
                QPen(QColor("#302515"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            )
            painter.setBrush(QColor("#ffcf40"))
            painter.drawPolygon(self.bookmark)
        painter.restore()


SORT_KEYS = {
    "size": lambda row: row.size_mb,
    "title": lambda row: row.title.casefold(),
    "seeds": lambda row: int(row.seeds.replace(",", "")),
    "snatched": lambda row: row.snatched is True,
    "grabbed": lambda row: row.grabbed is True,
}


def ranges(positions):
    if positions:
        start = positions[0]
        for previous, current in pairwise(positions):
            if current != previous + 1:
                yield start, previous
                start = current
        yield start, positions[-1]


class Grid(QListView):
    itemSelectionChanged = Signal()
    currentItemChanged = Signal()
    itemDoubleClicked = Signal(object)
    viewport_changed = Signal()
    cache_checked = Signal(list)
    cover_ready = Signal(int)
    layout_changed = Signal()

    def __init__(self, window):
        super().__init__()
        self.columns = []
        self.rects = []
        self.content_height = 0
        self.setViewMode(QListView.IconMode)
        self.setMovement(QListView.Free)
        self.setDragDropMode(QListView.NoDragDrop)
        self.setResizeMode(QListView.Adjust)
        self.setSelectionMode(QListView.ExtendedSelection)
        self.covers = CoverDelegate(self, window)
        window.bookmarks_changed.connect(self.viewport().update)
        self.setItemDelegate(self.covers)
        self.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.cache = window.cache
        self.loader = TorrentBatch(self, window.activity)
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(self.show_cached)
        self.memory = window.cover_cache
        self.pool = window.cache_pool
        self.generation = 0
        self.future = None
        self.nearby = {}
        self.wanted = set()
        self.visible_urls = set()
        self.memory.cleared.connect(self.forget_images)
        self.layout_changed.connect(self.request_visible)
        self.verticalScrollBar().valueChanged.connect(self.request_visible)
        self.reflow = QTimer(self, interval=100, singleShot=True)
        self.reflow.timeout.connect(self.doItemsLayout)
        self.unchecked = {}
        self.pending = {}
        self.numbers = {}
        self.tracker_order = []
        self.ordered = []
        self.refilter = QTimer(self, singleShot=True)
        self.refilter.timeout.connect(self.rebuild)
        self.setModel(GridModel(self, self.pool))
        self.selectionModel().selectionChanged.connect(self.emit_selection)
        self.selectionModel().currentChanged.connect(self.emit_current)
        self.doubleClicked.connect(self.activate_tile)

    def emit_selection(self):
        self.itemSelectionChanged.emit()

    def emit_current(self):
        self.currentItemChanged.emit()

    def activate_tile(self, index):
        self.itemDoubleClicked.emit(self.model().tiles[index.row()])

    def set_layout(self, mode):
        self.covers.masonry = mode == "Masonry"
        self.doItemsLayout()

    def set_select_mode(self, enabled):
        self.setSelectionMode(
            QListView.MultiSelection if enabled else QListView.ExtendedSelection
        )

    def count(self):
        return len(self.ordered)

    def item(self, row):
        return self.ordered[row]

    def indexFromItem(self, item):
        return self.model().index(item.position)

    def selectedItems(self):
        return [
            self.model().tiles[i.row()] for i in self.selectionModel().selectedRows()
        ]

    def currentItem(self):
        index = self.currentIndex()
        if index.isValid():
            return self.model().tiles[index.row()]

    def setCurrentItem(self, item, flags=QItemSelectionModel.ClearAndSelect):
        self.selectionModel().setCurrentIndex(self.indexFromItem(item), flags)

    def selectAll(self):
        m = self.model()
        if m.tiles:
            self.selectionModel().select(
                QItemSelection(m.index(0), m.index(len(m.tiles) - 1)),
                QItemSelectionModel.ClearAndSelect,
            )

    def invert_selection(self):
        m = self.model()
        if m.tiles:
            self.selectionModel().select(
                QItemSelection(m.index(0), m.index(len(m.tiles) - 1)),
                QItemSelectionModel.Toggle,
            )

    def rebuild(self):
        self.refilter.stop()
        selected = self.selectedItems()
        current = self.currentItem()
        tiles = []
        for rank, item in enumerate(self.ordered):
            item.rank = rank
            item.position = -1
            if not item.hidden:
                tiles.append(item)
        self.blockSignals(True)
        self.columns.clear()
        self.rects.clear()
        self.model().reset_rows(tiles)
        self.doItemsLayout()
        if current and current.position >= 0:
            self.setCurrentItem(current, QItemSelectionModel.NoUpdate)
        selection = QItemSelection()
        positions = sorted(item.position for item in selected if item.position >= 0)
        for start, stop in ranges(positions):
            selection.select(self.model().index(start), self.model().index(stop))
        if selection:
            self.selectionModel().select(selection, QItemSelectionModel.Select)
        self.blockSignals(False)
        self.layout_changed.emit()
        self.itemSelectionChanged.emit()

    def doItemsLayout(self):
        gap = 6
        width = max(1, self.viewport().width())
        count = max(1, round((width + gap) / 214))
        self.covers.width = max(1, (width + gap) // count - gap)
        w = self.covers.width
        bar = self.verticalScrollBar()
        offset = bar.value()
        anchor = None
        at_end = offset and offset == bar.maximum()
        if offset and self.rects:
            for column in self.columns:
                first = bisect_right(column, (offset, len(self.rects)))
                if first < len(column):
                    row = column[first][1]
                    anchor = row, self.rects[row].top() - offset
                    break
        heights = [0] * count
        columns = [[] for _ in heights]
        rects = []
        for row, item in enumerate(self.model().tiles):
            size = item.cover_size
            h = (
                round(w * size.height() / size.width())
                if self.covers.masonry and size
                else w * 3 // 4
            )
            col = heights.index(min(heights))
            rects.append(QRect(col * (w + gap), heights[col], w, h))
            heights[col] += h
            columns[col].append((heights[col], row))
            heights[col] += gap
        self.rects = rects
        self.columns = columns
        self.content_height = max(heights) - gap
        self.updateGeometries()
        if at_end:
            bar.setValue(bar.maximum())
        elif anchor and anchor[0] < len(rects):
            bar.setValue(rects[anchor[0]].top() - anchor[1])
        self.viewport().update()
        self.layout_changed.emit()

    def updateGeometries(self):
        bar = self.verticalScrollBar()
        height = self.viewport().height()
        bar.setPageStep(height)
        bar.setSingleStep(48)
        bar.setRange(0, max(0, self.content_height - height))

    def resizeEvent(self, event):
        self.doItemsLayout()

    def verticalOffset(self):
        return self.verticalScrollBar().value()

    def scrollContentsBy(self, dx, dy):
        self.viewport().update()

    def visualRect(self, index):
        if index.isValid() and index.row() < len(self.rects):
            return self.rects[index.row()].translated(0, -self.verticalOffset())
        return QRect()

    def visualItemRect(self, item):
        return self.visualRect(self.indexFromItem(item))

    def indexAt(self, point):
        y = point.y() + self.verticalOffset()
        col = point.x() // (self.covers.width + 6)
        if 0 <= col < len(self.columns):
            column = self.columns[col]
            pos = bisect_right(column, (y, len(self.rects)))
            if pos < len(column):
                row = column[pos][1]
                if self.rects[row].contains(point.x(), y):
                    return self.model().index(row)
        return QModelIndex()

    def itemAt(self, point):
        index = self.indexAt(point)
        if index.isValid():
            return self.model().tiles[index.row()]

    def scrollTo(self, index, hint=QListView.EnsureVisible):
        if not index.isValid() or index.row() >= len(self.rects):
            return
        rect = self.rects[index.row()]
        bar = self.verticalScrollBar()
        if hint == self.ScrollHint.PositionAtCenter:
            bar.setValue(rect.center().y() - bar.pageStep() // 2)
        elif hint == self.ScrollHint.PositionAtTop or rect.top() < bar.value():
            bar.setValue(rect.top())
        elif (
            hint == self.ScrollHint.PositionAtBottom
            or rect.bottom() >= bar.value() + bar.pageStep()
        ):
            bar.setValue(rect.bottom() + 1 - bar.pageStep())

    def moveCursor(self, action, modifiers):
        row = self.currentIndex().row()
        if not self.rects:
            return QModelIndex()
        if row < 0 or action == self.CursorAction.MoveHome:
            row = 0
        elif action == self.CursorAction.MoveEnd:
            row = len(self.rects) - 1
        elif action in (self.CursorAction.MoveNext, self.CursorAction.MovePrevious):
            row += 1 if action == self.CursorAction.MoveNext else -1
        else:
            rect = self.rects[row]
            x = rect.x() // (self.covers.width + 6)
            y = rect.center().y()
            if action in (self.CursorAction.MoveUp, self.CursorAction.MoveDown):
                y = (
                    rect.top() - 7
                    if action == self.CursorAction.MoveUp
                    else rect.bottom() + 7
                )
            elif action in (
                self.CursorAction.MovePageUp,
                self.CursorAction.MovePageDown,
            ):
                y += self.viewport().height() * (
                    1 if action == self.CursorAction.MovePageDown else -1
                )
            else:
                x += 1 if action == self.CursorAction.MoveRight else -1
            if 0 <= x < len(self.columns) and self.columns[x]:
                column = self.columns[x]
                row = column[
                    min(len(column) - 1, bisect_right(column, (y, len(self.rects))))
                ][1]
        return self.model().index(max(0, min(row, len(self.rects) - 1)))

    def setSelection(self, rect, flags):
        selection = QItemSelection()
        for n in self.visible_numbers():
            tile = self.numbers[n]
            if rect.intersects(self.visualItemRect(tile)):
                index = self.indexFromItem(tile)
                selection.select(index, index)
        self.selectionModel().select(selection, flags)

    def visualRegionForSelection(self, selection):
        return QRegion(self.viewport().rect())

    def paintEvent(self, event):
        painter = QPainter(self.viewport())
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        base = option.state
        for n in self.visible_numbers():
            tile = self.numbers[n]
            option.rect = self.visualItemRect(tile)
            option.state = base | QStyle.State_Selected if tile.isSelected() else base
            self.covers.paint(painter, option, self.indexFromItem(tile))
        painter.end()

    def visible_numbers(self, margin=0):
        top = self.verticalOffset() - margin
        bottom = top + self.viewport().height() + 2 * margin
        for column in self.columns:
            first = bisect_right(column, (top, len(self.rects)))
            for i in range(first, len(column)):
                row = column[i][1]
                if self.rects[row].top() >= bottom:
                    break
                yield self.model().tiles[row].info.number

    def clear_rows(self):
        self.generation += 1
        self.reflow.stop()
        self.forget_images()
        self.columns.clear()
        self.rects.clear()
        self.refilter.stop()
        if self.loader.isActive():
            self.loader.cancel_sequence()
        self.ordered.clear()
        self.model().reset_rows([])
        self.content_height = 0
        self.updateGeometries()
        self.unchecked.clear()
        self.pending.clear()
        self.numbers.clear()
        self.tracker_order.clear()
        if self.future is None:
            self.timer.stop()

    def populate(self, rows, *, prepend=False, offset=0):
        added = []
        for row in PackedRows.pack(rows).entries:
            if row.number in self.numbers:
                continue
            item = RowState(self, row)
            added.append(row.number)
            self.numbers[row.number] = item
            if row.cover:
                self.queue_cover(row.number, row.cover)
        start = offset if prepend else len(self.tracker_order)
        self.tracker_order[start:start] = [self.numbers[n] for n in added]
        self.order_items(self.tracker_order)
        return added

    def sort_torrents(self, field, reverse):
        items = self.tracker_order
        if field in SORT_KEYS:
            key = SORT_KEYS[field]
            items = sorted(items, key=lambda i: key(i.info), reverse=reverse)
        elif field == "uploaded":
            dated = [item for item in items if item.uploaded is not None]
            dated.sort(key=lambda i: i.upload_time, reverse=reverse)
            items = dated + [item for item in items if item.uploaded is None]
        self.order_items(items)

    def order_items(self, items):
        self.ordered = list(items)
        self.rebuild()

    def queue_cover(self, number, url):
        self.numbers[number].cover_url = url
        self.pending[number] = url
        self.unchecked[number] = url
        self.timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.request_visible()

    def forget_images(self):
        self.nearby.clear()
        self.wanted.clear()
        self.visible_urls.clear()
        self.viewport().update()

    def request_visible(self):
        if not self.isVisible():
            return
        visible = list(self.visible_numbers())
        self.model().request(sorted(self.numbers[n].position for n in visible))
        wanted = dict.fromkeys(visible + list(self.visible_numbers(200)))
        self.wanted = set(wanted)
        self.visible_urls = {self.numbers[n].cover_url for n in visible}
        self.nearby = {}
        for n in wanted:
            item = self.numbers[n]
            url = item.cover_url
            if url:
                cached = self.memory.get(url)
                if cached is not None and item.cover_size is None:
                    self.unchecked.pop(n, None)
                    self.set_cover(n, url, cached.size(), cached)
                elif cached is None and (n in self.unchecked or n not in self.pending):
                    self.nearby[n] = url
        if self.nearby:
            self.timer.start(0)
        self.viewport_changed.emit()

    def show_cached(self):
        if self.future is not None:
            if not self.future.done():
                self.timer.start(2)
                return
            result = self.future.result()
            self.future = None
            if self.batch_generation == self.generation:
                completed = []
                for n, url in self.batch.items():
                    item = self.numbers.get(n)
                    if item is None or item.cover_url != url:
                        continue
                    self.nearby.pop(n, None)
                    if self.unchecked.pop(n, None):
                        completed.append(n)
                    if url in result:
                        size, image = result[url]
                        if self.epoch != self.memory.generation or n not in self.wanted:
                            image = None
                        self.set_cover(n, url, size, image)
                        if (
                            image is None
                            and n in self.wanted
                            and url not in self.memory.images
                        ):
                            self.nearby[n] = url
                if not self.unchecked and self.reflow.isActive():
                    self.reflow.stop()
                    self.doItemsLayout()
                self.cache_checked.emit(completed)
        if self.nearby or self.unchecked:
            self.batch = dict(islice(self.nearby.items(), 12))
            if not self.batch:
                self.batch = dict(islice(self.unchecked.items(), 64))
            self.batch_generation = self.generation
            self.epoch = self.memory.generation
            decode = {url for n, url in self.batch.items() if n in self.wanted}
            self.future = self.pool.submit(
                read_covers, self.cache, list(self.batch.values()), decode
            )
            self.timer.start(2)

    def set_cover(self, number, url, size, image):
        item = self.numbers[number]
        changed = item.cover_size != size
        item.cover_url = url
        item.cover_size = size
        item.orientation = cover_orientation(size)
        if image is not None and self.isVisible() and number in self.wanted:
            self.memory.add(url, image, self.visible_urls)
            self.viewport().update()
        self.pending.pop(number, None)
        if changed:
            self.cover_ready.emit(number)
            if self.covers.masonry and not self.reflow.isActive():
                self.reflow.start()


def fetch_cover(cache, site, number, url, done, total, *, report):
    if not url:

        def progress(message, current=0, steps=0):
            report(f"Torrent {number} - {message}", done, total)

        details = lookup(cache, site, number, report=progress)
        if details is None:
            return
        url = details.cover
        if not url:
            report(f"No cover for torrent {number}", done + 1, total)
            return number, None
    result = image(cache, url, number, done, total, report=report)
    if result is not None:
        return number, (url, decode_cover(result[0]))


class TorrentBatch(QObject):
    clearing = Signal()
    finished = Signal()

    def __init__(self, parent, activity):
        super().__init__(parent)
        self.activity = activity
        self.workers = set()

    def isActive(self):
        return bool(self.workers)

    def set_paused(self, paused):
        for worker in self.workers:
            worker.set_paused(paused)

    def cancel_sequence(self):
        self.cancelled = True
        self.clear_sequence()

    def clear_sequence(self):
        self.clearing.emit()
        for worker in tuple(self.workers):
            worker.items.clear()
            if self.cancelled:
                worker.cancel_sequence()
            else:
                worker.clear_sequence()

    def start(
        self,
        title,
        pool,
        threads,
        items,
        operation,
        receive,
        *,
        shared=False,
        lock_ui=False,
    ):
        if self.isActive():
            concurrent = TorrentBatch(self.parent(), self.activity)
            concurrent.finished.connect(concurrent.deleteLater)
            return concurrent.start(
                title,
                pool,
                threads,
                items,
                operation,
                receive,
                shared=shared,
                lock_ui=lock_ui,
            )
        self.done = 0
        self.error = None
        self.cancelled = False
        self.total = len(items)
        self.activity.begin(
            self, title, True, pool=pool, locked=self.parent() if lock_ui else None
        )
        count = min(self.total, threads)
        self.activity.update_task(self, f"Started {count} workers", 0, self.total)
        for index in range(count):
            queue = items if shared else deque(items[index::count])
            worker = TorrentWorker(self, pool, queue, operation, receive)
            self.workers.add(worker)
            worker.finished.connect(self.worker_finished)
            worker.run(f"{title} (Worker {index + 1})")
        return self

    def processed(self, number, skipped):
        self.done += 1
        action = "Skipped" if skipped else "Processed"
        self.activity.update_task(
            self, f"{action} torrent {number}", self.done, self.total
        )

    def worker_finished(self):
        worker = self.sender()
        self.error = self.error or worker.error
        self.workers.remove(worker)
        worker.deleteLater()
        if not self.workers:
            self.activity.finish(self, self.error, cancelled=self.cancelled)
            self.finished.emit()


class TorrentWorker(Job):
    log_only = True

    def __init__(self, batch, pool, items, operation, receive):
        super().__init__(batch, batch.activity, background=True, pool=pool)
        self.batch = batch
        self.operation = operation
        self.apply_result = receive
        self.items = items

    def run(self, title):
        self.start(title, self.next_item(), None, advance=self.advance_item)
        self.activity.update_task(self, f"Torrent {self.number}", 0, self.batch.total)

    def next_item(self):
        item = self.items.popleft()
        self.number = item[0]
        return partial(self.operation, *item, self.batch.done, self.batch.total)

    def advance_item(self, result):
        delay = 0 if result is None else self.apply_result(result)
        self.batch.processed(self.number, result is None)
        if self.items:
            return self.next_item(), delay


class Browser(QWidget):
    @property
    def display_name(self):
        return self.kind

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
        self.view.itemSelectionChanged.connect(self.selection_changed)
        self.view.currentItemChanged.connect(self.selection_changed)
        self.view.itemDoubleClicked.connect(self.open_item)

    def selection_changed(self):
        if self.window.tabs.currentWidget() is self:
            self.window.selection_changed()

    def add_navigation(self, row):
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
            self.display_name,
            partial(tracker.fetch, url, self.kind),
            self.render,
        )

    def render(self, listing, *, cached_details=None):
        self.reset()
        self.cached_details = cached_details
        self.listing = listing
        self.show_rows(listing)
        if not listing.rows:
            self.window.statusBar().showMessage("No results", 4000)


class SizeFilter(QPushButton):
    changed = Signal()

    def __init__(self):
        super().__init__("All sizes")
        self.setAccessibleName("Torrent size")
        menu = QMenu(self)
        self.setMenu(menu)
        menu.addAction("All sizes", self.clear)
        menu.addAction("25 GB and up", self.select_large)
        menu.addSeparator()

        # Keep the menu open while individual ranges are checked.
        panel = QWidget()
        layout = QVBoxLayout(panel)
        action = QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        self.checks = {}
        self.selected = []
        limits_gb = (1, 5, 10, 25, 50, 100, 250, 500)
        ranges = [
            ("Under 500 MB", 0, 500),
            ("500 MB to <1 GB", 500, 1000),
            *(
                (f"{lo} to <{hi} GB", lo * 1000, hi * 1000)
                for lo, hi in pairwise(limits_gb)
            ),
            ("500 GB to <1 TB", 500_000, 1_000_000),
            ("1 TB and up", 1_000_000, float("inf")),
        ]
        for label, lower, upper in ranges:
            check = QCheckBox(label)
            check.clicked.connect(self.update_selection)
            layout.addWidget(check)
            self.checks[lower, upper] = check
        self.large_ranges = [bounds for bounds in self.checks if bounds[0] >= 25_000]

    def clear(self):
        self.set_ranges([])

    def select_large(self):
        self.set_ranges(self.large_ranges)

    def set_ranges(self, ranges):
        for bounds, check in self.checks.items():
            check.setChecked(bounds in ranges)
        self.update_selection()

    def update_selection(self):
        self.selected = [
            bounds for bounds, check in self.checks.items() if check.isChecked()
        ]
        if not self.selected or len(self.selected) == len(self.checks):
            label = "All sizes"
        elif len(self.selected) == 1:
            label = self.checks[self.selected[0]].text()
        elif self.selected == self.large_ranges:
            label = "25 GB and up"
        else:
            label = f"{len(self.selected)} size ranges"
        self.setText(label)
        self.changed.emit()

    def matches(self, torrent):
        return not self.selected or any(
            lo <= torrent.size_mb < hi for lo, hi in self.selected
        )


class TorrentGrid(Browser):
    index_title = "Index torrent details"

    def __init__(self, window):
        super().__init__(window)
        self.settings_key = self.kind
        self.clearing_filters = False
        self.cached_details = None
        self.view = Grid(window)
        self.view.cover_ready.connect(self.cover_ready)
        window.detail_cover_loaded.connect(self.detail_cover_loaded)
        self.connect_view()
        self.layout_mode = QComboBox()
        self.layout_mode.addItems(["Grid", "Masonry"])
        self.layout_mode.currentTextChanged.connect(self.view.set_layout)
        self.row.addWidget(self.layout_mode)
        self.select_mode = QCheckBox("Selection Mode")
        self.select_mode.toggled.connect(self.view.set_select_mode)
        self.row.addWidget(self.select_mode)
        button(self.row, "Select All", self.view.selectAll)
        button(self.row, "Select None", self.view.clearSelection)
        button(self.row, "Invert Selection", self.view.invert_selection)
        self.item_menu = QMenu(self.view)
        self.item_menu.addAction("Open in Browser", self.open_in_browser).setEnabled(
            not NO_PROFILE
        )
        self.item_menu.addSeparator()
        self.bookmark_actions = []
        for label, action in (
            ("Bookmark", "add"),
            ("Remove Bookmark", "remove"),
        ):
            self.bookmark_actions.append(
                self.item_menu.addAction(label, partial(self.change_bookmarks, action))
            )
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self.show_item_menu)
        self.view.itemSelectionChanged.connect(self.selection)
        self.tags = Tags(self)
        self.tags.changed.connect(self.filter_rows)
        window.cache.tags_changed.connect(self.update_tags)
        window.cache.tags_cleared.connect(self.clear_tags)
        self.title_filter = QLineEdit(
            placeholderText="Filter by torrent title…", clearButtonEnabled=True
        )
        self.title_query = ""
        self.title_filter.textChanged.connect(self.filter_titles)
        self.size_filter = SizeFilter()
        self.size_filter.changed.connect(self.filter_rows)
        self.status_filter = QComboBox()
        self.status_filter.setAccessibleName("Filter by torrent status")
        # The original four IDs are the values already stored in grid settings.
        for label, status_id in (
            ("All Torrents", 0),
            ("New", 4),
            ("Snatched", 1),
            ("Grabbed", 2),
            ("Bookmarked", 3),
        ):
            self.status_filter.addItem(label, status_id)
        self.status_filter.currentIndexChanged.connect(self.filter_rows)
        self.orientation_filter = QComboBox()
        self.orientation_filter.setAccessibleName("Filter by cover orientation")
        self.orientation_filter.addItems(["All Orientations", "Portrait", "Landscape"])
        self.orientation_filter.currentIndexChanged.connect(self.filter_rows)
        window.cache.statuses_changed.connect(self.update_statuses)
        window.bookmarks_changed.connect(self.refresh_bookmarked)
        self.sort_order = QComboBox()
        self.sort_order.setAccessibleName("Sort torrents")
        self.sort_order.addItem("Tracker order", ("tracker", False))
        self.sort_order.addItem("Largest first", ("size", True))
        self.sort_order.addItem("Smallest first", ("size", False))
        self.sort_order.addItem("Title A–Z", ("title", False))
        self.sort_order.addItem("Title Z–A", ("title", True))
        self.sort_order.addItem("Newest uploads first", ("uploaded", True))
        self.sort_order.addItem("Oldest uploads first", ("uploaded", False))
        self.sort_order.addItem("Snatched first", ("snatched", True))
        self.sort_order.addItem("Snatched last", ("snatched", False))
        self.sort_order.addItem("Grabbed first", ("grabbed", True))
        self.sort_order.addItem("Grabbed last", ("grabbed", False))
        self.sort_order.addItem("Most seeders first", ("seeds", True))
        self.sort_order.addItem("Fewest seeders first", ("seeds", False))
        self.sort_order.currentIndexChanged.connect(self.sort_rows)
        results = QWidget()
        layout = QVBoxLayout(results)
        layout.setContentsMargins(0, 0, 0, 0)
        filters = QHBoxLayout()
        filters.addWidget(self.title_filter, 1)
        filters.addWidget(self.size_filter)
        filters.addWidget(self.status_filter)
        filters.addWidget(self.orientation_filter)
        self.clear_filters_button = button(filters, "Clear Filters", self.clear_filters)
        filters.addWidget(self.sort_order)
        layout.addLayout(filters)
        layout.addWidget(self.view, 1)
        self.body.addWidget(results, 1)
        self.footer = QHBoxLayout()
        self.body.addLayout(self.footer)
        self.open_torrent = button(
            self.footer, "Open Torrent", lambda: self.save(open_after=True)
        )
        self.download = button(self.footer, "Download", self.save)
        self.download_to_folder = button(
            self.footer, "Download to Folder", lambda: self.save(choose_folder=True)
        )
        self.item_menu.addSeparator()
        self.file_actions = {
            control: self.item_menu.addAction(label, control.click)
            for control, label in (
                (self.open_torrent, "Open Torrents"),
                (self.download, "Download Torrents"),
                (self.download_to_folder, "Download to Folder"),
            )
        }
        self.selection()
        self.fetch_button = button(self.footer, "Fetch Images", self.fetch_images)
        self.linked_button = button(
            self.footer, "Fetch Linked Images", lambda: self.fetch_linked(False)
        )
        self.all_linked_button = button(
            self.footer, "Fetch All Linked Images", lambda: self.fetch_linked(True)
        )
        self.view.itemSelectionChanged.connect(self.update_fetch_button)
        self.linked_job = window.linked_job
        self.linked_job.changed.connect(self.update_fetch_button)
        self.cover_queue = deque()
        self.awaiting_cache = set()
        self.requested_covers = set()
        self.manual_images = False
        self.visible_timer = QTimer(self, singleShot=True, interval=120)
        self.visible_timer.timeout.connect(self.load_covers)
        self.view.viewport_changed.connect(self.visible_timer.start)
        self.view.cache_checked.connect(self.covers_checked)
        self.view.loader.finished.connect(self.images_finished)
        self.update_fetch_button()
        self.footer.addStretch()
        self.index_job = TorrentBatch(self, window.activity)
        self.index_timer = QTimer(self, singleShot=True, interval=250)
        self.index_timer.timeout.connect(self.start_index)
        self.view.loader.clearing.connect(self.clear_pending_images)
        self.index_job.clearing.connect(self.clear_pending_index)
        self.index_job.finished.connect(self.index_finished)
        self.index_numbers = []
        self.index_position = 0

    def grid_controls(self):
        return {
            "layout": self.layout_mode,
            "sort": self.sort_order,
            "orientation": self.orientation_filter,
        }

    def restore_settings(self, settings):
        prefix = f"grids/{self.settings_key}/"
        if settings.contains(prefix + "selectionMode"):
            self.select_mode.setChecked(
                settings.value(prefix + "selectionMode", type=bool)
            )
        if settings.contains(prefix + "title"):
            self.title_filter.setText(settings.value(prefix + "title"))
        if settings.contains(prefix + "tags"):
            tags = json.loads(settings.value(prefix + "tags"))
            self.tags.included = set(tags["included"])
            self.tags.excluded = set(tags["excluded"])
            self.tags.exclusive = tags["exclusive"]
            self.tags.scope = tags["scope"]
            self.tags.query = tags["query"]
        for name, control in self.grid_controls().items():
            if settings.contains(prefix + name):
                control.setCurrentIndex(settings.value(prefix + name, type=int))
        if settings.contains(prefix + "status"):
            status_id = settings.value(prefix + "status", type=int)
            self.status_filter.setCurrentIndex(self.status_filter.findData(status_id))
        if settings.contains(prefix + "sizes"):
            lower_bounds = settings.value(prefix + "sizes", type=list)
            self.size_filter.set_ranges(
                [
                    bounds
                    for bounds in self.size_filter.checks
                    if str(bounds[0]) in lower_bounds
                ]
            )

    def save_settings(self, settings):
        prefix = f"grids/{self.settings_key}/"
        settings.setValue(prefix + "selectionMode", self.select_mode.isChecked())
        settings.setValue(prefix + "title", self.title_filter.text())
        settings.setValue(
            prefix + "tags",
            json.dumps(
                {
                    "included": sorted(self.tags.included),
                    "excluded": sorted(self.tags.excluded),
                    "exclusive": self.tags.exclusive,
                    "scope": self.tags.scope,
                    "query": self.tags.query,
                }
            ),
        )
        for name, control in self.grid_controls().items():
            settings.setValue(prefix + name, control.currentIndex())
        settings.setValue(prefix + "status", self.status_filter.currentData())
        settings.setValue(
            prefix + "sizes", [str(lo) for lo, _ in self.size_filter.selected]
        )

    def reset(self):
        self.listing = None
        self.cached_details = None
        self.clear_grid()

    def clear_pending_images(self):
        self.visible_timer.stop()
        self.manual_images = False
        self.cover_queue.clear()
        self.awaiting_cache.clear()

    def clear_pending_index(self):
        self.index_timer.stop()
        self.index_numbers.clear()

    @contextmanager
    def preserve_view(self):
        # Capture the user's current view at completion, not the batch's targets.
        selected = {row.number for row in self.selected()}
        scroll = self.view.verticalScrollBar().value()
        yield
        for number in selected.intersection(self.view.numbers):
            item = self.view.numbers[number]
            if not item.isHidden():
                item.setSelected(True)
        self.view.verticalScrollBar().setValue(scroll)

    def clear_grid(self):
        self.clear_pending_images()
        self.requested_covers.clear()
        self.clear_pending_index()
        self.index_position = 0
        if self.index_job.isActive():
            self.index_job.cancel_sequence()
        self.view.clear_rows()
        self.update_fetch_button()
        self.tags.reset_index()

    def showEvent(self, event):
        super().showEvent(event)
        self.visible_timer.start()
        if self.index_numbers:
            self.index_timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        if not self.manual_images:
            self.visible_timer.stop()
            self.drop_queued_covers()

    def drop_queued_covers(self):
        self.requested_covers.difference_update(n for n, _ in self.cover_queue)
        if self.view.loader.isActive():
            self.view.loader.total -= len(self.cover_queue)
        self.cover_queue.clear()

    def show_rows(self, listing):
        self.listing = replace(listing, rows=PackedRows.pack(listing.rows))
        self.add_rows(self.listing.rows)

    def add_rows(self, rows, *, prepend=False, offset=0, index_missing=True):
        added = self.view.populate(rows, prepend=prepend, offset=offset)
        self.update_fetch_button()
        if not added:
            return
        for batch in batched(rows, 512):
            self.window.cache.store_sources(self.window.site(), batch)
        unreported = [
            row.number for row in rows if row.snatched is None and row.grabbed is None
        ]
        if unreported:
            for number, snatched, grabbed in self.window.cache.source_statuses(
                self.window.site(), unreported
            ):
                item = self.view.numbers[number]
                item.info = replace(item.info, snatched=snatched, grabbed=grabbed)
        cached = self.window.cache.grid_details(self.window.site(), added)
        self.apply_details(cached)
        if index_missing:
            self.index_numbers.extend(n for n in added if n not in self.tags.indexed)
        for number in added:
            self.filter_item(number)
        if self.sort_order.currentIndex():
            self.sort_rows()
        elif self.view.refilter.isActive():
            self.view.rebuild()
        if self.index_numbers and self.isVisible():
            self.index_timer.start()

    def total_rows(self):
        return self.view.count()

    def cached_rows(self, rows):
        added = self.view.populate(rows)
        self.apply_details(
            (n, *self.cached_details[n]) for n in added if n in self.cached_details
        )
        self.filter_rows()
        if self.sort_order.currentIndex():
            self.sort_rows()
        self.update_fetch_button()

    def sort_rows(self):
        self.view.sort_torrents(*self.sort_order.currentData())
        self.prioritize_covers()

    def filter_titles(self, text):
        self.title_query = text.strip().casefold()
        self.filter_rows()

    def update_statuses(self, site, statuses):
        if site != self.window.site():
            return
        reorder = False
        field = self.sort_order.currentData()[0]
        for number, (snatched, grabbed) in statuses.items():
            item = self.view.numbers.get(number)
            if item is None:
                continue
            row = item.info
            if snatched is None:
                snatched = row.snatched
            if grabbed is None:
                grabbed = row.grabbed
            if (snatched, grabbed) == (row.snatched, row.grabbed):
                continue
            updated = replace(row, snatched=snatched, grabbed=grabbed)
            if field in ("snatched", "grabbed"):
                reorder |= getattr(row, field) != getattr(updated, field)
            item.info = updated
            self.view.model().update_status(item)
            self.filter_item(number)
        if reorder:
            self.sort_rows()
        elif self.view.refilter.isActive():
            self.view.rebuild()

    def refresh_bookmarked(self):
        if self.status_filter.currentText() in ("New", "Bookmarked"):
            self.filter_rows()

    def matches(self, torrent):
        status = self.status_filter.currentText()
        return (
            (
                status == "All Torrents"
                or (
                    status == "New"
                    and not torrent.snatched
                    and not self.window.is_bookmarked(torrent.number)
                )
                or (status == "Snatched" and torrent.snatched)
                or (status == "Grabbed" and torrent.grabbed)
                or (
                    status == "Bookmarked" and self.window.is_bookmarked(torrent.number)
                )
            )
            and self.tags.matches(torrent.number)
            and self.size_filter.matches(torrent)
            and self.title_query in torrent.title.casefold()
        )

    def detail_cover_loaded(self, number, cover):
        if number in self.view.numbers and self.view.numbers[number].cover_size is None:
            url, size = cover
            self.view.set_cover(number, url, size, None)
            self.view.request_visible()

    def cover_ready(self, number):
        if self.orientation_filter.currentIndex():
            self.filter_item(number)

    def filter_item(self, number):
        item = self.view.numbers[number]
        hidden = not self.matches(item.info) or (
            self.orientation_filter.currentIndex() != 0
            and item.orientation != self.orientation_filter.currentText()
        )
        if item.hidden != bool(hidden):
            item.hidden = bool(hidden)
            self.view.refilter.start(0)

    def clear_filters(self):
        self.clearing_filters = True
        self.title_filter.clear()
        self.size_filter.clear()
        self.status_filter.setCurrentIndex(0)
        self.orientation_filter.setCurrentIndex(0)
        self.clearing_filters = False
        self.tags.clear_filters()

    def filter_rows(self):
        if self.clearing_filters:
            return
        for number in self.view.numbers:
            self.filter_item(number)
        if self.view.refilter.isActive():
            self.view.rebuild()
        self.prioritize_covers()

    def update_fetch_button(self):
        available = self.toolbar.isEnabledTo(self) and self.total_rows() > 0
        self.fetch_button.setEnabled(available and not self.view.loader.isActive())
        queue = self.linked_job
        ready = available and queue.accepting
        site = self.window.site()
        self.linked_button.setEnabled(
            ready
            and any(
                (site, item.info.number) not in queue.targets
                for item in self.view.selectedItems()
            )
        )
        self.all_linked_button.setEnabled(
            ready and any((site, n) not in queue.targets for n in self.view.numbers)
        )

    def images_finished(self):
        self.manual_images = False
        if self.view.loader.cancelled and self.image_generation != self.view.generation:
            self.load_covers()
        self.update_fetch_button()

    def cover_priority(self, number):
        item = self.view.numbers[number]
        return item.isHidden(), item.rank

    def prioritize_covers(self):
        unchecked = self.view.unchecked
        self.view.unchecked = {
            n: unchecked[n] for n in sorted(unchecked, key=self.cover_priority)
        }
        self.sort_cover_queue()

    def sort_cover_queue(self):
        ordered = sorted(
            self.cover_queue, key=lambda pair: self.cover_priority(pair[0])
        )
        self.cover_queue.clear()
        self.cover_queue.extend(ordered)

    def covers_checked(self, numbers):
        if self.awaiting_cache.intersection(numbers):
            self.load_covers()

    def load_covers(self):
        if self.manual_images or not self.isVisible():
            return
        loader = self.view.loader
        if loader.isActive() and loader.cancelled:
            return
        visible = sorted(self.view.visible_numbers(), key=self.cover_priority)
        indexing = {worker.number for worker in self.index_job.workers}
        self.awaiting_cache = set(visible).intersection(self.view.unchecked)
        # Keep the workers' shared deque. Discard unclaimed tiles after a jump.
        self.drop_queued_covers()
        for n in visible:
            item = self.view.numbers[n]
            if (
                n in self.awaiting_cache
                or n in self.requested_covers
                or item.cover_size is not None
            ):
                continue
            url = item.cover_url
            if not url and (
                not item.info.has_download
                or n in self.tags.indexed
                or n in indexing
                or self.index_numbers
            ):
                continue
            self.requested_covers.add(n)
            self.cover_queue.append((n, url))
        if loader.isActive():
            loader.total += len(self.cover_queue)
        elif self.cover_queue:
            self.start_images()

    def fetch_linked(self, whole_grid):
        site = self.window.site()
        items = self.view.tracker_order if whole_grid else self.view.selectedItems()
        targets = {
            (site, item.info.number): item.info
            for item in items
            if (site, item.info.number) not in self.linked_job.targets
        }
        if targets:
            rows = PackedRows(list(targets.values()))
            self.linked_job.enqueue(
                "Fetch All Linked Images" if whole_grid else "Fetch Linked Images",
                partial(fetch_linked_images, self.window.cache, site, rows),
                len(rows),
                keys=targets,
            )

    def fetch_images(self):
        self.visible_timer.stop()
        self.cover_queue.clear()
        self.awaiting_cache.clear()
        for i in range(self.view.count()):
            item = self.view.item(i)
            if item.cover_size is None:
                number = self.item_id(item)
                self.cover_queue.append((number, self.view.pending.get(number)))
        self.window.activity.write(
            f"[Fetch Images] Queued {len(self.cover_queue):,} of {self.view.count():,} torrents"
        )
        if self.cover_queue:
            self.manual_images = True
            self.requested_covers.update(n for n, _ in self.cover_queue)
            self.prioritize_covers()
            self.start_images()

    def start_images(self):
        self.image_generation = self.view.generation
        self.window.background_images.refresh()
        activity = self.window.activity
        self.view.loader.start(
            "Fetch Images",
            activity.image_pool,
            activity.image_pool_size,
            self.cover_queue,
            partial(fetch_cover, self.window.cache, self.window.site()),
            self.display_image,
            shared=True,
        )
        self.update_fetch_button()

    def display_image(self, result):
        number, data = result
        if data is not None:
            self.view.unchecked.pop(number, None)
            url, image = data
            self.view.set_cover(number, url, image.size(), image)
            if number in self.view.wanted and url not in self.view.memory.images:
                self.view.request_visible()
        return 0

    def open_item(self, item):
        self.window.open_torrent(self.item_id(item))

    def item_id(self, item):
        return item.info.number

    def selection(self):
        selected = not NO_PROFILE and self.view.selectionModel().hasSelection()
        for control, action in self.file_actions.items():
            control.setEnabled(selected)
            action.setEnabled(selected)

    def selected(self):
        return list(PackedRows([item.info for item in self.view.selectedItems()]))

    def show_item_menu(self, position):
        item = self.view.itemAt(position)
        if item is None:
            return
        if not item.isSelected():
            self.view.clearSelection()
            self.view.setCurrentItem(item)
            item.setSelected(True)
        self.menu_number = self.item_id(item)
        for action in self.bookmark_actions:
            action.setEnabled(self.window.pages[0].pages_job.accepting)
        self.item_menu.popup(self.view.viewport().mapToGlobal(position))

    def open_in_browser(self):
        url = f"{self.window.site()}/torrents.php?id={self.menu_number}"
        QDesktopServices.openUrl(QUrl(url))

    def change_bookmarks(self, action):
        bookmarks = self.window.pages[0]
        items = self.selected()
        bookmarks.start_update(
            "Update bookmarks",
            partial(
                tracker.change_bookmarks,
                self.window.site(),
                items,
                action,
                self.window.cache,
            ),
            bookmarks.apply_bookmark_change,
            len(items),
        )

    def save(self, *, open_after=False, choose_folder=False):
        items = self.selected()
        listing = self.listing
        window = self.window
        folder = window.preferences.downloads_folder
        if choose_folder:
            folder = QFileDialog.getExistingDirectory(self, "Download torrents", folder)
            if not folder:
                return
        window.start_batch(
            "Open torrents" if open_after else "Download torrents",
            partial(
                tracker.download_torrents,
                listing,
                items,
                Path(folder),
                cache=window.cache,
                open_after=open_after,
            ),
            lambda n: window.statusBar().showMessage(f"Saved {n} to {folder}", 5000),
        )

    def start_index(self):
        if self.index_numbers and not self.index_job.isActive():
            activity = self.window.activity
            numbers, self.index_numbers = self.index_numbers, []
            self.visible_timer.start()
            self.index_job.start(
                self.index_title,
                activity.index_pool,
                activity.index_pool_size,
                [(n,) for n in numbers],
                partial(index_detail, self.window.cache, self.window.site()),
                self.advance_index,
            )

    def index_finished(self):
        if not self.index_job.cancelled:
            self.visible_timer.start()
        if self.index_numbers and self.isVisible():
            self.index_timer.start()
        if (
            not self.index_job.cancelled
            and self.window.tabs.currentWidget() is self.window.torrents
        ):
            self.window.torrents.refresh()

    def clear_tags(self):
        self.tags.reset_index()
        self.filter_rows()

    def update_tags(self, site, number, names):
        if number not in self.view.numbers:
            return
        if site != self.window.site():
            return
        changed = self.tags.add_many([(number, names)])
        if changed and self.tags.active_names():
            self.filter_item(number)

    def apply_details(self, rows):
        rows = list(rows)
        self.tags.add_many((number, names) for number, names, cover, uploaded in rows)
        for number, names, cover, uploaded in rows:
            self.apply_cover(number, cover, uploaded)

    def apply_cover(self, number, cover, uploaded):
        item = self.view.numbers[number]
        if item.uploaded is None:
            item.uploaded = uploaded
        if cover and not item.info.cover and item.cover_size is None:
            self.view.queue_cover(number, cover)
            if number in self.view.wanted:
                self.visible_timer.start()

    def advance_index(self, result):
        data, cached = result
        needs_date = self.view.numbers[data.number].uploaded is None
        self.apply_details(
            [
                (
                    data.number,
                    data.properties["Tags"],
                    data.cover,
                    data.properties.get("Uploaded"),
                )
            ]
        )
        item = self.view.numbers[data.number]
        hidden = item.isHidden()
        self.filter_item(data.number)
        if needs_date and self.sort_order.currentData()[0] == "uploaded":
            self.sort_rows()
        elif hidden != item.isHidden():
            self.prioritize_covers()
        self.index_position += 1
        return 1 if cached else 1000
