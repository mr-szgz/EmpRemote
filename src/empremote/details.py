import json
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from threading import Lock
from urllib.parse import parse_qs, urlsplit
from weakref import WeakValueDictionary

import libtorrent as lt

from .jobs import stop_requested
from .tracker import torrent_bytes

STATUS_LABELS = {True: "Yes", False: "No", None: "Unknown"}


def torrent_id(value):
    text = str(value).strip()
    if "?" in text:
        return int(parse_qs(urlsplit(text).query)["id"][0])
    return int(text)


@dataclass
class Details:
    number: int
    title: str
    cover: str | None
    properties: dict[str, str | list[str]]
    links: list
    description: str
    files: list


def external_links(sources, url, cover):
    host = urlsplit(url).hostname
    links = []
    for link in dict.fromkeys(sources):
        try:
            target = urlsplit(link)
        except ValueError:
            continue
        if (
            target.scheme in {"http", "https"}
            and target.hostname != host
            and link != cover
        ):
            links.append(link)
    return links


_lookups = WeakValueDictionary()
_lookups_lock = Lock()


def lookup(cache, site, number, *, report, refresh=False):
    result = read_torrent(cache, site, number, report, refresh=refresh)
    if result is not None:
        return result[0]


def read_torrent(cache, site, number, report, *, refresh=False):
    with _lookups_lock:
        lock = _lookups.setdefault((site, number), Lock())
    with lock:
        if stop_requested():
            return
        entry = cache.detail_source(site, number)
        if entry is None:
            report(f"Skipped torrent {number} (no download link)")
            return
        source, item, listing, parsed = entry
        if parsed is not None and not refresh:
            details = Details(**json.loads(parsed))
            update_listing(details.properties, item)
            report(f"Cached torrent details {number}")
            return details, True
        result = torrent_bytes(cache, site, number, source, item, report)
        if result is None or stop_requested():
            return
        data, cached = result
        try:
            details = torrent_details(data, site, number, item)
        except (RuntimeError, KeyError, ValueError, TypeError) as error:
            cache.discard_torrent(source)
            report(
                f"Skipped torrent {number} (invalid metadata, {type(error).__name__})"
            )
            return
        cache.store_details(
            site, number, asdict(details), listing=listing, digest=sha256(data).digest()
        )
        return details, cached


def file_size(size):
    if size < 1024:
        return f"{size} B"
    unit = (size.bit_length() - 1) // 10
    return f"{size / 1024**unit:.2f} {('B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB', 'EiB')[unit]}"


def description_markdown(text):
    text = re.sub(r"(?is)\[(img|imgnm|imgalt|thumb)(?:=[^\]]*)?\].*?\[/\1\]", "", text)
    text = re.sub(r"(?i)\[/?(?:br|tr|table|hr)\]", "\n", text)
    text = re.sub(r"(?i)\[/?td[^\]]*\]", " ", text)
    text = re.sub(r"(?i)\[/?b\]", "**", text)
    text = re.sub(r"(?i)\[/?i\]", "*", text)
    text = re.sub(r"\[/?[a-zA-Z]+(?:=[^\]]*)?\]", "", text)
    return "\n\n".join(line.strip() for line in text.splitlines() if line.strip())


def torrent_details(data, site, number, item):
    metadata = lt.bdecode(data)[b"metadata"]
    layout = lt.load_torrent_buffer(data).ti.layout()
    files = [
        [layout.file_path(i).replace("\\", "/"), file_size(layout.file_size(i))]
        for i in range(layout.num_files())
        if not layout.file_flags(i) & layout.flag_pad_file
    ]
    cover = item.cover if item is not None else None
    if not cover and b"cover url" in metadata:
        cover = metadata[b"cover url"].decode()
    description = metadata[b"description"].decode()
    urls = re.findall(r"""https?://[^\s<>\[\]"']+""", description)
    properties = {
        "ID": str(number),
        "Size": file_size(layout.size_on_disk()),
        "Tags": [tag.decode() for tag in metadata[b"taglist"]],
    }
    update_listing(properties, item)
    return Details(
        number,
        metadata[b"title"].decode(),
        cover,
        properties,
        external_links(urls, site, cover),
        description_markdown(description),
        files,
    )


def update_listing(properties, item):
    properties["Grabbed"] = STATUS_LABELS[item.grabbed if item is not None else None]
    properties["Snatched"] = STATUS_LABELS[item.snatched if item is not None else None]
    if item is not None:
        properties["Seeders"] = item.seeds
        properties["Leechers"] = item.peers
        if item.uploaded:
            properties["Uploaded"] = item.uploaded


def index_detail(cache, site, number, index, total, *, report):
    def progress(message):
        report(f"Torrent {number} - {message}", index, total)

    result = read_torrent(cache, site, number, progress)
    if result is None or stop_requested():
        return
    report(f"Indexed torrent {number}", index + 1, total)
    return result
