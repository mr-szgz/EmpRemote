from collections import Counter, defaultdict

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class TagList(QListWidget):
    toggled = Signal(str, bool)

    def mousePressEvent(self, event):
        item = self.itemAt(event.position().toPoint())
        if event.button() == Qt.LeftButton and item:
            self.setCurrentItem(item)
            self.toggled.emit(
                item.data(Qt.UserRole), bool(event.modifiers() & Qt.ControlModifier)
            )
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return) and self.currentItem():
            self.toggled.emit(
                self.currentItem().data(Qt.UserRole),
                bool(event.modifiers() & Qt.ControlModifier),
            )
            return
        super().keyPressEvent(event)


class Tags(QObject):
    changed = Signal()
    indexed_changed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.query = ""
        self.scope = 0
        self.included = set()
        self.excluded = set()
        self.exclusive = None
        self.index = defaultdict(set)
        self.by_number = {}

    @property
    def indexed(self):
        return self.by_number.keys()

    def active_names(self):
        active = self.included | self.excluded
        if self.exclusive is not None:
            active.add(self.exclusive)
        return active

    def reset_index(self):
        self.index.clear()
        self.by_number.clear()
        self.indexed_changed.emit()

    def add_many(self, rows):
        changed = False
        for number, names in rows:
            names = frozenset(name for name in names if name)
            if number in self.by_number:
                previous = self.by_number[number]
                if names == previous:
                    continue
                for name in previous - names:
                    self.index[name].remove(number)
                    if not self.index[name]:
                        del self.index[name]
            self.by_number[number] = names
            for name in names:
                self.index[name].add(number)
            changed = True
        if changed:
            self.indexed_changed.emit()
        return changed

    def toggle(self, name, exclude=False):
        if name == self.exclusive:
            self.exclusive = None
            if exclude:
                self.excluded.add(name)
        elif name in self.excluded:
            self.excluded.remove(name)
            if not exclude:
                self.exclusive = name
        elif exclude or name in self.included:
            self.included.discard(name)
            self.excluded.add(name)
        else:
            self.included.add(name)
        self.changed.emit()

    def swap(self):
        self.included, self.excluded = self.excluded, self.included
        self.changed.emit()

    def clear_filters(self):
        self.exclusive = None
        self.included.clear()
        self.excluded.clear()
        self.changed.emit()

    def matches(self, number):
        if self.excluded and (
            number not in self.indexed
            or any(number in self.index[name] for name in self.excluded)
        ):
            return False
        if self.exclusive is not None:
            return number in self.index[self.exclusive]
        return not self.included or any(
            number in self.index[name] for name in self.included
        )


class TagsDock(QDockWidget):
    def __init__(self, window):
        super().__init__("Tags", window)
        self.setObjectName("tagsDock")
        self.host = window
        self.page = None
        self.state = None
        self.items = {}
        self.counts = {}
        self.active = set()
        self.all_counts = {}
        self.dirty = True
        self.pending = None
        self.refresh_timer = QTimer(self, singleShot=True)
        self.refresh_timer.timeout.connect(self.refresh)
        self.cache_timer = QTimer(self, interval=40)
        self.cache_timer.timeout.connect(self.read_counts)
        window.cache.tags_changed.connect(self.invalidate)
        window.cache.tags_cleared.connect(self.invalidate)
        panel = QWidget()
        self.setWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Tag scope")
        self.scope.addItems(["All Tags", "Current View", "On-Screen Torrents"])
        layout.addWidget(self.scope)
        header = QHBoxLayout()
        layout.addLayout(header)
        self.summary = QLabel("0")
        header.addWidget(self.summary)
        self.search = QLineEdit(placeholderText="Find a tag…", clearButtonEnabled=True)
        header.addWidget(self.search, 1)
        self.list = TagList()
        self.list.setSelectionMode(QListWidget.NoSelection)
        self.list.setUniformItemSizes(True)
        self.list.setSortingEnabled(True)
        layout.addWidget(self.list, 1)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        self.invert = QPushButton("Invert filters")
        self.clear = QPushButton("Clear filters")
        actions.addWidget(self.invert)
        actions.addWidget(self.clear)
        self.search.textChanged.connect(self.find)
        self.list.toggled.connect(
            lambda name, exclude: self.state.toggle(name, exclude)
        )
        self.clear.clicked.connect(lambda: self.state.clear_filters())
        self.invert.clicked.connect(lambda: self.state.swap())
        self.scope.currentIndexChanged.connect(self.change_scope)
        self.visibilityChanged.connect(self.refresh)

    def change_scope(self, index):
        if self.state is not None:
            self.state.scope = index
        self.refresh()

    def set_page(self, page):
        if self.page is not None:
            self.state.changed.disconnect(self.paint_filters)
            self.state.indexed_changed.disconnect(self.index_changed)
            self.page.view.layout_changed.disconnect(self.viewport_changed)
            self.page.view.verticalScrollBar().valueChanged.disconnect(
                self.viewport_changed
            )
        self.page = page
        self.widget().setEnabled(page is not None)
        if page is None:
            self.state = None
            self.search.clear()
            self.show_counts({})
            return
        self.state = page.tags
        self.state.changed.connect(self.paint_filters)
        self.state.indexed_changed.connect(self.index_changed)
        page.view.layout_changed.connect(self.viewport_changed)
        page.view.verticalScrollBar().valueChanged.connect(self.viewport_changed)
        self.search.setText(self.state.query)
        self.scope.setCurrentIndex(self.state.scope)
        self.paint_filters()
        self.refresh()

    def invalidate(self):
        self.dirty = True
        if (
            self.scope.currentIndex() == 0
            and self.pending is None
            and not self.refresh_timer.isActive()
        ):
            self.refresh_timer.start(150)

    def change_site(self):
        self.all_counts = {}
        self.dirty = True
        self.refresh()

    def read_counts(self):
        if not self.pending.done():
            return
        self.cache_timer.stop()
        counts = self.pending.result()
        self.pending = None
        if self.request_site == self.host.site():
            self.all_counts = counts
        if self.scope.currentIndex() == 0:
            self.refresh()

    def index_changed(self):
        if self.scope.currentIndex() != 0 and not self.refresh_timer.isActive():
            self.refresh_timer.start(0)

    def viewport_changed(self):
        if self.scope.currentIndex() == 2 and not self.refresh_timer.isActive():
            self.refresh_timer.start(0)

    def refresh(self):
        self.refresh_timer.stop()
        if self.page is None or not self.isVisible():
            return
        scope = self.scope.currentIndex()
        if scope == 0:
            if self.dirty and self.pending is None:
                self.dirty = False
                self.request_site = self.host.site()
                self.pending = self.host.cache_pool.submit(
                    self.host.cache.tag_counts, self.request_site
                )
                self.cache_timer.start()
            counts = self.all_counts
        elif scope == 1:
            counts = {name: len(ids) for name, ids in self.state.index.items() if ids}
        else:
            counts = Counter()
            for number in self.page.view.visible_numbers():
                if number in self.state.indexed:
                    counts.update(self.state.by_number[number])
        self.show_counts(counts)

    def show_counts(self, counts):
        previous = self.counts
        self.counts = counts
        if counts == previous:
            return
        self.list.setSortingEnabled(False)
        for name in previous.keys() - counts.keys():
            self.list.takeItem(self.list.row(self.items.pop(name)))
        for name, count in counts.items():
            if name not in self.items:
                item = QListWidgetItem()
                item.setData(Qt.UserRole, name)
                self.items[name] = item
                self.list.addItem(item)
                item.setHidden(self.search.text().casefold() not in name.casefold())
            if previous.get(name) != count:
                self.paint_tag(name)
        self.list.setSortingEnabled(True)
        self.update_count()

    def find(self, text):
        if self.state is not None:
            self.state.query = text
        for name, item in self.items.items():
            item.setHidden(text.casefold() not in name.casefold())
        self.update_count()

    def update_count(self):
        count = len(self.items)
        if self.search.text():
            count = sum(not item.isHidden() for item in self.items.values())
        self.summary.setText(str(count))

    def paint_filters(self):
        active = self.state.active_names()
        for name in (self.active | active).intersection(self.items):
            self.paint_tag(name)
        self.active = active
        self.clear.setEnabled(bool(active))
        self.invert.setEnabled(bool(self.state.included or self.state.excluded))

    def paint_tag(self, name):
        item = self.items[name]
        caption = f"{name} ({self.counts[name]})"
        if name == self.state.exclusive:
            item.setText(caption + "  (exclusive)")
            item.setBackground(QColor("#654398"))
            item.setForeground(Qt.white)
        elif name in self.state.excluded:
            item.setText(caption + "  (excluded)")
            item.setBackground(QColor("#8e3038"))
            item.setForeground(Qt.white)
        elif name in self.state.included:
            item.setText(caption + "  (included)")
            item.setBackground(self.palette().brush(QPalette.Highlight))
            item.setForeground(self.palette().brush(QPalette.HighlightedText))
        else:
            item.setText(caption)
            item.setBackground(QBrush())
            item.setForeground(QBrush())
