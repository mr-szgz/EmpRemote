import re
from collections import defaultdict
from itertools import islice
from urllib.parse import urlsplit

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage

from .cache import key
from .models import NO_ARTWORK


def fingerprint(data):
    image = QImage.fromData(data)
    if image.isNull():
        return None
    small = image.scaled(16, 16, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    luminance = small.convertToFormat(QImage.Format_Grayscale8)
    gray = bytes(luminance.constBits())
    if max(gray) - min(gray) < 16:
        return None
    mean = sum(gray) / 256
    bits = 0
    for value in gray:
        bits = (bits << 1) | (value > mean)
    color = small.scaled(1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return bits.to_bytes(32) + bytes(color.pixelColor(0, 0).getRgb()[:3])


def similar(a, b):
    distance = (int.from_bytes(a[:32]) ^ int.from_bytes(b[:32])).bit_count()
    return distance <= 7 and all(abs(x - y) <= 12 for x, y in zip(a[32:], b[32:]))


def poster_ids(cache, site):
    with cache.db.cursor() as db:
        return {
            n
            for (n,) in db.execute(
                "SELECT id FROM torrent_sources WHERE site=? AND payload IS NOT NULL",
                [site],
            ).fetchall()
        }


def read_posters(cache, site, numbers):
    with cache.db.cursor() as db:
        rows = db.execute(
            """
            SELECT s.id, coalesce(p.url,
                                  json_extract_string(d.payload,'$.cover')),
                   json_extract_string(s.payload,'$.title'), json_extract_string(s.payload,'$.size'),
                   json_extract_string(d.payload,'$.properties.Tags')
            FROM torrent_sources s LEFT JOIN details d USING (site,id)
            LEFT JOIN poster_urls p USING (site,id)
            WHERE s.site=? AND s.payload IS NOT NULL
              AND s.id IN (SELECT unnest(?))
        """,
            [site, numbers],
        ).fetchall()
        covers = {}
        for n, url, title, size, tags in rows:
            if not url or urlsplit(url).path == NO_ARTWORK:
                continue
            label = title
            if size:
                label += f" ({size})"
            if tags:
                resolution = re.search(r"(?i)\b(?:\d{3,4}p|[48]k)\b", tags)
                if resolution and resolution[0].lower() not in title.lower():
                    label += " " + resolution[0]
            covers[n] = url, label
        sources = {key(url) for url, _ in covers.values()}
        hashes = dict(
            db.execute(
                "SELECT source,fingerprint FROM poster_hashes WHERE source IN (SELECT unnest(?))",
                [list(sources)],
            ).fetchall()
        )
        missing = list(sources - hashes.keys())
        for start in range(0, len(missing), 32):
            images = db.execute(
                "SELECT source,data FROM thumbnails WHERE source IN (SELECT unnest(?))",
                [missing[start : start + 32]],
            ).fetchall()
            for source, data in images:
                value = fingerprint(data)
                with cache.write_lock:
                    db.execute(
                        """
                        INSERT INTO poster_hashes
                        SELECT source, ? FROM thumbnails WHERE source=? AND data=?
                        ON CONFLICT DO NOTHING
                    """,
                        [value, source, data],
                    )
                hashes[source] = value
    return {n: (url, hashes.get(key(url)), label) for n, (url, label) in covers.items()}


class Related(QObject):
    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.timer = QTimer(self, interval=30, singleShot=True)
        self.timer.timeout.connect(self.update)
        self.future = None
        window.cache.posters_changed.connect(self.queue)
        window.cache.thumbnail_changed.connect(self.image_changed)
        window.cache.posters_cleared.connect(self.reset)
        window.host.currentTextChanged.connect(self.reset)
        self.reset()

    def reset(self):
        self.site = self.window.site()
        self.records = {}
        self.urls = defaultdict(set)
        self.bands = defaultdict(set)
        self.members = defaultdict(set)
        self.neighbors = defaultdict(set)
        self.pending = set()
        self.backfill = set()
        self.full = True
        self.changed.emit()
        self.timer.start()

    def queue(self, site, numbers):
        if site == self.site:
            self.pending.update(numbers)
            if not self.timer.isActive():
                self.timer.start()

    def image_changed(self, url):
        self.queue(self.site, self.urls.get(url, ()))
        if self.future is not None:
            self.arrivals.add(url)

    def update(self):
        if self.future is not None:
            if not self.future.done():
                self.timer.start()
                return
            result = self.future.result()
            self.future = None
            if not self.full:
                if self.batch is None:
                    self.backfill = result
                else:
                    self.apply(result)
                    for url in self.arrivals:
                        self.pending.update(self.urls.get(url, ()))
        if self.full:
            self.batch = None
            self.full = False
            self.arrivals = set()
            self.future = self.window.cache_pool.submit(
                poster_ids, self.window.cache, self.site
            )
        elif self.pending or self.backfill:
            # Yield the shared cache worker between chunks and prioritize fresh covers.
            self.batch = list(islice(self.pending or self.backfill, 128))
            self.pending.difference_update(self.batch)
            self.backfill.difference_update(self.batch)
            self.arrivals = set()
            self.future = self.window.cache_pool.submit(
                read_posters, self.window.cache, self.site, self.batch
            )
        if self.future is not None:
            self.timer.start()

    def groups(self, number):
        if number in self.records:
            value = self.records[number][1]
            if value:
                yield self.members[value]
                for neighbor in self.neighbors[value]:
                    yield self.members[neighbor]

    def count(self, number):
        return sum(len(group) - (number in group) for group in self.groups(number))

    def matches(self, number):
        return {n for group in self.groups(number) for n in group if n != number}

    def remove(self, n):
        url, value, _ = self.records.pop(n)
        self.urls[url].remove(n)
        if not self.urls[url]:
            del self.urls[url]
        if not value:
            return
        self.members[value].remove(n)
        if self.members[value]:
            return
        del self.members[value]
        for other in self.neighbors.pop(value, ()):
            self.neighbors[other].remove(value)
        for band in bands(value):
            self.bands[band].remove(value)
            if not self.bands[band]:
                del self.bands[band]

    def apply(self, rows):
        changed = False
        for n in self.batch:
            if self.records.get(n) == rows.get(n):
                continue
            changed = True
            if n in self.records:
                self.remove(n)
            if n not in rows:
                continue
            self.records[n] = rows[n]
            url, value, _ = rows[n]
            self.urls[url].add(n)
            if not value:
                continue
            if value not in self.members:
                candidates = set()
                for band in bands(value):
                    candidates.update(self.bands[band])
                    self.bands[band].add(value)
                for other in candidates:
                    if similar(value, other):
                        self.neighbors[value].add(other)
                        self.neighbors[other].add(value)
            self.members[value].add(n)
        if changed:
            self.changed.emit()


def bands(value):
    # At most seven flipped bits leave at least one of eight bands intact.
    for offset in range(0, 32, 4):
        yield offset, value[offset : offset + 4]
