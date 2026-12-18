from dataclasses import dataclass


@dataclass
class Torrent:
    title: str
    size: str
    seeds: str
    peers: str
    download: str | None
    cover: str | None
    number: int


@dataclass
class Listing:
    url: str
    rows: list
    pages: dict
    cleanup: dict
    account: str | None = None
