"""Compact tracker snapshots and a bounded working set for the torrent view."""

from collections import OrderedDict
from datetime import datetime

from PySide6.QtCore import QAbstractListModel, Qt, QTimer

from .grid_records import PAGE, PackedRows

RESIDENT = 6


class RowState:
    __slots__ = (
        "cover_size",
        "cover_url",
        "hidden",
        "info",
        "orientation",
        "position",
        "rank",
        "uploaded",
        "view",
    )

    def __init__(self, view, info):
        self.view = view
        self.info = info
        self.uploaded = info.uploaded
        self.orientation = None
        self.cover_url = info.cover
        self.cover_size = None
        self.hidden = False
        self.position = -1
        self.rank = -1

    @property
    def upload_time(self):
        return datetime.strptime(self.uploaded, "%b %d %Y, %H:%M")

    def isHidden(self):
        return self.hidden

    def isSelected(self):
        return self.position >= 0 and self.view.selectionModel().isSelected(
            self.view.indexFromItem(self)
        )

    def setSelected(self, selected):
        model = self.view.selectionModel()
        model.select(
            self.view.indexFromItem(self),
            model.SelectionFlag.Select if selected else model.SelectionFlag.Deselect,
        )


def read_page(entries):
    return list(PackedRows(entries))


class GridModel(QAbstractListModel):
    def __init__(self, view, pool):
        super().__init__(view)
        self.pool = pool
        self.tiles = []
        self.pages = OrderedDict()
        self.wanted = []
        self.generation = 0
        self.future = None
        self.poll = QTimer(self, interval=3)
        self.poll.timeout.connect(self.receive)

    def reset_rows(self, tiles):
        self.beginResetModel()
        self.generation += 1
        self.pages.clear()
        self.wanted.clear()
        self.tiles = tiles
        for position, tile in enumerate(tiles):
            tile.position = position
        self.endResetModel()

    def rowCount(self, parent=None):
        return 0 if parent and parent.isValid() else len(self.tiles)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return
        page, offset = divmod(index.row(), PAGE)
        if page in self.pages:
            row = self.pages[page][offset]
            if role in (Qt.DisplayRole, Qt.AccessibleTextRole):
                return row.title
            if role == Qt.UserRole:
                return row

    def update_status(self, item):
        if item.position >= 0:
            item.view.viewport().update(item.view.visualItemRect(item))
        self.sync_status(item)

    def sync_status(self, item):
        page, offset = divmod(item.position, PAGE)
        if page in self.pages:
            row = self.pages[page][offset]
            row.snatched = item.info.snatched
            row.grabbed = item.info.grabbed

    def request(self, positions):
        visible = list(dict.fromkeys(p // PAGE for p in positions))
        if not visible:
            self.wanted = []
            return
        before, after = min(visible) - 1, max(visible) + 1
        self.wanted = [
            p for p in [*visible, after, before] if 0 <= p * PAGE < len(self.tiles)
        ][:RESIDENT]
        for page in self.wanted:
            if page in self.pages:
                self.pages.move_to_end(page)
        self.load()

    def load(self):
        if self.future is not None:
            return
        for page in self.wanted:
            if page not in self.pages:
                self.loading = page, self.generation
                entries = [t.info for t in self.tiles[page * PAGE : (page + 1) * PAGE]]
                self.future = self.pool.submit(read_page, entries)
                self.poll.start()
                return

    def receive(self):
        if not self.future.done():
            return
        self.poll.stop()
        rows = self.future.result()
        self.future = None
        page, generation = self.loading
        if generation == self.generation and page in self.wanted:
            self.pages[page] = rows
            for item in self.tiles[page * PAGE : (page + 1) * PAGE]:
                self.sync_status(item)
            if len(self.pages) > RESIDENT:
                self.pages.popitem(last=False)
            start = page * PAGE
            self.dataChanged.emit(self.index(start), self.index(start + len(rows) - 1))
        self.load()
