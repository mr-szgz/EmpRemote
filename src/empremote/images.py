from threading import Lock
from time import sleep
from urllib.parse import urlsplit
from urllib.request import urlopen

_download = Lock()


def image(cache, url, number, done, total, *, report):
    with _download:
        return read_image(cache, url, number, done, total, report)


def read_image(cache, url, number, done, total, report):
    data = cache.thumbnail(url)
    if data is not None:
        report(f"Cached thumbnail for torrent {number}", done + 1, total)
        return data, True
    report(f"GET {urlsplit(url).hostname} for torrent {number}", done, total)
    sleep(0.5)
    with urlopen(url, timeout=20) as response:
        data = response.read()
        report(f"HTTP {response.status} received {len(data):,} bytes", done + 1, total)
        cache.store_thumbnail(url, data)
        return data, False
