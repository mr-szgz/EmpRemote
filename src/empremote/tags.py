from collections import defaultdict

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPalette
from PySide6.QtWidgets import (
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


class Tags(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.included = set()
        self.excluded = set()
        self.exclusive = None
        self.index = defaultdict(set)
        self.indexed = set()
        self.items = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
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
        self.list.toggled.connect(self.toggle)
        self.clear.clicked.connect(self.clear_filters)
        self.invert.clicked.connect(self.swap)
        self.update_actions()

    def active_names(self):
        active = self.included | self.excluded
        if self.exclusive is not None:
            active.add(self.exclusive)
        return active

    def reset_index(self):
        self.list.clear()
        self.items.clear()
        self.index.clear()
        self.indexed.clear()
        self.update_items(self.active_names())

    def add_many(self, rows):
        changed = set()
        for number, names in rows:
            self.indexed.add(number)
            for name in names:
                if name:
                    self.index[name].add(number)
                    changed.add(name)
        self.update_items(changed)

    def update_items(self, changed):
        self.list.setSortingEnabled(False)
        for name in changed:
            if name not in self.items:
                item = QListWidgetItem()
                item.setData(Qt.UserRole, name)
                self.items[name] = item
                self.list.addItem(item)
                item.setHidden(self.search.text().casefold() not in name.casefold())
            self.paint_tag(name)
        self.list.setSortingEnabled(True)
        self.update_count()

    def find(self, text):
        for name, item in self.items.items():
            item.setHidden(text.casefold() not in name.casefold())
        self.update_count()

    def update_count(self):
        count = len(self.items)
        if self.search.text():
            count = sum(not item.isHidden() for item in self.items.values())
        self.summary.setText(str(count))

    def paint_tag(self, name):
        item = self.items[name]
        caption = f"{name} ({len(self.index[name])})"
        if name == self.exclusive:
            item.setText(caption + "  (exclusive)")
            item.setBackground(QColor("#654398"))
            item.setForeground(Qt.white)
        elif name in self.excluded:
            item.setText(caption + "  (excluded)")
            item.setBackground(QColor("#8e3038"))
            item.setForeground(Qt.white)
        elif name in self.included:
            item.setText(caption + "  (included)")
            item.setBackground(self.palette().brush(QPalette.Highlight))
            item.setForeground(self.palette().brush(QPalette.HighlightedText))
        else:
            item.setText(caption)
            item.setBackground(QBrush())
            item.setForeground(QBrush())

    def toggle(self, name, exclude=False):
        changed = {name}
        if name == self.exclusive:
            self.exclusive = None
            if exclude:
                self.excluded.add(name)
        elif name in self.excluded:
            self.excluded.remove(name)
            if not exclude:
                if self.exclusive is not None:
                    changed.add(self.exclusive)
                self.exclusive = name
        elif exclude or name in self.included:
            self.included.discard(name)
            self.excluded.add(name)
        else:
            self.included.add(name)
        self.apply(changed)

    def swap(self):
        self.included, self.excluded = self.excluded, self.included
        self.apply(self.included | self.excluded)

    def clear_filters(self):
        changed = self.active_names()
        self.exclusive = None
        self.included.clear()
        self.excluded.clear()
        self.apply(changed)

    def apply(self, names):
        active = self.active_names()
        for name in names:
            if not self.index[name] and name not in active:
                self.list.takeItem(self.list.row(self.items.pop(name)))
                del self.index[name]
            else:
                self.paint_tag(name)
        self.update_count()
        self.update_actions()
        self.changed.emit()

    def update_actions(self):
        active = bool(self.included or self.excluded)
        self.clear.setEnabled(active or self.exclusive is not None)
        self.invert.setEnabled(active)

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
