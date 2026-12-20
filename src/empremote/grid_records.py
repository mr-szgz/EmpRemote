"""Store display and download data in shared compressed blocks between page reads."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import batched
from zlib import compress, decompress

from .models import Torrent, size_in_mb

PAGE = 64


@dataclass(slots=True)
class Summary:
    number: int
    title: str
    size: str
    seeds: str
    cover: str | None
    uploaded: str | None
    snatched: bool | None
    grabbed: bool | None
    has_download: bool
    block: bytes
    offset: int

    @classmethod
    def pack(cls, row, block, offset):
        return cls(
            row.number,
            row.title.casefold(),
            row.size,
            row.seeds,
            row.cover,
            row.uploaded,
            row.snatched,
            row.grabbed,
            bool(row.download),
            block,
            offset,
        )

    @property
    def size_mb(self):
        return size_in_mb(self.size)

    def unpack(self):
        return self.expand(json.loads(decompress(self.block)))

    def expand(self, records):
        title, peers, download = records[self.offset]
        return Torrent(
            title,
            self.size,
            self.seeds,
            peers,
            download,
            self.cover,
            self.number,
            self.uploaded,
            self.snatched,
            self.grabbed,
        )


class PackedRows(Sequence):
    def __init__(self, entries):
        self.entries = entries

    @classmethod
    def pack(cls, rows):
        if isinstance(rows, cls):
            return rows
        entries = []
        for batch in batched(rows, PAGE):
            block = compress(
                json.dumps(
                    [(r.title, r.peers, r.download) for r in batch], ensure_ascii=False
                ).encode(),
                1,
            )
            entries.extend(Summary.pack(row, block, i) for i, row in enumerate(batch))
        return cls(entries)

    def append(self, row):
        self.entries.extend(self.pack([row]).entries)

    def __len__(self):
        return len(self.entries)

    def __eq__(self, other):
        return (
            isinstance(other, Sequence)
            and len(self) == len(other)
            and all(a == b for a, b in zip(self, other))
        )

    def __getitem__(self, i):
        if isinstance(i, slice):
            return list(PackedRows(self.entries[i]))
        return self.entries[i].unpack()

    def __iter__(self):
        block = None
        for entry in self.entries:
            if entry.block is not block:
                block = entry.block
                records = json.loads(decompress(block))
            yield entry.expand(records)
