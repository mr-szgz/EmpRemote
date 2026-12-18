import re
from dataclasses import dataclass
from functools import cached_property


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
    cleanup: dict
    account: str | None = None
