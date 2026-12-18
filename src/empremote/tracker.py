import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from time import sleep
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from .browser import PROFILE, PROFILE_LOCK

BOOKMARKS = "/bookmarks.php?type=torrents"
COLLAGES = "/userhistory.php?action=subscribed_collages&showall=1"


@dataclass
class Torrent:
    title: str
    size: str
    seeds: str
    peers: str
    download: str
    cover: str
    number: int


@dataclass
class Listing:
    url: str
    rows: list
    pages: dict
    cleanup: dict


@contextmanager
def session():
    with PROFILE_LOCK, sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            PROFILE, channel="chrome", headless=True
        )
        yield context.request
        context.close()


def links(page):
    return {
        a.get_text(strip=True): a["href"]
        for a in page.select('#content a[href*="page="]')
        if a.get_text(strip=True) in ("< Prev", "Next >", "<< First", "Last >>")
    }


def bookmarks(page):
    forms = {}
    for button in page.select('input[value^="Remove"]'):
        form = button.find_parent("form")
        forms[button["value"]] = {
            i["name"]: i["value"] for i in form.select("input[name]")
        }
    rows = []
    for card in page.select(".torrent_grid__torrent"):
        cover = re.search(r"url\((.*?)\)", card.select_one(".torrent__cover")["style"])[
            1
        ].strip("'\"")
        rows.append(
            Torrent(
                card.h3.get_text(strip=True),
                card.select_one(".torrent__size").get_text(strip=True),
                card.select_one(".seeders").get_text(strip=True),
                card.select_one(".leechers").get_text(strip=True),
                card.select_one('a[href^="/torrents.php?action=download&"]')["href"],
                cover,
                json.loads(
                    card.select_one('[data-action="unbookmark"]')[
                        "data-action-parameters"
                    ]
                )["id"],
            )
        )
    return rows, forms


def search_results(page):
    rows = []
    for row in page.select("#torrent_table tr.torrent"):
        title = row.select_one('a[href^="/torrents.php?id="]')
        cells = row.select("td")
        rows.append(
            Torrent(
                title.get_text(strip=True),
                row.select_one("td.nobr + td.nobr").get_text(strip=True),
                cells[-3].get_text(strip=True),
                cells[-2].get_text(strip=True),
                row.select_one(
                    'a[title="Download Torrent"], a[title="Previously Grabbed Torrent File"]'
                )["href"],
                "",
                int(parse_qs(urlsplit(title["href"]).query)["id"][0]),
            )
        )
    return rows


def collage_torrent(row):
    title = row.select_one('a[href^="/torrents.php?id="]')
    cells = row.select("td")
    return Torrent(
        title.get_text(strip=True),
        row.select_one("td.nobr").get_text(strip=True),
        cells[-2].get_text(strip=True),
        cells[-1].get_text(strip=True),
        row.select_one('a[title="Download"]')["href"],
        "",
        int(parse_qs(urlsplit(title["href"]).query)["id"][0]),
    )


def collages(page):
    rows = []
    for a in page.select('#content strong > a[href^="/collage/"]'):
        group = a.find_parent("table").find_next_sibling(
            "table", class_="torrent_table"
        )
        rows.append(
            (
                a.get_text(strip=True),
                [collage_torrent(row) for row in group.select("tr.torrent")],
            )
        )
    return rows


def load(client, url, kind, report, cache, *, invalidate=False):
    endpoint = urlsplit(url)
    query = parse_qs(endpoint.query)
    number = int(query["page"][0]) if "page" in query else 1
    report(f"GET {endpoint.hostname}{endpoint.path} page {number}", 1, 5)
    response = client.get(url, fail_on_status_code=True)
    data = response.body()
    report(f"HTTP {response.status} parsing {len(data):,} bytes", 2, 5)
    page = BeautifulSoup(data, "html.parser")
    report(f"Reading {kind.lower()} rows", 3, 5)
    content = page.select_one("#userinfo_username").find_next(id="content")
    forms = {}
    if kind == "Bookmarks":
        rows, forms = bookmarks(content)
    elif kind == "Collages":
        rows = collages(page)
    else:
        rows = search_results(content)
    profile = page.select_one("#userinfo_username a")["href"]
    account = f"{urlsplit(response.url).hostname}/{parse_qs(urlsplit(profile).query)['id'][0]}"
    report(f"Caching {len(rows)} rows in DuckDB", 4, 5)
    cache.store_page(account, kind, number, rows, invalidate=invalidate)
    report(f"Cached {len(rows)} rows", 5, 5)
    return Listing(response.url, rows, links(page), forms)


def fetch(url, kind, *, report, cache):
    report("Opening Chrome profile")
    with session() as client:
        return load(client, url, kind, report, cache)


def fetch_bookmark_page(url, current, total, cache, *, report):
    def progress(message, done=0, steps=0):
        report(f"Page {current + 1} - {message}", current, total, step=(done, steps))

    return fetch(url, "Bookmarks", report=progress, cache=cache)


def batch(client, listing, items, folder, report, cache):
    for index, item in enumerate(items):
        if folder is not None:
            url = urljoin(listing.url, item.download)
            data = cache.torrent(url)
            if data is not None:
                with (folder / f"{item.number}.torrent").open("xb") as file:
                    file.write(data)
                report(f"Saved cached torrent {item.number}", index + 1, len(items))
                continue
        if index:
            sleep(1)
        if folder is None:
            report(f"GET bookmarks.php remove torrent {item.number}", index, len(items))
            params = {
                "action": "remove",
                "type": "torrent",
                "id": item.number,
                "auth": listing.cleanup["Remove Snatched"]["auth"],
            }
            response = client.get(
                urljoin(listing.url, "/bookmarks.php"),
                params=params,
                headers={"Referer": listing.url, "X-Requested-With": "XMLHttpRequest"},
                fail_on_status_code=True,
            )
        else:
            report(
                f"GET torrents.php download torrent {item.number}", index, len(items)
            )
            response = client.get(
                url,
                fail_on_status_code=True,
                max_redirects=0,
            )
            response.headers["content-disposition"]
            data = response.body()
            cache.store_torrent(url, data)
            with (folder / f"{item.number}.torrent").open("xb") as file:
                file.write(data)
        report(f"HTTP {response.status} torrent {item.number}", index + 1, len(items))


def act(listing, items, folder=None, cleanup=None, *, report, cache):
    report("Opening Chrome profile")
    with session() as client:
        if cleanup:
            report("POST bookmarks.php cleanup")
            response = client.post(
                urljoin(listing.url, "/bookmarks.php"),
                form=listing.cleanup[cleanup],
                headers={"Referer": listing.url},
                fail_on_status_code=True,
            )
            report(f"HTTP {response.status} cleanup response")
        else:
            batch(client, listing, items, folder, report, cache)
        if folder is None:
            report("Refreshing bookmarks in 1 second")
            sleep(1)
            return load(
                client,
                urljoin(listing.url, BOOKMARKS),
                "Bookmarks",
                report,
                cache,
                invalidate=True,
            )
        return len(items)


def search_url(site, field, query):
    return site + "/torrents.php?" + urlencode({field: query})
