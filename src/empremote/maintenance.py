"""Local database and updater maintenance."""

import re
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from .updates import version_key

INSTALLER = re.compile(
    r"EmpRemote-(?:Windows-x64-Setup-(\d+\.\d+\.\d+)\.exe|Setup-(\d+\.\d+\.\d+)\.pyz)"
)


@dataclass(frozen=True)
class Disk:
    size: int
    free: int

    @property
    def temporary(self):
        return self.size - self.free


def legacy_path(cache):
    return cache.path.with_name("empremote.duckdb")


def disk(db, path):
    free = db.execute("""
        SELECT free_blocks * block_size FROM pragma_database_size()
        WHERE database_name=current_database()
    """).fetchone()[0]
    return Disk(path.stat().st_size, free)


def installers(root):
    installed = version_key(version("empremote"))
    for folder in root.glob("update-*"):
        if (
            not folder.is_dir()
            or folder.is_symlink()
            or folder.is_junction()
            or any(folder.glob("*.part"))
        ):
            continue
        for path in folder.iterdir():
            match = INSTALLER.fullmatch(path.name)
            if (
                match
                and not path.is_symlink()
                and path.is_file()
                and version_key(match[match.lastindex]) < installed
            ):
                yield path


def inspect_disk(cache):
    with cache.cursor() as db:
        active = disk(db, cache.path)
    path = legacy_path(cache)
    legacy = None
    if path.is_file() and path != cache.path and not path.is_symlink():
        with duckdb.connect(str(path), read_only=True) as db:
            legacy = disk(db, path)
    files = list(installers(cache.path.parent))
    return active, legacy, len(files), sum(p.stat().st_size for p in files)


def remove_installers(cache, *, report):
    files = list(installers(cache.path.parent))
    recovered = 0
    for i, path in enumerate(files, 1):
        size = path.stat().st_size
        path.unlink()
        recovered += size
        report("Removing old installers", i, len(files))
    return recovered


def sql_path(path):
    return "'" + str(path).replace("'", "''") + "'"


def manifest(db, name):
    return db.execute(
        """
        SELECT table_name,sql FROM duckdb_tables() WHERE database_name=?
        UNION ALL SELECT index_name,sql FROM duckdb_indexes() WHERE database_name=?
        ORDER BY 1,2
    """,
        [name, name],
    ).fetchall()


def checksum(db, name, table):
    ident = table.replace('"', '""')
    return db.execute(
        f'SELECT count(*),sum(hash(t)),bit_xor(hash(t)) FROM {name}."{ident}" t'
    ).fetchone()


def rebuild(path, report):
    before = path.stat().st_size
    with TemporaryDirectory(dir=path.parent, prefix="compact-") as folder:
        target = Path(folder) / "rebuilt.duckdb"
        with duckdb.connect() as db:
            db.execute(f"ATTACH {sql_path(path)} AS original (READ_ONLY)")
            db.execute(f"ATTACH {sql_path(target)} AS rebuilt")
            report("Copying database")
            db.execute("COPY FROM DATABASE original TO rebuilt")
            db.execute("CHECKPOINT rebuilt")
            db.execute("DETACH rebuilt")
            db.execute(f"ATTACH {sql_path(target)} AS rebuilt (READ_ONLY)")
            report("Checking schema and indexes")
            verified = manifest(db, "original") == manifest(db, "rebuilt")
            tables = db.execute(
                "SELECT table_name FROM duckdb_tables() WHERE database_name='original' ORDER BY 1"
            ).fetchall()
            for i, (table,) in enumerate(tables, 1):
                verified &= checksum(db, "original", table) == checksum(
                    db, "rebuilt", table
                )
                report(f"Checked {table}", i, len(tables))
        assert verified
        if verified and target.stat().st_size < before:
            target.replace(path)
    return before, path.stat().st_size


def compact(cache, legacy, *, report):
    if legacy:
        return rebuild(legacy_path(cache), report)
    report("Waiting for cache operations")
    with cache.exclusive():
        before = cache.path.stat().st_size
        cache.db.execute("CHECKPOINT")
        cache.db.close()
        rebuild(cache.path, report)
        report("Reopening database")
        cache.open_database(cache.path)
        return before, cache.path.stat().st_size
