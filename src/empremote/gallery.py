from collections import deque
from functools import partial
from threading import Lock
from time import sleep
from urllib.parse import urlsplit

from gallery_dl import config, extractor
from gallery_dl.extractor.message import Message
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QListWidget, QListWidgetItem, QVBoxLayout

from .images import image
from .jobs import Job, stop_requested

_scan_lock = Lock()
IMAGE_TYPES = {"jpg", "jpeg", "jpe", "png", "gif", "webp", "bmp", "avif"}


def scan_links(links, *, report):
    pending = deque(dict.fromkeys(links))
    seen = set()
    results = {}
    with (
        _scan_lock,
        config.apply(
            [(("extractor",), "retries", 0), (("extractor",), "sleep-request", 1)]
        ),
    ):
        while pending:
            if stop_requested():
                return
            link = pending.popleft()
            if link in seen:
                continue
            seen.add(link)
            source = extractor.find(link)
            if source is not None and (
                source.category == "directlink"
                or source.subcategory in {"image", "gallery", "album", "post", "status"}
            ):
                report(
                    f"Scanning {source.category} on {urlsplit(link).hostname}",
                    len(seen) - 1,
                    len(seen) + len(pending),
                )
                if source.category != "directlink":
                    sleep(1)
                for kind, url, meta in source:
                    if stop_requested():
                        return
                    if kind == Message.Queue and url not in seen:
                        pending.append(url)
                    elif (
                        kind == Message.Url and meta["extension"].lower() in IMAGE_TYPES
                    ):
                        results[url] = None
            report(f"Found {len(results)} images", len(seen), len(seen) + len(pending))
    return list(results)


class Gallery(QListWidget):
    def __init__(self, window, number):
        super().__init__()
        self.number = number
        self.cache = window.cache
        self.background_images = window.background_images
        self.loader = Job(self, window.activity, background=True)
        self.timer = QTimer(self, singleShot=True, interval=140)
        self.timer.timeout.connect(self.load_visible)
        window.activity.stop_requested.connect(self.timer.stop)
        self.setViewMode(QListWidget.IconMode)
        self.setMovement(QListWidget.Static)
        self.setResizeMode(QListWidget.Adjust)
        self.setGridSize(QSize(170, 132))
        self.setIconSize(QSize(164, 126))
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.verticalScrollBar().valueChanged.connect(lambda: self.timer.start())
        self.itemDoubleClicked.connect(self.enlarge)
        self.pending = {}
        self.hide()

    def populate(self, urls):
        self.clear()
        self.pending = dict(enumerate(urls))
        for url in urls:
            item = QListWidgetItem(self)
            item.setData(Qt.UserRole, url)
            item.setSizeHint(QSize(168, 130))
            item.setFlags(Qt.NoItemFlags)
        self.setVisible(bool(urls))
        self.timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.timer.start()

    def load_visible(self):
        if not self.isVisible() or self.loader.isActive():
            return
        visible = [
            i
            for i in range(self.count())
            if self.visualItemRect(self.item(i)).intersects(self.viewport().rect())
        ]
        waiting = [i for i in visible if i in self.pending]
        if waiting:
            index = waiting[0]
            self.background_images.refresh()
            self.loader.start(
                "Preview images",
                partial(
                    image,
                    self.cache,
                    self.pending[index],
                    self.number,
                    len(visible) - len(waiting),
                    len(visible),
                ),
                partial(self.display, self.pending, index),
            )

    def display(self, pending, index, result):
        if pending is self.pending:
            del pending[index]
            data, _ = result
            pixmap = QPixmap()
            pixmap.loadFromData(data)
            item = self.item(index)
            item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            item.setIcon(
                QIcon(
                    pixmap.scaled(
                        self.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation
                    )
                )
            )
        self.timer.start()

    def enlarge(self, item):
        pixmap = QPixmap()
        pixmap.loadFromData(self.cache.thumbnail(item.data(Qt.UserRole)))
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Torrent {self.number}")
        layout = QVBoxLayout(dialog)
        label = QLabel()
        label.setPixmap(
            pixmap.scaled(
                self.screen().availableGeometry().size() * 0.8,
                Qt.KeepAspectRatio,
                Qt.SmoothTransformation,
            )
        )
        layout.addWidget(label)
        dialog.exec()
