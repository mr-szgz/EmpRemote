import json
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from threading import Condition, Lock
from urllib.parse import urljoin

import duckdb
from platformdirs import user_cache_path
from PySide6.QtCore import QObject, Signal

from . import APP
from .jobs import queue_cleared, stop_requested
from .models import NO_ARTWORK, Torrent
from .storage import DEFAULT_STORAGE, decode, encode

# Bump when the table layout or serialized payloads change incompatibly.
CACHE_SCHEMA_VERSION = 2
DEFAULT_MEMORY_GIB = 4
DEFAULT_LINKED_KB = 10


def cache_path():
    return (
        user_cache_path(APP, appauthor=False, ensure_exists=True)
        / f"empremote-v{CACHE_SCHEMA_VERSION}.duckdb"
    )


def key(url):
    return sha256(url.encode()).hexdigest()


def listing_key(source, item):
    fields = [source]
    if item is not None:
        fields.extend((item.download, item.cover, item.uploaded))
    return sha256(json.dumps(fields).encode()).digest()


# Payload sizes exclude DuckDB indexes and unused storage blocks.
CACHES = {
    "thumbnails": ("Images", "octet_length(data)"),
    "torrent_sources": ("Torrent listings", "octet_length(encode(payload))"),
    "torrent_files": ("Torrent files", "coalesce(stored_size,octet_length(data))"),
    "torrents": ("Torrent records", "octet_length(encode(to_json(torrents)))"),
    "bookmarks": ("Bookmarks", "octet_length(encode(to_json(bookmarks)))"),
    "notifications": ("Notifications", "octet_length(encode(to_json(notifications)))"),
    "collages": ("Collages", "octet_length(encode(to_json(collages)))"),
    "details": ("Torrent details", "octet_length(encode(payload))"),
    "previews": ("Preview link sets", "octet_length(encode(to_json(urls)))"),
}


class Cache(QObject):
    torrent_files_changed = Signal()
    posters_changed = Signal(str, object)
    thumbnail_changed = Signal(str)
    posters_cleared = Signal()
    sources_changed = Signal()
    statuses_changed = Signal(str, object)
    tags_changed = Signal(str, int, object)
    tags_cleared = Signal()

    def __init__(
        self,
        path,
        minutes=60,
        *,
        image_quality="Medium",
        linked_kb=DEFAULT_LINKED_KB,
        torrent_storage=DEFAULT_STORAGE,
        memory_gib=DEFAULT_MEMORY_GIB,
        startup=None,
    ):
        super().__init__()
        self.path = Path(path)
        self.admission = Lock()
        self.idle = Condition()
        self.users = 0
        self.write_lock = Lock()
        self.torrent_lock = Lock()
        self.torrent_storage = torrent_storage
        if path != ":memory:":
            self.torrent_folder = Path(path).with_suffix(".torrents")
        self.minutes = minutes
        self.image_quality = image_quality
        self.linked_kb = linked_kb
        self.memory_gib = memory_gib
        if startup:
            startup.run(self.open_database, path)
        else:
            self.open_database(path)

    @contextmanager
    def cursor(self):
        # Count live cursors without serializing normal DuckDB operations.
        with self.admission, self.idle:
            self.users += 1
        with ExitStack() as scope:
            scope.callback(self.release_cursor)
            with self.db.cursor() as db:
                yield db

    def release_cursor(self):
        with self.idle:
            self.users -= 1
            self.idle.notify_all()

    @contextmanager
    def exclusive(self):
        with self.admission:
            with self.idle:
                self.idle.wait_for(lambda: self.users == 0)
            yield

    def open_database(self, path):
        # The no-profile cache lives entirely in memory and cannot spill to disk.
        config = {} if path == ":memory:" else {"memory_limit": f"{self.memory_gib}GiB"}
        self.db = duckdb.connect(str(path), config=config)
        if path == ":memory:":
            self.db.execute("SET temp_directory = ''")
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS previews (source VARCHAR PRIMARY KEY,urls VARCHAR[],fetched TIMESTAMP);
            CREATE TABLE IF NOT EXISTS details (
                site VARCHAR,id BIGINT,payload VARCHAR,fetched TIMESTAMP,PRIMARY KEY(site,id)
            );
            CREATE TABLE IF NOT EXISTS thumbnails (source VARCHAR PRIMARY KEY, data BLOB);
            ALTER TABLE thumbnails ADD COLUMN IF NOT EXISTS original_size BIGINT;
            CREATE TABLE IF NOT EXISTS poster_hashes (source VARCHAR PRIMARY KEY, fingerprint BLOB);
            CREATE TABLE IF NOT EXISTS torrent_files (source VARCHAR PRIMARY KEY, data BLOB);
            CREATE TABLE IF NOT EXISTS torrents (
                account VARCHAR, id BIGINT, title VARCHAR, size VARCHAR,
                seeds VARCHAR, peers VARCHAR, uploaded VARCHAR, PRIMARY KEY(account,id)
            );
            CREATE TABLE IF NOT EXISTS bookmarks (
                account VARCHAR, page INTEGER, position INTEGER, id BIGINT,
                cover VARCHAR, download VARCHAR, PRIMARY KEY(account,id)
            );
            ALTER TABLE bookmarks ADD COLUMN IF NOT EXISTS snatched BOOLEAN;
            ALTER TABLE bookmarks ADD COLUMN IF NOT EXISTS grabbed BOOLEAN;
            CREATE TABLE IF NOT EXISTS bookmark_accounts (
                host VARCHAR PRIMARY KEY, account VARCHAR
            );
            CREATE TABLE IF NOT EXISTS notifications (
                account VARCHAR, position INTEGER, filter_name VARCHAR,
                payload VARCHAR, clear_link VARCHAR, PRIMARY KEY(account,position)
            );
            CREATE TABLE IF NOT EXISTS collages (
                account VARCHAR, page INTEGER, position INTEGER, title VARCHAR,
                titles VARCHAR[], PRIMARY KEY(account,page,position)
            );
            CREATE TABLE IF NOT EXISTS torrent_sources (
                site VARCHAR, id BIGINT, source VARCHAR, payload VARCHAR, PRIMARY KEY(site,id)
            );
        """)
        tables = self.db.execute("SHOW TABLES").fetchall()
        if "digest" not in self.db.table("torrent_files").columns:
            self.db.execute("ALTER TABLE torrent_files ADD COLUMN digest BLOB")
        if "storage" not in self.db.table("torrent_files").columns:
            self.db.execute("""
                ALTER TABLE torrent_files ADD COLUMN storage VARCHAR DEFAULT 'auto';
                ALTER TABLE torrent_files ADD COLUMN encoded BLOB USING COMPRESSION uncompressed;
                ALTER TABLE torrent_files ADD COLUMN stored_size BIGINT;
            """)
        if ("detail_metadata",) not in tables:
            self.db.execute("""
                CREATE TABLE detail_metadata (
                    site VARCHAR, id BIGINT, tags VARCHAR[], cover VARCHAR, uploaded VARCHAR,
                    listing_key BLOB, file_digest BLOB, PRIMARY KEY(site,id)
                );
                INSERT INTO detail_metadata (site,id,tags,cover,uploaded)
                SELECT site,id,json_extract(payload,'$.properties.Tags')::VARCHAR[],
                       json_extract_string(payload,'$.cover'),
                       json_extract_string(payload,'$.properties.Uploaded')
                FROM details;
            """)
        if ("poster_urls",) not in tables:
            self.db.execute("""
                CREATE TABLE poster_urls (
                    site VARCHAR, id BIGINT, url VARCHAR, PRIMARY KEY(site,id)
                );
                INSERT INTO poster_urls
                SELECT site,id,json_extract_string(payload,'$.cover') FROM torrent_sources
                WHERE json_extract_string(payload,'$.cover') <> '';
            """)

    def set_memory_limit(self, gib):
        with self.cursor() as db, self.write_lock:
            db.execute("SET memory_limit = ?", [f"{gib}GiB"])
        self.memory_gib = gib

    def store_sources(self, site, rows):
        sources = {row.number: row for row in rows if row.download}
        if not sources:
            return
        with self.cursor() as db, self.write_lock:
            db.execute(
                """
                INSERT INTO torrent_sources
                SELECT ?, unnest(?), unnest(?), unnest(?)
                ON CONFLICT (site, id) DO UPDATE SET payload = json_merge_patch(
                    excluded.payload, json_object(
                        'grabbed', coalesce(json_extract(excluded.payload, '$.grabbed')::BOOLEAN,
                                            json_extract(torrent_sources.payload, '$.grabbed')::BOOLEAN),
                        'snatched', coalesce(json_extract(excluded.payload, '$.snatched')::BOOLEAN,
                                             json_extract(torrent_sources.payload, '$.snatched')::BOOLEAN)
                    ))
                WHERE torrent_sources.payload IS DISTINCT FROM excluded.payload
            """,
                [
                    site,
                    list(sources),
                    [key(urljoin(site, row.download)) for row in sources.values()],
                    [json.dumps(asdict(row)) for row in sources.values()],
                ],
            )

            # Table listings omit the cover (""). Only artwork-bearing listings
            # can replace an existing association or declare no artwork (None).
            posters = {n: row.cover for n, row in sources.items() if row.cover != ""}
            if posters:
                db.execute(
                    """INSERT INTO poster_urls SELECT ?, unnest(?), unnest(?)
                       ON CONFLICT (site,id) DO UPDATE SET url=excluded.url
                       WHERE poster_urls.url IS DISTINCT FROM excluded.url""",
                    [site, list(posters), list(posters.values())],
                )
        statuses = {
            number: (row.snatched, row.grabbed)
            for number, row in sources.items()
            if row.snatched is not None or row.grabbed is not None
        }
        if statuses:
            self.statuses_changed.emit(site, statuses)
        self.sources_changed.emit()
        self.posters_changed.emit(site, list(sources))

    def missing_covers(self, site, *, report):
        with self.cursor() as db:
            return db.execute(
                """
                WITH covers AS (
                    SELECT s.id, d.id IS NULL AS unknown,
                           coalesce(nullif(nullif(json_extract_string(s.payload, '$.cover'), ''), $blank),
                                    nullif(nullif(json_extract_string(d.payload, '$.cover'), ''), $blank)) AS url
                    FROM torrent_sources s LEFT JOIN details d USING (site, id)
                    WHERE s.site=$site
                )
                SELECT id, url FROM covers
                WHERE (url IS NULL AND unknown)
                   OR (url IS NOT NULL AND NOT EXISTS (
                       SELECT 1 FROM thumbnails WHERE source=sha256(url)
                   ))
                ORDER BY id
                """,
                {"site": site, "blank": NO_ARTWORK},
            ).fetchall()

    def source_ids(self, site, numbers):
        with self.cursor() as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT id FROM torrent_sources WHERE site=? AND id IN (SELECT unnest(?))",
                    [site, numbers],
                ).fetchall()
            }

    def mark_grabbed(self, site, number):
        with self.cursor() as db, self.write_lock:
            db.execute(
                """
                UPDATE torrent_sources SET payload = json_merge_patch(
                    payload, '{"grabbed":true}'
                ) WHERE site=? AND id=?
                """,
                [site, number],
            )
        self.statuses_changed.emit(site, {number: (None, True)})

    def source_statuses(self, site, numbers):
        with self.cursor() as db:
            return db.execute(
                """
                SELECT id, json_extract(payload, '$.snatched')::BOOLEAN,
                       json_extract(payload, '$.grabbed')::BOOLEAN
                FROM torrent_sources WHERE site=? AND id IN (SELECT unnest(?))
                """,
                [site, numbers],
            ).fetchall()

    def torrent_source(self, site, number):
        with self.cursor() as db:
            row = db.execute(
                "SELECT source,payload FROM torrent_sources WHERE site=? AND id=?",
                [site, number],
            ).fetchone()
        if row is None:
            return
        source, payload = row
        return source, Torrent(**json.loads(payload)) if payload is not None else None

    def detail_source(self, site, number):
        with self.cursor() as db:
            row = db.execute(
                """
                SELECT s.source, s.payload, m.listing_key, d.payload
                FROM torrent_sources s
                LEFT JOIN torrent_files f ON f.source=s.source
                LEFT JOIN detail_metadata m ON m.site=s.site AND m.id=s.id AND m.file_digest=f.digest
                LEFT JOIN details d ON d.site=m.site AND d.id=m.id
                WHERE s.site=? AND s.id=?
            """,
                [site, number],
            ).fetchone()
        if row is not None:
            source, payload, saved, parsed = row
            item = Torrent(**json.loads(payload)) if payload is not None else None
            current = listing_key(source, item)
            return source, item, current, parsed if saved == current else None

    def thumbnail(self, url):
        entry = self.image_entry(url)
        if entry is not None:
            return entry[0]

    def image_entry(self, url):
        with self.cursor() as db:
            return db.execute(
                "SELECT data,original_size FROM thumbnails WHERE source=?", [key(url)]
            ).fetchone()

    def thumbnails(self, urls):
        sources = {key(url): url for url in urls}
        with self.cursor() as db:
            return {
                sources[source]: data
                for source, data in db.execute(
                    "SELECT source,data FROM thumbnails WHERE source IN (SELECT unnest(?))",
                    [list(sources)],
                ).fetchall()
            }

    def store_thumbnail(self, url, data, original_size=None):
        with self.cursor() as db, self.write_lock:
            db.execute(
                "INSERT OR REPLACE INTO thumbnails VALUES (?,?,?)",
                [key(url), data, original_size],
            )
            db.execute("DELETE FROM poster_hashes WHERE source=?", [key(url)])
        self.thumbnail_changed.emit(url)

    def torrent_path(self, source):
        return self.torrent_folder / f"{key(source)}.torrent"

    def torrent_by_key(self, source):
        with self.cursor() as db, self.torrent_lock:
            row = db.execute(
                "SELECT storage, coalesce(encoded,data), digest FROM torrent_files WHERE source=?",
                [source],
            ).fetchone()
            if row is None:
                return
            mode, data, digest = row
            if mode == "files":
                return self.torrent_path(source).read_bytes()
            if digest is None:
                db.execute(
                    "UPDATE torrent_files SET digest=? WHERE source=?",
                    [sha256(data).digest(), source],
                )
        return decode(mode, data)

    def write_torrent(self, db, source, data, mode):
        payload = encode(mode, data)
        raw = encoded = None
        if mode == "auto":
            raw = payload
        elif mode == "files":
            self.torrent_folder.mkdir(exist_ok=True)
            path = self.torrent_path(source)
            staging = path.with_suffix(".tmp")
            staging.write_bytes(payload)
            staging.replace(path)
        else:
            encoded = payload
        db.execute(
            """INSERT OR REPLACE INTO torrent_files
               (source,data,digest,storage,encoded,stored_size) VALUES (?,?,?,?,?,?)""",
            [source, raw, sha256(data).digest(), mode, encoded, len(payload)],
        )

    def store_torrent_by_key(self, source, data):
        mode = self.torrent_storage
        with self.cursor() as db, self.torrent_lock:
            previous = db.execute(
                "SELECT storage FROM torrent_files WHERE source=?", [source]
            ).fetchone()
            self.write_torrent(db, source, data, mode)
            if previous == ("files",) and mode != "files":
                self.torrent_path(source).unlink()
        self.torrent_files_changed.emit()

    def discard_torrent(self, source):
        with self.cursor() as db, self.torrent_lock:
            previous = db.execute(
                "DELETE FROM torrent_files WHERE source=? RETURNING storage", [source]
            ).fetchone()
            if previous == ("files",):
                self.torrent_path(source).unlink()
        self.torrent_files_changed.emit()

    def migration_needed(self):
        with self.cursor() as db:
            return db.execute(
                "SELECT EXISTS (SELECT 1 FROM torrent_files WHERE storage<>?)",
                [self.torrent_storage],
            ).fetchone()[0]

    def migrate_torrents(self, *, report):
        mode = self.torrent_storage
        with self.cursor() as db:
            sources = db.execute(
                "SELECT source FROM torrent_files WHERE storage<>?", [mode]
            ).fetchall()
            # Small transactions release the torrent lock between batches.
            for start in range(0, len(sources), 16):
                if queue_cleared() or stop_requested():
                    break
                batch = sources[start : start + 16]
                with self.torrent_lock:
                    db.begin()
                    files = []
                    for (source,) in batch:
                        row = db.execute(
                            "SELECT storage, coalesce(encoded,data) FROM torrent_files WHERE source=? AND storage<>?",
                            [source, mode],
                        ).fetchone()
                        if row is None:
                            continue
                        current, payload = row
                        if current == "files":
                            path = self.torrent_path(source)
                            data = path.read_bytes()
                            files.append(path)
                        else:
                            data = decode(current, payload)
                        self.write_torrent(db, source, data, mode)
                    db.commit()
                    for path in files:
                        path.unlink()
                report("Migrating torrent files", start + len(batch), len(sources))
        self.torrent_files_changed.emit()
        return self.measure(report=report)

    def store_notifications(self, listing):
        rows = [(name, row) for name, group in listing.rows for row in group]
        with self.cursor() as db, self.write_lock:
            db.begin()
            db.execute(
                "DELETE FROM notifications WHERE split_part(account,'/',1)=?",
                [listing.account.split("/")[0]],
            )
            if rows:
                db.execute(
                    """
                    INSERT INTO notifications
                    SELECT ?, unnest(?), unnest(?), unnest(?), unnest(?)
                    """,
                    [
                        listing.account,
                        list(range(len(rows))),
                        [name for name, _ in rows],
                        [json.dumps(asdict(row)) for _, row in rows],
                        [listing.clear_links[row.download] for _, row in rows],
                    ],
                )
            db.commit()

    def notification_rows(self, host):
        with self.cursor() as db:
            rows = db.execute(
                """
                SELECT account, filter_name, payload, clear_link FROM notifications
                WHERE split_part(account,'/',1)=? ORDER BY position
                """,
                [host],
            ).fetchall()
        groups = {}
        links = {}
        account = None
        for account, name, payload, link in rows:
            row = Torrent(**json.loads(payload))
            groups.setdefault(name, []).append(row)
            links[row.download] = link
        return account, list(groups.items()), links

    def remove_notification(self, account, link):
        with self.cursor() as db, self.write_lock:
            db.execute(
                "DELETE FROM notifications WHERE account=? AND clear_link=?",
                [account, link],
            )

    def site_bookmark_ids(self, host):
        with self.cursor() as db:
            return {
                number
                for (number,) in db.execute(
                    """
                    SELECT b.id FROM bookmark_accounts a
                    JOIN bookmarks b USING(account)
                    JOIN torrents t USING(account,id)
                    WHERE a.host=?
                    """,
                    [host],
                ).fetchall()
            }

    def bookmark_rows(self, host):
        with self.cursor() as db:
            rows = db.execute(
                """
                SELECT t.title,t.size,t.seeds,t.peers,b.download,b.cover,b.id,t.uploaded,
                       b.snatched,b.grabbed
                FROM bookmark_accounts a
                JOIN bookmarks b USING(account)
                JOIN torrents t USING(account,id)
                WHERE a.host=? ORDER BY b.page,b.position
            """,
                [host],
            ).fetchall()
        return [Torrent(*row) for row in rows]

    def tag_counts(self, site):
        with self.cursor() as db:
            rows = db.execute(
                """
                SELECT tag, count(*) FROM (
                    SELECT unnest(list_distinct(tags)) AS tag
                    FROM detail_metadata WHERE site=?
                ) WHERE tag <> '' GROUP BY tag
            """,
                [site],
            ).fetchall()
            return dict(rows)

    def grid_details(self, site, numbers):
        with self.cursor() as db:
            return db.execute(
                """
                SELECT id, tags, nullif(cover, ?), uploaded
                FROM detail_metadata WHERE site=? AND id IN (SELECT unnest(?))
            """,
                [NO_ARTWORK, site, numbers],
            ).fetchall()

    def bookmark_ids(self, account):
        with self.cursor() as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT id FROM bookmarks JOIN torrents USING(account,id) WHERE account=?",
                    [account],
                ).fetchall()
            }

    def remove_bookmarks(self, account, items):
        with self.cursor() as db, self.write_lock:
            db.execute(
                "DELETE FROM bookmarks WHERE account=? AND id IN (SELECT unnest(?))",
                [account, [item.number for item in items]],
            )

    def store_bookmarks(self, account, rows, *, removed=(), statuses=None):
        with self.cursor() as db, self.write_lock:
            db.begin()
            if removed:
                db.execute(
                    "DELETE FROM bookmarks WHERE account=? AND id IN (SELECT unnest(?))",
                    [account, list(removed)],
                )
            if statuses:
                db.execute(
                    """
                    UPDATE bookmarks AS b SET snatched = s.snatched, grabbed = s.grabbed
                    FROM (SELECT unnest(?) AS id, unnest(?) AS snatched, unnest(?) AS grabbed) AS s
                    WHERE b.account=? AND b.id=s.id
                      AND (b.snatched IS DISTINCT FROM s.snatched OR b.grabbed IS DISTINCT FROM s.grabbed)
                    """,
                    [
                        list(statuses),
                        [r.snatched for r in statuses.values()],
                        [r.grabbed for r in statuses.values()],
                        account,
                    ],
                )
            if rows:
                db.execute(
                    """
                    INSERT OR REPLACE INTO torrents
                    SELECT ?, unnest(?), unnest(?), unnest(?), unnest(?), unnest(?), unnest(?)
                """,
                    [
                        account,
                        [r.number for r in rows],
                        [r.title for r in rows],
                        [r.size for r in rows],
                        [r.seeds for r in rows],
                        [r.peers for r in rows],
                        [r.uploaded for r in rows],
                    ],
                )
            db.execute(
                "INSERT OR REPLACE INTO bookmark_accounts VALUES (?,?)",
                [account.split("/")[0], account],
            )
            if rows:
                # Page is an ordering key. Prepending never rewrites the saved tail.
                page = db.execute(
                    "SELECT coalesce(min(page),2)-1 FROM bookmarks WHERE account=?",
                    [account],
                ).fetchone()[0]
                db.execute(
                    """
                    INSERT OR REPLACE INTO bookmarks
                    SELECT ?, ?, unnest(?), unnest(?), unnest(?), unnest(?), unnest(?), unnest(?)
                """,
                    [
                        account,
                        page,
                        list(range(len(rows))),
                        [r.number for r in rows],
                        [r.cover for r in rows],
                        [r.download for r in rows],
                        [r.snatched for r in rows],
                        [r.grabbed for r in rows],
                    ],
                )
            db.commit()

    def store_details(self, site, number, data, *, listing=None, digest=None):
        properties = data.get("properties", {})
        with self.cursor() as db, self.write_lock:
            db.begin()
            db.execute(
                "INSERT OR REPLACE INTO details VALUES (?,?,?,now())",
                [site, number, json.dumps(data)],
            )
            db.execute(
                "INSERT OR REPLACE INTO detail_metadata VALUES (?,?,?,?,?,?,?)",
                [
                    site,
                    number,
                    properties.get("Tags"),
                    data.get("cover"),
                    properties.get("Uploaded"),
                    listing,
                    digest,
                ],
            )
            db.commit()
        if "properties" in data:
            self.tags_changed.emit(site, number, data["properties"]["Tags"])
        self.posters_changed.emit(site, [number])

    def history(self, site):
        with self.cursor() as cursor:
            return HistorySnapshot(cursor, site).page()

    def store_previews(self, links, urls):
        with self.cursor() as db, self.write_lock:
            db.execute(
                "INSERT OR REPLACE INTO previews VALUES (?,?,now())",
                [key(json.dumps(links)), urls],
            )

    def linked_metadata(self, site, numbers):
        with self.cursor() as db:
            rows = db.execute(
                """
                SELECT id, json_extract_string(payload, '$.cover'),
                       json_extract(payload, '$.links')::VARCHAR[]
                FROM details WHERE site=? AND id IN (SELECT unnest(?))
                    AND json_exists(payload, '$.links')
                """,
                [site, numbers],
            ).fetchall()
            return {number: (cover, links) for number, cover, links in rows}

    def cached_images(self, urls):
        with self.cursor() as db:
            rows = db.execute(
                """SELECT url FROM (SELECT unnest(?) AS url) JOIN thumbnails ON source=sha256(url)
                   WHERE ?=0 OR original_size IS NOT NULL""",
                [urls, self.linked_kb],
            ).fetchall()
            return {url for (url,) in rows}

    def previews(self, links):
        with self.cursor() as db:
            row = db.execute(
                "SELECT urls FROM previews WHERE source=? AND fetched>now()-? * INTERVAL '1 minute'",
                [key(json.dumps(links)), self.minutes],
            ).fetchone()
            if row is not None:
                return row[0]

    def measure(self, *, report):
        stats = {}
        with self.cursor() as db:
            for index, (table, (label, expression)) in enumerate(CACHES.items(), 1):
                if stop_requested():
                    return
                count = "count(payload)" if table == "torrent_sources" else "count(*)"
                stats[table] = db.execute(
                    f"SELECT {count},coalesce(sum({expression}),0) FROM {table}"
                ).fetchone()
                report(
                    f"Measured {label.lower()}",
                    index,
                    len(CACHES),
                )
        return stats

    def clear(self, table, *, report):
        tables = list(CACHES) if table is None else [table]
        with self.cursor() as db, self.write_lock, self.torrent_lock:
            db.begin()
            if "torrent_files" in tables:
                files = db.execute(
                    "SELECT source FROM torrent_files WHERE storage='files'"
                ).fetchall()
            for index, name in enumerate(tables, 1):
                if stop_requested():
                    db.rollback()
                    return
                label = CACHES[name][0]
                if name == "torrent_sources":
                    db.execute("UPDATE torrent_sources SET payload=NULL")
                    db.execute("DELETE FROM poster_urls")
                else:
                    db.execute(f"DELETE FROM {name}")
                if name == "bookmarks":
                    db.execute("DELETE FROM bookmark_accounts")
                if name == "details":
                    db.execute("DELETE FROM detail_metadata")
                if name == "thumbnails":
                    db.execute("DELETE FROM poster_hashes")
                report(f"Clearing {label.lower()}", index, len(tables))
            if table in (None, "torrent_sources", "torrent_files"):
                # Keep the ID-to-file association for as long as the file exists.
                db.execute("""
                    DELETE FROM torrent_sources WHERE payload IS NULL
                    AND source NOT IN (SELECT source FROM torrent_files)
                """)
            db.commit()
            if "torrent_files" in tables:
                for (source,) in files:
                    self.torrent_path(source).unlink()
        if "torrent_files" in tables:
            self.torrent_files_changed.emit()
        if "details" in tables:
            self.tags_cleared.emit()
        if {"torrent_sources", "details", "thumbnails"}.intersection(tables):
            self.posters_cleared.emit()
        if table in (None, "torrent_sources", "torrent_files", "details", "thumbnails"):
            self.sources_changed.emit()
        return self.measure(report=report)


class HistorySnapshot:
    """Keep offsets stable while background indexing changes the sort order."""

    def __init__(self, cursor, site):
        self.cursor = cursor
        self.site = site

    def count(self):
        self.cursor.begin()
        return self.cursor.execute(
            "SELECT count(*) FROM details JOIN torrent_sources USING(site,id) WHERE site=?",
            [self.site],
        ).fetchone()[0]

    def page(self, *, offset=0, limit=128, column=-1, descending=False):
        # Page narrow keys first so the usual newest-first and ID sorts
        # only parse JSON and check artwork for the requested rows.
        direction = "DESC" if descending else "ASC"
        order = "d.fetched DESC, d.id DESC"
        if column == 0:
            order = f"d.id {direction}"
        elif column > 0:
            field = (
                "id",
                "title",
                "downloaded",
                "grabbed",
                "snatched",
                "image",
                "files",
                "links",
            )[column]
            if column in (3, 4):
                field = f"coalesce({field}::INT * 2, 1)"
            order = f"{field} {direction}, d.id DESC"
        page = "LIMIT $limit OFFSET $offset"
        keys = ""
        if column <= 0:
            keys = f"""
                JOIN (
                    SELECT d.site, d.id FROM details d JOIN torrent_sources s USING(site,id)
                    WHERE d.site=$site ORDER BY {order} {page}
                ) page_ids USING(site,id)
            """
            page = ""
        return self.cursor.execute(
            f"""
            SELECT d.id, json_extract_string(d.payload, '$.title') AS title,
                   f.source IS NOT NULL AS downloaded,
                   json_extract(s.payload, '$.grabbed')::BOOLEAN AS grabbed,
                   json_extract(s.payload, '$.snatched')::BOOLEAN AS snatched,
                   t.source IS NOT NULL AS image,
                   json_array_length(d.payload, '$.files') AS files,
                   json_array_length(d.payload, '$.links') AS links
            FROM details d JOIN torrent_sources s USING(site,id)
            {keys}
            LEFT JOIN torrent_files f ON f.source=s.source
            LEFT JOIN thumbnails t ON t.source=sha256(coalesce(
                nullif(nullif(json_extract_string(s.payload, '$.cover'), ''), $blank),
                nullif(nullif(json_extract_string(d.payload, '$.cover'), ''), $blank)
            ))
            WHERE d.site=$site ORDER BY {order} {page}
            """,
            {"site": self.site, "blank": NO_ARTWORK, "limit": limit, "offset": offset},
        ).fetchall()
