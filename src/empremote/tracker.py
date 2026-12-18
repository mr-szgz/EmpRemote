import json
import re
from contextlib import contextmanager
from time import sleep
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

from .browser import PROFILE, PROFILE_LOCK
from .models import Listing, Torrent

BOOKMARKS = "/bookmarks.php?type=torrents"
COLLAGES = "/userhistory.php?action=subscribed_collages&showall=1"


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
                card.select_one(".time").get_text(strip=True),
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
                row.select_one("td.nobr .time").get_text(strip=True),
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


def page_account(page, url):
    profile = page.select_one("#userinfo_username a")["href"]
    return f"{urlsplit(url).hostname}/{parse_qs(urlsplit(profile).query)['id'][0]}"


def read_page(client, url, kind, report):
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
    account = page_account(page, response.url)
    return Listing(response.url, rows, links(page), forms, account), number


def fetch(url, kind, *, report):
    report("Opening Chrome profile")
    with session() as client:
        listing, _ = read_page(client, url, kind, report)
    report(f"Loaded {len(listing.rows):,} rows", 5, 5)
    return listing


def cached_bookmarks(site, cache):
    return Listing(
        site + BOOKMARKS, cache.bookmark_rows(urlsplit(site).hostname), {}, {}
    )


def scan_bookmarks(site, cache, publish, *, report):
    report("Opening Chrome profile")
    with session() as client:
        return scan_pages(client, site, cache, report, publish=publish)


def scan_pages(client, site, cache, report, *, rebuild=False, publish=None):
    url = site + BOOKMARKS
    current = total = 0
    new = {}

    def progress(message, done=0, steps=0):
        report(f"Page {current + 1} - {message}", current, total, step=(done, steps))

    listing, current = read_page(client, url, "Bookmarks", progress)
    account = listing.account
    known = set() if rebuild else cache.bookmark_ids(account)
    while True:
        if "Last >>" in listing.pages:
            total = int(parse_qs(urlsplit(listing.pages["Last >>"]).query)["page"][0])
        reached_cache = False
        batch = []
        for row in listing.rows:
            if row.number in known:
                reached_cache = True
                break
            if row.number not in new:
                new[row.number] = row
                batch.append(row)
        if reached_cache or "Next >" not in listing.pages:
            break
        if publish and batch:
            publish(batch)
        report(
            f"Found {len(known) + len(new):,} unique bookmarks",
            current,
            total,
            step=(5, 5),
        )
        url = urljoin(listing.url, listing.pages["Next >"])
        sleep(1)
        listing, current = read_page(client, url, "Bookmarks", progress)

    report(f"Saving {len(new):,} new bookmarks", current, current, step=(4, 5))
    cache.store_bookmarks(account, list(new.values()), rebuild=rebuild)
    result = cached_bookmarks(site, cache)
    report(
        f"Loaded {len(result.rows):,} unique bookmarks", current, current, step=(5, 5)
    )
    return result


def bookmark_actions(site, *, report):
    with session() as client:
        return read_page(client, site + BOOKMARKS, "Bookmarks", report)[0]


def change_favourites(site, items, action, cache, *, report):
    with session() as client:
        for index, item in enumerate(items):
            report(f"Checking favourite {item.number}", index, len(items))
            url = f"{site}/torrents.php?id={item.number}"
            response = client.get(url, fail_on_status_code=True)
            page = BeautifulSoup(response.body(), "html.parser")
            control = next(
                el
                for el in page.select(
                    '[data-action="bookmark"], [data-action="unbookmark"]'
                )
                if json.loads(el["data-action-parameters"])
                == {"type": "torrent", "id": item.number}
            )
            saved = control["data-action"] == "unbookmark"
            if saved != (action == "add"):
                sleep(1)
                report(
                    f"GET bookmarks.php {action} torrent {item.number}",
                    index,
                    len(items),
                )
                client.get(
                    site + "/bookmarks.php",
                    params={
                        "action": action,
                        "type": "torrent",
                        "id": item.number,
                        "auth": page.select_one('input[name="auth"]')["value"],
                    },
                    headers={"Referer": url, "X-Requested-With": "XMLHttpRequest"},
                    fail_on_status_code=True,
                )
            if action == "remove":
                cache.remove_bookmarks(page_account(page, url), [item])
            report(f"Checked favourite {item.number}", index + 1, len(items))
            sleep(1)
        return scan_pages(client, site, cache, report)


def batch(client, listing, items, folder, report, cache):
    for index, item in enumerate(items):
        if item.download is None:
            report(
                f"Reading download link for torrent {item.number}",
                index,
                len(items),
            )
            response = client.get(
                urljoin(listing.url, f"/torrents.php?id={item.number}"),
                fail_on_status_code=True,
            )
            page = BeautifulSoup(response.body(), "html.parser")
            item.download = page.select_one(
                'a[href^="/torrents.php?action=download&"]'
            )["href"]
        url = urljoin(listing.url, item.download)
        data = cache.torrent(url)
        if data is not None:
            with (folder / f"{item.number}.torrent").open("xb") as file:
                file.write(data)
            report(f"Saved cached torrent {item.number}", index + 1, len(items))
            continue
        if index:
            sleep(1)
        report(f"GET torrents.php download torrent {item.number}", index, len(items))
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
            site = urljoin(listing.url, "/").rstrip("/")
            report("Refreshing bookmarks in 1 second")
            sleep(1)
            return scan_pages(client, site, cache, report, rebuild=True)
        batch(client, listing, items, folder, report, cache)
        return len(items)


def search_url(site, field, query):
    return site + "/torrents.php?" + urlencode({field: query})
