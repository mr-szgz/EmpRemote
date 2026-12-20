from collections import deque
from http.client import HTTPException
from itertools import batched
from threading import Lock
from time import sleep
from urllib.parse import urlsplit

from gallery_dl import config, extractor
from gallery_dl.exception import GalleryDLException
from gallery_dl.extractor.message import Message
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QDialog, QLabel, QListWidget, QListWidgetItem, QVBoxLayout

from .details import lookup
from .images import image
from .jobs import queue_cleared, stop_requested

_scan_lock = Lock()
IMAGE_TYPES = {"jpg", "jpeg", "jpe", "png", "gif", "webp", "bmp", "avif"}


def resolve_links(cache, links, *, report, rescan=False):
    # A grid batch and the details pane may request the same scan together.
    if not rescan:
        cached = cache.previews(links)
        if cached is not None:
            return cached, 0
    with _scan_lock:
        if stop_requested():
            return
        if not rescan:
            cached = cache.previews(links)
            if cached is not None:
                return cached, 0
        result = scan_links(links, report=report)
        if stop_requested():
            return
        urls, skipped = result
        if not skipped:
            cache.store_previews(links, urls)
        return result


def fetch_linked_images(cache, site, rows, *, report):
    total = len(rows)
    for start, batch in enumerate(batched(rows, 128)):
        if queue_cleared() or stop_requested():
            return
        fetch_linked_batch(cache, site, batch, start * 128, total, report)


def fetch_linked_batch(cache, site, rows, start, total, report):
    metadata = cache.linked_metadata(site, [row.number for row in rows])
    missing = [row for row in rows if row.number not in metadata]
    if missing:
        stored = cache.source_ids(site, [row.number for row in missing])
        cache.store_sources(site, [row for row in missing if row.number not in stored])
    for done, row in enumerate(rows, start):
        if queue_cleared() or stop_requested():
            return
        number = row.number

        def progress(message, current=0, steps=0, *, number=number, done=done):
            report(f"Torrent {number} - {message}", done, total)

        if number in metadata:
            cover, links = metadata[number]
        else:
            details = lookup(cache, site, number, report=progress)
            if details is None:
                continue
            cover, links = details.cover, details.links
        if links:
            result = resolve_links(cache, links, report=progress)
            if stop_requested() or queue_cleared():
                return
            urls, _ = result
            cached = cache.cached_images(urls)
            for index, url in enumerate(urls):
                if queue_cleared() or stop_requested():
                    return
                if url != cover and url not in cached:
                    image(
                        cache,
                        url,
                        number,
                        index,
                        len(urls),
                        report=progress,
                        linked=True,
                    )
        report(f"Processed torrent {number}", done + 1, total)


def scan_links(links, *, report):
    pending = deque(dict.fromkeys(links))
    seen = set()
    results = {}
    skipped = 0
    with config.apply(
        [(("extractor",), "retries", 0), (("extractor",), "sleep-request", 1)]
    ):
        while pending:
            if queue_cleared():
                skipped += len(pending)
                break
            if stop_requested():
                return
            link = pending.popleft()
            if link in seen:
                continue
            seen.add(link)
            try:
                scan_link(link, seen, pending, results, report)
            except (
                GalleryDLException,
                HTTPException,
                OSError,
                ValueError,
                KeyError,
            ) as error:
                skipped += 1
                report(
                    f"Skipped link {len(seen)} ({type(error).__name__})",
                    len(seen),
                    len(seen) + len(pending),
                )
            report(f"Found {len(results)} images", len(seen), len(seen) + len(pending))
    return list(results), skipped


def scan_link(link, seen, pending, results, report):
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
            elif kind == Message.Url and meta["extension"].lower() in IMAGE_TYPES:
                results[url] = None


class Gallery(QListWidget):
    def __init__(self, window, number):
        super().__init__()
        self.number = number
        self.cache = window.cache
        self.setViewMode(QListWidget.IconMode)
        self.setMovement(QListWidget.Static)
        self.setResizeMode(QListWidget.Adjust)
        self.setGridSize(QSize(170, 132))
        self.setIconSize(QSize(164, 126))
        self.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.itemDoubleClicked.connect(self.enlarge)
        self.hide()

    def reset_images(self):
        self.clear()
        self.hide()

    def display(self, url, pixmap):
        item = QListWidgetItem(self)
        item.setData(Qt.UserRole, url)
        item.setSizeHint(QSize(168, 130))
        self.show()
        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        item.setIcon(
            QIcon(
                pixmap.scaled(
                    self.iconSize(), Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        )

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
