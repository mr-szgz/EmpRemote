import json
import os
import re
from threading import Lock
from time import sleep
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from weakref import WeakValueDictionary

from bs4 import BeautifulSoup

from .auth import session
from .jobs import stop_requested
from .models import Listing, Torrent

BOOKMARKS = "/bookmarks.php?type=torrents"
COLLAGES = "/userhistory.php?action=subscribed_collages&showall=1"


def links(page):
    return {
        a.get_text(strip=True): a["href"]
        for a in page.select('#content a[href*="page="]')
        if a.get_text(strip=True) in ("< Prev", "Next >", "<< First", "Last >>")
    }


def bookmarks(page):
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
                snatched=card.select_one(".snatched") is not None,
                grabbed=card.select_one('a[title="Previously Grabbed Torrent File"]')
                is not None,
            )
        )
    return rows


def search_results(page):
    rows = []
    for row in page.select("#torrent_table tr.torrent"):
        title = row.select_one('a[href^="/torrents.php?id="]')
        download = row.select_one(
            'a[title="Download Torrent"], a[title="Previously Grabbed Torrent File"], '
            'a[title="Previously Snatched Torrent"], a[title="Currently Seeding Torrent"], '
            'a[title="Currently Leeching Torrent"]'
        )
        cells = row.select("td")
        rows.append(
            Torrent(
                title.get_text(strip=True),
                row.select_one("td.nobr + td.nobr").get_text(strip=True),
                cells[-3].get_text(strip=True),
                cells[-2].get_text(strip=True),
                download["href"],
                "",
                int(parse_qs(urlsplit(title["href"]).query)["id"][0]),
                row.select_one("td.nobr .time").get_text(strip=True),
                grabbed=download["title"] == "Previously Grabbed Torrent File",
                snatched=download["title"] == "Previously Snatched Torrent",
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
    response = client.get(url, timeout=30)
    if stop_requested():
        return
    data = response.content
    report(f"HTTP {response.status_code} parsing {len(data):,} bytes", 2, 5)
    page = BeautifulSoup(data, "html.parser")
    report(f"Reading {kind.lower()} rows", 3, 5)
    content = page.select_one("#userinfo_username").find_next(id="content")
    if kind == "Bookmarks":
        rows = bookmarks(content)
    elif kind == "Collages":
        rows = collages(page)
    else:
        rows = search_results(content)
    account = page_account(page, response.url)
    return Listing(response.url, rows, links(page), account), number


def fetch(url, kind, *, report):
    report("Opening tracker session")
    with session() as client:
        result = read_page(client, url, kind, report)
    if stop_requested():
        return
    listing, _ = result
    report(f"Loaded {len(listing.rows):,} rows", 5, 5)
    return listing


def cached_bookmarks(site, cache):
    return Listing(site + BOOKMARKS, cache.bookmark_rows(urlsplit(site).hostname), {})


def scan_bookmarks(site, cache, publish, *, report):
    report("Opening tracker session")
    with session() as client:
        return scan_pages(client, site, cache, report, publish=publish, all_pages=True)


def remove_snatched(site, cache, *, report):
    with session() as client:
        report("Reading Remove Snatched form")
        response = client.get(site + BOOKMARKS, timeout=30)
        if stop_requested():
            return
        page = BeautifulSoup(response.content, "html.parser")
        form = page.select_one('input[value="Remove Snatched"]').find_parent("form")
        report("POST bookmarks.php Remove Snatched")
        client.post(
            urljoin(response.url, form["action"]),
            data={i["name"]: i["value"] for i in form.select("input[name]")},
            headers={"Referer": response.url},
            timeout=30,
        )
        if stop_requested():
            return
        return scan_pages(client, site, cache, report, all_pages=True, prune=True)


def scan_pages(
    client, site, cache, report, *, publish=None, all_pages=False, prune=False
):
    url = site + BOOKMARKS
    current = total = 0
    new = {}

    def progress(message, done=0, steps=0):
        report(f"Page {current + 1} - {message}", current, total, step=(done, steps))

    result = read_page(client, url, "Bookmarks", progress)
    if stop_requested():
        return
    listing, current = result
    account = listing.account
    known = cache.bookmark_ids(account)
    statuses = {}
    while True:
        if "Last >>" in listing.pages:
            total = int(parse_qs(urlsplit(listing.pages["Last >>"]).query)["page"][0])
        reached_cache = False
        batch = []
        for row in listing.rows:
            if row.number in known:
                reached_cache = True
                statuses[row.number] = row
                continue
            if row.number not in new:
                new[row.number] = row
                batch.append(row)
        if (reached_cache and not all_pages) or "Next >" not in listing.pages:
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
        if stop_requested():
            return
        result = read_page(client, url, "Bookmarks", progress)
        if stop_requested():
            return
        listing, current = result

    report(f"Saving {len(new):,} new bookmarks", current, current, step=(4, 5))
    cache.store_bookmarks(
        account,
        list(new.values()),
        removed=known - statuses.keys() if prune else (),
        statuses=statuses,
    )
    result = cached_bookmarks(site, cache)
    report(
        f"Loaded {len(result.rows):,} unique bookmarks", current, current, step=(5, 5)
    )
    return result


def change_favourites(site, items, action, cache, *, report):
    with session() as client:
        response = client.get(site + BOOKMARKS, timeout=30)
        if stop_requested():
            return
        page = BeautifulSoup(response.content, "html.parser")
        account = page_account(page, site)
        auth = page.select_one('input[name="auth"]')["value"]
        known = cache.bookmark_ids(account)
        known.update(row.number for row in bookmarks(page))
        for index, item in enumerate(items):
            if stop_requested():
                return
            saved = item.number in known
            if saved != (action == "add"):
                sleep(1)
                if stop_requested():
                    return
                report(
                    f"GET bookmarks.php {action} torrent {item.number}",
                    index,
                    len(items),
                )
                response = client.get(
                    site + "/bookmarks.php",
                    params={
                        "action": action,
                        "type": "torrent",
                        "id": item.number,
                        "auth": auth,
                    },
                    headers={
                        "Referer": site + BOOKMARKS,
                        "X-Requested-With": "XMLHttpRequest",
                    },
                    timeout=30,
                )
                if response is None:
                    return
            if action == "remove":
                cache.remove_bookmarks(account, [item])
            report(f"Checked favourite {item.number}", index + 1, len(items))
            sleep(1)
        if stop_requested():
            return
        return scan_pages(client, site, cache, report)


_downloads = WeakValueDictionary()
_downloads_lock = Lock()


def torrent_bytes(cache, site, number, source, item, report):
    with _downloads_lock:
        lock = _downloads.setdefault(source, Lock())
    with lock:
        if stop_requested():
            return
        data = cache.torrent_by_key(source)
        if data is not None:
            report(f"Cached torrent {number}")
            return data, True
        url = urljoin(site, item.download)
        report(f"GET torrents.php download torrent {number}")
        with session() as client:
            response = client.get(url, timeout=30, allow_redirects=False)
            if stop_requested():
                return
            response.headers["content-disposition"]
            data = response.content
        cache.store_torrent_by_key(source, data)
        report(f"HTTP {response.status_code} received {len(data):,} bytes")
        return data, False


def download_torrents(listing, items, folder, *, report, cache, open_after=False):
    site = urljoin(listing.url, "/").rstrip("/")
    cache.store_sources(site, items)
    for index, item in enumerate(items):
        if stop_requested():
            return
        source, row = cache.torrent_source(site, item.number)
        result = torrent_bytes(
            cache,
            site,
            item.number,
            source,
            row,
            lambda message, done=index: report(message, done, len(items)),
        )
        if stop_requested():
            return
        data, _ = result
        path = folder / f"{item.number}.torrent"
        copy = 1
        while path.exists():
            path = folder / f"{item.number} ({copy}).torrent"
            copy += 1
        with path.open("xb") as file:
            file.write(data)
        if open_after:
            os.startfile(path)
        report(f"Saved torrent {item.number}", index + 1, len(items))
    return len(items)


def search_url(site, field, query):
    return site + "/torrents.php?" + urlencode({field: query})
