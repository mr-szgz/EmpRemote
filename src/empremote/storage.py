"""Per-torrent encodings. DuckDB automatic compression uses the original data column."""

import gzip
from functools import partial
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import lz4.frame
import zstandard

DEFAULT_STORAGE = "zstd-1"


def raw(data):
    return data


def zstd_encode(data, *, level):
    return zstandard.ZstdCompressor(level=level).compress(data)


def zstd_decode(data):
    return zstandard.ZstdDecompressor().decompress(data)


def zip_encode(data):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr("cached.torrent", data)
    return stream.getvalue()


def zip_decode(data):
    with ZipFile(BytesIO(data)) as archive:
        return archive.read("cached.torrent")


STORAGE = {
    "zstd-1": ("Zstd 1", partial(zstd_encode, level=1), zstd_decode),
    "zstd-3": ("Zstd 3", partial(zstd_encode, level=3), zstd_decode),
    "lz4": ("LZ4", lz4.frame.compress, lz4.frame.decompress),
    "gzip-1": (
        "gzip 1",
        partial(gzip.compress, compresslevel=1, mtime=0),
        gzip.decompress,
    ),
    "gzip-6": (
        "gzip 6",
        partial(gzip.compress, compresslevel=6, mtime=0),
        gzip.decompress,
    ),
    "zip-6": ("ZIP Deflate 6", zip_encode, zip_decode),
    "raw": ("DuckDB uncompressed", raw, raw),
    "auto": ("DuckDB automatic", raw, raw),
    "files": ("Raw filesystem", raw, raw),
}


def encode(mode, data):
    return STORAGE[mode][1](data)


def decode(mode, data):
    return STORAGE[mode][2](data)
