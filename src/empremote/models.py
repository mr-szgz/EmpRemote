import re
from dataclasses import dataclass
from functools import cached_property

NO_ARTWORK = "/static/common/noartwork/noimage.png"


@dataclass
class Torrent:
    title: str
    size: str
    seeds: str
    peers: str
    download: str | None
    cover: str | None
    number: int
    uploaded: str | None = None
    snatched: bool | None = None
    grabbed: bool | None = None

    def __post_init__(self):
        if self.cover == NO_ARTWORK:
            self.cover = None

    @cached_property
    def size_mb(self):
        amount, unit = re.fullmatch(r"([\d,.]+)\s*(\w+)", self.size).groups()
        base = 1024 if "i" in unit else 1000
        exponent = ("B", "KB", "MB", "GB", "TB").index(unit.replace("i", ""))
        return float(amount.replace(",", "")) * base**exponent / 1_000_000


@dataclass
class Listing:
    url: str
    rows: list
    pages: dict
    account: str | None = None
