from http.client import HTTPException
from threading import Lock
from time import sleep
from urllib.parse import urlsplit
from urllib.request import urlopen
from weakref import WeakValueDictionary

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage

from .jobs import stop_requested

# Maximum long edge in pixels and WebP quality.
IMAGE_PRESETS = {
    "Best": (2560, 92),
    "High": (1920, 85),
    "Medium": (1280, 75),
    "Low": (832, 60),
    "Smallest": (512, 45),
}

_downloads = WeakValueDictionary()
_downloads_lock = Lock()


def cover_orientation(cover):
    ratio = cover.width() / cover.height()
    return "Landscape" if ratio >= 1 else "Portrait"


def encode_image(source, preset):
    limit, quality = IMAGE_PRESETS[preset]
    if max(source.width(), source.height()) > limit:
        source = source.scaled(
            limit, limit, Qt.KeepAspectRatio, Qt.SmoothTransformation
        )
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    saved = source.save(buffer, "WEBP", quality)
    assert saved
    return bytes(buffer.data())


def image(cache, url, number, done, total, *, report, linked=False):
    with _downloads_lock:
        lock = _downloads.setdefault(url, Lock())
    with lock:
        return read_image(cache, url, number, done, total, report, linked)


def read_image(cache, url, number, done, total, report, linked):
    entry = cache.image_entry(url)
    minimum = cache.linked_kb * 1024 if linked else 0
    if entry is not None and (not minimum or entry[1] is not None):
        data, original_size = entry
        if minimum and original_size < minimum:
            return
        report(f"Cached thumbnail for torrent {number}", done + 1, total)
        return data, True
    sleep(0.5)
    if stop_requested():
        return
    try:
        report(f"GET {urlsplit(url).hostname} for torrent {number}", done, total)
        with urlopen(url, timeout=20) as response:
            data = response.read()
    except (OSError, HTTPException, ValueError) as error:
        report(
            f"Skipped image for torrent {number} ({type(error).__name__})",
            done + 1,
            total,
        )
        return
    received = len(data)
    if linked and received < cache.linked_kb * 1024:
        report(f"Skipped small linked image ({received:,} bytes)", done + 1, total)
        return
    source = QImage.fromData(data)
    if source.isNull():
        report(f"Skipped invalid image for torrent {number}", done + 1, total)
        return
    data = encode_image(source, cache.image_quality)
    report(
        f"HTTP {response.status} received {received:,} bytes, WebP {len(data):,} bytes",
        done + 1,
        total,
    )
    cache.store_thumbnail(url, data, received)
    return data, False
