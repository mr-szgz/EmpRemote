"""Review the unversioned cache and copy only explicitly selected records."""

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from .maintenance import legacy_path, sql_path
from .storage import decode

# Compare logical values shared by both schemas. Ordering and fetch time
# alone do not turn the same bookmark or cached payload into a conflict.
TABLES = {
    "thumbnails": ("Images", "source", "data"),
    "torrent_files": ("Torrent files", "source", "data"),
    "torrent_sources": ("Torrent listings", "site,id", "source,payload"),
    "details": ("Torrent details", "site,id", "payload"),
    "previews": ("Preview link sets", "source", "urls"),
    "torrents": ("Torrent records", "account,id", "title,size,seeds,peers,uploaded"),
    "bookmark_accounts": ("Bookmark accounts", "host", "account"),
    "bookmarks": ("Bookmarks", "account,id", "cover,download"),
    "collages": ("Collages", "account,page,position", "title,titles"),
}


@dataclass(frozen=True)
class Record:
    table: str
    key: tuple
    old: str
    current: str | None
    title: str


@dataclass
class Review:
    stamp: tuple
    items: list
    counts: dict
    unreviewed: set


def stamp(path):
    status = path.stat()
    return status.st_ino, status.st_size, status.st_mtime_ns


def values(db, table, schema):
    _, keys, fields = TABLES[table]
    digest = f"sha256(to_json(row({fields})))"
    if fields == "data":
        digest = "sha256(data)"
        if table == "torrent_files" and schema == "main":
            digest = "coalesce(lower(hex(digest)),sha256(data))"
    return {
        tuple(row[:-1]): row[-1]
        for row in db.execute(
            f"SELECT {keys},{digest} FROM {schema}.{table}"
        ).fetchall()
    }


def compare(db, path, report):
    names = {
        t
        for (t,) in db.execute(
            "SELECT table_name FROM duckdb_tables() WHERE database_name='prior'"
        ).fetchall()
    }
    items = []
    counts = {}
    titles = {}
    tables = [t for t in TABLES if t in names]
    for i, table in enumerate(tables, 1):
        report(f"Comparing {TABLES[table][0].lower()}", i - 1, len(tables))
        old = values(db, table, "prior")
        current = values(db, table, "main")
        if table == "torrents":
            titles = {
                (a, n): title
                for a, n, title in db.execute(
                    "SELECT account,id,title FROM prior.torrents"
                ).fetchall()
            }
        if table == "bookmark_accounts":
            accounts = dict(
                db.execute(
                    "SELECT host,account FROM prior.bookmark_accounts"
                ).fetchall()
            )
        counts[table] = len(old)
        for key, digest in old.items():
            if current.get(key) != digest:
                title = (
                    titles.get(key, "") if table in ("torrents", "bookmarks") else ""
                )
                if table == "bookmark_accounts":
                    title = accounts[key[0]]
                items.append(Record(table, key, digest, current.get(key), title))
    report("Compared legacy records", len(tables), len(tables))
    return Review(stamp(path), items, counts, names - TABLES.keys())


def with_dependencies(records, chosen):
    bookmarks = {r.key for r in chosen if r.table == "bookmarks" and r.current is None}
    accounts = {account for account, _ in bookmarks}
    return [
        r
        for r in records
        if r in chosen
        or (
            r.current is None
            and (
                (r.table == "torrents" and r.key in bookmarks)
                or (r.table == "bookmark_accounts" and r.title in accounts)
            )
        )
    ]


def review(cache, *, report):
    path = legacy_path(cache)
    with cache.cursor() as db:
        db.execute(f"ATTACH {sql_path(path)} AS prior (READ_ONLY)")
        result = compare(db, path, report)
        db.execute("DETACH prior")
    return result


def selected_rows(table, records):
    keys = TABLES[table][1].split(",")
    params = [[r.key[i] for r in records] for i in range(len(keys))]
    columns = ",".join(f"unnest(?) AS {k}" for k in keys)
    return (
        f"SELECT p.* FROM prior.{table} p JOIN (SELECT {columns}) USING ({','.join(keys)})",
        params,
    )


def import_rows(cache, db, table, records, report):
    query, params = selected_rows(table, records)
    label = TABLES[table][0].lower()
    report(f"Importing {label}", 0, len(records))
    if table == "torrent_files":
        for i, r in enumerate(records, 1):
            data = db.execute(
                "SELECT data FROM prior.torrent_files WHERE source=?", r.key
            ).fetchone()[0]
            cache.write_torrent(db, r.key[0], data, cache.torrent_storage)
            mode, payload = db.execute(
                "SELECT storage, coalesce(encoded,data) FROM torrent_files WHERE source=?",
                r.key,
            ).fetchone()
            raw = (
                cache.torrent_path(r.key[0]).read_bytes()
                if mode == "files"
                else decode(mode, payload)
            )
            assert sha256(raw).hexdigest() == r.old
            if i % 32 == 0:
                report("Importing torrent files", i, len(records))
    else:
        db.execute(f"INSERT INTO {table} BY NAME {query}", params)
        if table == "details":
            db.execute(
                f"""
                INSERT INTO detail_metadata (site,id,tags,cover,uploaded)
                SELECT site,id,json_extract(payload,'$.properties.Tags')::VARCHAR[],
                       json_extract_string(payload,'$.cover'),
                       json_extract_string(payload,'$.properties.Uploaded')
                FROM ({query})
            """,
                params,
            )
        if table == "torrent_sources":
            db.execute(
                f"""
                INSERT INTO poster_urls SELECT site,id,json_extract_string(payload,'$.cover')
                FROM ({query}) WHERE json_extract_string(payload,'$.cover') <> ''
            """,
                params,
            )
    report(f"Imported {label}", len(records), len(records))
    actual = values(db, table, "main")
    assert all(actual[r.key] == r.old for r in records)
    report(f"Verified {label}", len(records), len(records))


def migrate(cache, reviewed, chosen, *, report):
    path = legacy_path(cache)
    imports, conflicts = defaultdict(list), defaultdict(list)
    for r in chosen:
        (imports if r.current is None else conflicts)[r.table].append(r)
    archive = None
    with cache.cursor() as db, cache.write_lock, cache.torrent_lock:
        db.execute(f"ATTACH {sql_path(path)} AS prior (READ_ONLY)")
        current = compare(db, path, report)
        assert current.stamp == reviewed.stamp and set(chosen) <= set(current.items)
        if conflicts:
            archive = path.with_name(f"legacy-conflicts-{uuid4().hex}.duckdb")
            db.execute(f"ATTACH {sql_path(archive)} AS saved")
            for table, records in conflicts.items():
                query, params = selected_rows(table, records)
                db.execute(f"CREATE TABLE saved.{table} AS {query}", params)
                copied = values(db, table, "saved")
                assert copied == {r.key: r.old for r in records}
                report(
                    f"Saved conflicting {TABLES[table][0].lower()}",
                    len(records),
                    len(records),
                )
            db.execute("DETACH saved")
        db.begin()
        for table, records in imports.items():
            import_rows(cache, db, table, records, report)
        db.commit()
        report("Checking remaining legacy records")
        remaining = compare(db, path, report)
        db.execute("DETACH prior")
    cache.posters_cleared.emit()
    cache.tags_cleared.emit()
    cache.torrent_files_changed.emit()
    return remaining, archive


def retire(cache, verified, *, report):
    path = legacy_path(cache)
    with cache.cursor() as db, cache.write_lock, cache.torrent_lock:
        db.execute(f"ATTACH {sql_path(path)} AS prior (READ_ONLY)")
        current = compare(db, path, report)
        db.execute("DETACH prior")
        report("Removing reviewed legacy database")
        unchanged = (
            not current.unreviewed
            and current.counts == verified.counts
            and set(current.items) == set(verified.items)
            and stamp(path) == current.stamp == verified.stamp
        )
        assert unchanged
        if unchanged:
            path.unlink()
    return verified.stamp[1]
