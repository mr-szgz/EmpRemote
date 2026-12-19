import json
from dataclasses import asdict
from hashlib import sha256
from threading import Lock
from urllib.parse import parse_qs, urljoin, urlsplit

import duckdb
import libtorrent as lt
from platformdirs import user_cache_path

from . import APP
from .models import Torrent


def cache_path():
    return (
        user_cache_path(APP, appauthor=False, ensure_exists=True) / "empremote.duckdb"
    )


def key(url):
    return sha256(url.encode()).hexdigest()


# Payload sizes exclude DuckDB indexes and unused storage blocks.
CACHES = {
    "thumbnails": ("Images", "octet_length(data)"),
    "torrent_sources": ("Torrent listings", "octet_length(encode(payload))"),
    "torrent_files": ("Torrent files", "octet_length(data)"),
    "torrents": ("Torrent records", "octet_length(encode(to_json(torrents)))"),
    "bookmarks": ("Bookmarks", "octet_length(encode(to_json(bookmarks)))"),
    "collages": ("Collages", "octet_length(encode(to_json(collages)))"),
    "details": ("Torrent details", "octet_length(encode(payload))"),
    "previews": ("Preview link sets", "octet_length(encode(to_json(urls)))"),
}


class Cache:
    def __init__(self, path, minutes=60):
        self.write_lock = Lock()
        self.minutes = minutes
        self.db = duckdb.connect(str(path))
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS previews (source VARCHAR PRIMARY KEY,urls VARCHAR[],fetched TIMESTAMP);
            CREATE TABLE IF NOT EXISTS details (
                site VARCHAR,id BIGINT,payload VARCHAR,fetched TIMESTAMP,PRIMARY KEY(site,id)
            );
            CREATE TABLE IF NOT EXISTS thumbnails (source VARCHAR PRIMARY KEY, data BLOB);
            CREATE TABLE IF NOT EXISTS torrent_files (source VARCHAR PRIMARY KEY, data BLOB);
            CREATE TABLE IF NOT EXISTS torrents (
                account VARCHAR, id BIGINT, title VARCHAR, size VARCHAR,
                seeds VARCHAR, peers VARCHAR, PRIMARY KEY(account,id)
            );
            ALTER TABLE torrents ADD COLUMN IF NOT EXISTS uploaded VARCHAR;
            CREATE TABLE IF NOT EXISTS bookmarks (
                account VARCHAR, page INTEGER, position INTEGER, id BIGINT,
                PRIMARY KEY(account,id)
            );
            ALTER TABLE bookmarks ADD COLUMN IF NOT EXISTS cover VARCHAR;
            ALTER TABLE bookmarks ADD COLUMN IF NOT EXISTS download VARCHAR;
            CREATE TABLE IF NOT EXISTS bookmark_accounts (
                host VARCHAR PRIMARY KEY, account VARCHAR
            );
            INSERT OR IGNORE INTO bookmark_accounts
                SELECT split_part(account,'/',1), min(account) FROM bookmarks
                GROUP BY 1 HAVING count(DISTINCT account)=1;
            CREATE TABLE IF NOT EXISTS collages (
                account VARCHAR, page INTEGER, position INTEGER, title VARCHAR,
                titles VARCHAR[], PRIMARY KEY(account,page,position)
            );
        """)

        if not self.db.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE table_name='torrent_sources'"
        ).fetchone()[0]:
            self.index_torrent_sources()

        # Older bookmark indexes stored tags as a comma-separated string.
        self.db.execute("""
            UPDATE details SET payload = json_merge_patch(payload,
                json_object('properties', json_object('Tags',
                    list_filter(string_split(json_extract_string(payload,
                        '$.properties.Tags'), ', '), lambda s: s != ''))))
            WHERE json_type(payload, '$.properties.Tags') = 'VARCHAR'
        """)

    def index_torrent_sources(self):
        # Existing file keys are irreversible URL hashes. EMP embeds the group URL in comment.
        self.db.begin()
        self.db.execute("""
            CREATE TABLE torrent_sources (
                site VARCHAR, id BIGINT, source VARCHAR, payload VARCHAR, PRIMARY KEY(site,id)
            )
        """)
        with self.db.cursor() as reader:
            reader.execute("SELECT source,data FROM torrent_files")
            while batch := reader.fetchmany(64):
                entries = []
                for source, data in batch:
                    url = urlsplit(lt.bdecode(data)[b"comment"].decode())
                    number = int(parse_qs(url.query)["id"][0])
                    entries.append((f"{url.scheme}://{url.netloc}", number, source))
                self.db.executemany(
                    "INSERT OR IGNORE INTO torrent_sources(site,id,source) VALUES (?,?,?)",
                    entries,
                )
        self.db.commit()

    def store_sources(self, site, rows):
        sources = {row.number: row for row in rows if row.download}
        if not sources:
            return
        with self.write_lock, self.db.cursor() as db:
            db.execute(
                """
                INSERT INTO torrent_sources
                SELECT ?, unnest(?), unnest(?), unnest(?)
                ON CONFLICT (site, id) DO UPDATE SET payload = excluded.payload
            """,
                [
                    site,
                    list(sources),
                    [key(urljoin(site, row.download)) for row in sources.values()],
                    [json.dumps(asdict(row)) for row in sources.values()],
                ],
            )

    def source_ids(self, site):
        with self.db.cursor() as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT id FROM torrent_sources WHERE site=?", [site]
                ).fetchall()
            }

    def torrent_source(self, site, number):
        with self.db.cursor() as db:
            source, payload = db.execute(
                "SELECT source,payload FROM torrent_sources WHERE site=? AND id=?",
                [site, number],
            ).fetchone()
        return source, Torrent(**json.loads(payload)) if payload is not None else None

    def thumbnail(self, url):
        with self.db.cursor() as db:
            row = db.execute(
                "SELECT data FROM thumbnails WHERE source=?", [key(url)]
            ).fetchone()
            if row:
                return row[0]

    def thumbnails(self, urls):
        sources = {key(url): url for url in urls}
        with self.db.cursor() as db:
            return {
                sources[source]: data
                for source, data in db.execute(
                    "SELECT source,data FROM thumbnails WHERE source IN (SELECT unnest(?))",
                    [list(sources)],
                ).fetchall()
            }

    def store_thumbnail(self, url, data):
        with self.write_lock, self.db.cursor() as db:
            db.execute(
                "INSERT OR REPLACE INTO thumbnails VALUES (?,?)", [key(url), data]
            )

    def torrent_by_key(self, source):
        with self.db.cursor() as db:
            row = db.execute(
                "SELECT data FROM torrent_files WHERE source=?", [source]
            ).fetchone()
            if row:
                return row[0]

    def store_torrent_by_key(self, source, data):
        with self.write_lock, self.db.cursor() as db:
            db.execute(
                "INSERT OR REPLACE INTO torrent_files VALUES (?,?)", [source, data]
            )

    def bookmark_rows(self, host):
        with self.db.cursor() as db:
            rows = db.execute(
                """
                SELECT t.title,t.size,t.seeds,t.peers,b.download,b.cover,b.id,t.uploaded
                FROM bookmark_accounts a
                JOIN bookmarks b USING(account)
                JOIN torrents t USING(account,id)
                WHERE a.host=? ORDER BY b.page,b.position
            """,
                [host],
            ).fetchall()
        return [Torrent(*row) for row in rows]

    def grid_details(self, site, numbers):
        with self.db.cursor() as db:
            return db.execute(
                """
                SELECT id, json_extract(payload,'$.properties.Tags')::VARCHAR[],
                       json_extract_string(payload,'$.cover'),
                       json_extract_string(payload,'$.properties.Uploaded')
                FROM details WHERE site=? AND id IN (SELECT unnest(?))
            """,
                [site, numbers],
            ).fetchall()

    def bookmark_ids(self, account):
        with self.db.cursor() as db:
            return {
                row[0]
                for row in db.execute(
                    "SELECT id FROM bookmarks JOIN torrents USING(account,id) WHERE account=?",
                    [account],
                ).fetchall()
            }

    def remove_bookmarks(self, account, items):
        with self.write_lock, self.db.cursor() as db:
            db.execute(
                "DELETE FROM bookmarks WHERE account=? AND id IN (SELECT unnest(?))",
                [account, [item.number for item in items]],
            )

    def store_bookmarks(self, account, rows):
        with self.write_lock, self.db.cursor() as db:
            db.begin()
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
                    SELECT ?, ?, unnest(?), unnest(?), unnest(?), unnest(?)
                """,
                    [
                        account,
                        page,
                        list(range(len(rows))),
                        [r.number for r in rows],
                        [r.cover for r in rows],
                        [r.download for r in rows],
                    ],
                )
            db.commit()

    def store_details(self, site, number, data):
        with self.write_lock, self.db.cursor() as db:
            db.execute(
                "INSERT OR REPLACE INTO details VALUES (?,?,?,now())",
                [site, number, json.dumps(data)],
            )

    def history(self, site):
        with self.db.cursor() as db:
            return db.execute(
                """SELECT id, json_extract_string(details.payload,'$.title')
                   FROM details JOIN torrent_sources USING(site,id)
                   WHERE site=? ORDER BY fetched DESC""",
                [site],
            ).fetchall()

    def store_previews(self, links, urls):
        with self.write_lock, self.db.cursor() as db:
            db.execute(
                "INSERT OR REPLACE INTO previews VALUES (?,?,now())",
                [key(json.dumps(links)), urls],
            )

    def previews(self, links):
        with self.db.cursor() as db:
            return [
                url
                for (url,) in db.execute(
                    "SELECT unnest(urls) FROM previews WHERE source=? AND fetched>now()-? * INTERVAL '1 minute'",
                    [key(json.dumps(links)), self.minutes],
                ).fetchall()
            ]

    def measure(self, *, report):
        stats = {}
        with self.db.cursor() as db:
            for index, (table, (label, expression)) in enumerate(CACHES.items(), 1):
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
        with self.write_lock, self.db.cursor() as db:
            db.begin()
            for index, name in enumerate(tables, 1):
                label = CACHES[name][0]
                if name == "torrent_sources":
                    db.execute("UPDATE torrent_sources SET payload=NULL")
                else:
                    db.execute(f"DELETE FROM {name}")
                if name == "bookmarks":
                    db.execute("DELETE FROM bookmark_accounts")
                report(f"Clearing {label.lower()}", index, len(tables))
            if table in (None, "torrent_sources", "torrent_files"):
                # Keep the ID-to-file association for as long as the file exists.
                db.execute("""
                    DELETE FROM torrent_sources WHERE payload IS NULL
                    AND source NOT IN (SELECT source FROM torrent_files)
                """)
            db.commit()
        return self.measure(report=report)
