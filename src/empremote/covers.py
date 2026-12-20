from collections import OrderedDict

from PySide6.QtCore import QByteArray, QDataStream, QObject, Qt, Signal
from PySide6.QtGui import QImage, QImageReader

MIB = 1024**2


def decode_cover(data):
    image = QImage.fromData(data)
    if image.width() > 416:
        image = image.scaledToWidth(416, Qt.SmoothTransformation)
    return image


def read_covers(cache, urls, decode):
    results = {}
    for url, data in cache.thumbnails(urls).items():
        if url in decode:
            image = decode_cover(data)
            results[url] = image.size(), image
        else:
            # QDataStream owns a native QBuffer. A Python-created device can
            # reacquire the GIL while Qt holds the image plugin lock during paint.
            stream = QDataStream(QByteArray(data))
            results[url] = QImageReader(stream.device()).size(), None
    return results


class CoverCache(QObject):
    changed = Signal()
    cleared = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.images = OrderedDict()
        self.used = 0
        self.generation = 0
        self.set_limit(window.settings.value("imageMemoryMiB", 128, type=int))

    def set_limit(self, mib):
        self.limit = mib
        self.trim()
        self.changed.emit()

    def trim(self):
        while self.used > self.limit * MIB:
            _, image = self.images.popitem(last=False)
            self.used -= image.sizeInBytes()

    def get(self, url):
        if url in self.images:
            self.images.move_to_end(url)
            return self.images[url]

    def add(self, url, image, visible):
        if self.get(url) is None:
            self.images[url] = image
            self.used += image.sizeInBytes()
            if self.used > self.limit * MIB:
                for key in visible:
                    self.get(key)
            self.trim()
            self.changed.emit()

    def clear(self):
        self.generation += 1
        self.images.clear()
        self.used = 0
        self.cleared.emit()
        self.changed.emit()
