import json
import os
import re
from threading import Lock
from time import sleep
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from weakref import WeakValueDictionary

import libtorrent as lt
from bs4 import BeautifulSoup

from .auth import session
from .jobs import queue_cleared, stop_requested
from .models import Listing, Torrent

NOTIFICATIONS = "/torrents.php?action=notify"
BOOKMARKS = "/bookmarks.php?type=torrents"
COLLAGES = "/userhistory.php?action=subscribed_collages&showall=1"
TOP10 = "/top10.php"


def links(page):
    return {
        a.get_text(strip=True): a["href"]
        for a in page.select('#content a[href*="page="]')
        if a.get_text(strip=True) in ("< Prev", "Next >", "<< First", "Last >>")
    }


def tracker_status(download, *, snatched=False):
    title = download.get("title")
    snatched = snatched or title in (
        "Previously Snatched Torrent",
        "Currently Seeding Torrent",
    )
    grabbed = snatched or title in (
        "Previously Grabbed Torrent File",
        "Currently Leeching Torrent",
    )
    return snatched, grabbed


def bookmarks(page):
    rows = []
    for card in page.select(".torrent_grid__torrent"):
        cover = re.search(r"url\((.*?)\)", card.select_one(".torrent__cover")["style"])[
            1
        ].strip("'\"")
        download = card.select_one('a[href^="/torrents.php?action=download&"]')
        snatched, grabbed = tracker_status(
            download, snatched=card.select_one(".snatched") is not None
        )
        rows.append(
            Torrent(
                card.h3.get_text(strip=True),
                card.select_one(".torrent__size").get_text(strip=True),
                card.select_one(".seeders").get_text(strip=True),
                card.select_one(".leechers").get_text(strip=True),
                download["href"],
                cover,
                json.loads(
                    card.select_one('[data-action="unbookmark"]')[
                        "data-action-parameters"
                    ]
                )["id"],
                card.select_one(".time").get_text(strip=True),
                snatched=snatched,
                grabbed=grabbed,
            )
        )
    return rows


def search_results(page):
    return [table_torrent(row) for row in page.select("#torrent_table tr.torrent")]


def table_torrent(row):
    title = row.select_one('a[href^="/torrents.php?id="]')
    download = row.select_one(
        'a[title="Download Torrent"], a[title="Previously Grabbed Torrent File"], '
        'a[title="Previously Snatched Torrent"], a[title="Currently Seeding Torrent"], '
        'a[title="Currently Leeching Torrent"]'
    )
    snatched, grabbed = tracker_status(download)
    cells = row.select("td")
    return Torrent(
        title.get_text(strip=True),
        row.select_one("td.nobr + td.nobr").get_text(strip=True),
        cells[-3].get_text(strip=True),
        cells[-2].get_text(strip=True),
        download["href"],
        "",
        int(parse_qs(urlsplit(title["href"]).query)["id"][0]),
        row.select_one("td.nobr .time").get_text(strip=True),
        grabbed=grabbed,
        snatched=snatched,
    )


def notifications(page):
    auth = re.search(
        r'var authkey = "([^"]+)"',
        page.find("script", string=re.compile("var authkey")).string,
    )[1]
    groups = []
    clear_links = {}
    for table in page.select("#content table.torrent_table"):
        heading = table.find_previous_sibling("div", class_="head")
        title = (
            heading.contents[0]
            .strip()
            .removeprefix("Matches for filter ")
            .removesuffix(" (")
        )
        torrents = []
        for row in table.select("tr.torrent"):
            torrent = table_torrent(row)
            torrents.append(torrent)
            # notifications.js uses the checkbox value, not the detail page ID.
            item = row.select_one('input[type="checkbox"]')["value"]
            clear_links[torrent.download] = "/torrents.php?" + urlencode(
                {"action": "notify_clearitem", "torrentid": item, "auth": auth}
            )
        groups.append((title, torrents))
    return groups, clear_links


def cached_notifications(site, cache):
    account, groups, links = cache.notification_rows(urlsplit(site).hostname)
    return Listing(site + NOTIFICATIONS, groups, {}, account, links)


def scan_notifications(site, cache, publish, *, report):
    url = site + NOTIFICATIONS
    current = total = 0
    groups = {}
    clear_links = {}

    def progress(message, done=0, steps=0):
        report(f"Page {current + 1} - {message}", current, total, step=(done, steps))

    with session() as client:
        while True:
            result = read_page(client, url, "Notifications", progress)
            if stop_requested():
                return
            page, current = result
            if "Last >>" in page.pages:
                total = int(parse_qs(urlsplit(page.pages["Last >>"]).query)["page"][0])
            for name, rows in page.rows:
                group = groups.setdefault(name, {})
                for row in rows:
                    group[row.download] = row
                    clear_links[row.download] = page.clear_links[row.download]
            report(
                f"Found {len(clear_links):,} notifications", current, total, step=(5, 5)
            )
            if "Next >" not in page.pages:
                break
            publish(page)
            if queue_cleared():
                if stop_requested():
                    return
                # Preserve cached notifications from pages we did not scan.
                previous = cached_notifications(site, cache)
                if previous.account == page.account:
                    for name, rows in previous.rows:
                        group = groups.setdefault(name, {})
                        for row in rows:
                            group.setdefault(row.download, row)
                            clear_links.setdefault(
                                row.download, previous.clear_links[row.download]
                            )
                break
            url = urljoin(page.url, page.pages["Next >"])

    listing = Listing(
        site + NOTIFICATIONS,
        [(name, list(rows.values())) for name, rows in groups.items()],
        {},
        page.account,
        clear_links,
    )
    if stop_requested():
        return
    cache.store_notifications(listing)
    report(f"Saved {len(clear_links):,} notifications", current, current)
    return listing


def clear_notifications(listing, links, cache, completed, *, report):
    url = listing.url
    with session() as client:
        for index, link in enumerate(links, 1):
            if queue_cleared() or stop_requested():
                return
            response = client.get(
                urljoin(url, link),
                headers={"Referer": url, "X-Requested-With": "XMLHttpRequest"},
                timeout=30,
            )
            if response is None:
                return
            cache.remove_notification(listing.account, link)
            completed(link)
            report(f"Cleared notification {index} of {len(links)}", index, len(links))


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


def ranked_torrent(row):
    title = row.select_one('a[href^="/torrents.php?id="]')
    download = row.select_one('a[href^="/torrents.php?action=download&"]')
    snatched, grabbed = tracker_status(download)
    cells = row.select("td.top10")
    return Torrent(
        title.get_text(strip=True),
        cells[1].get_text(strip=True),
        cells[3].get_text(strip=True),
        cells[4].get_text(strip=True),
        download["href"],
        "",
        int(parse_qs(urlsplit(title["href"]).query)["id"][0]),
        snatched=snatched,
        grabbed=grabbed,
    )


def top10(content):
    groups = []
    pages = {}
    for table in content.select("table.torrent_table"):
        heading = table.find_previous_sibling("div", class_="head")
        title = heading.contents[0].strip().split(maxsplit=2)[2]
        for link in heading.select(
            'a[href*="type=torrents"][href*="limit="]:not([href*="page="])'
        ):
            limit = int(parse_qs(urlsplit(link["href"]).query)["limit"][0])
            pages[title, limit] = link["href"]
        groups.append(
            (title, [ranked_torrent(row) for row in table.select("tr.torrent")])
        )
    return groups, pages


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
    clear_links = {}
    pages = links(page)
    if kind == "Top 10":
        rows, pages = top10(content)
    elif kind == "Ranking":
        rows = [
            ranked_torrent(row)
            for row in content.select("table.torrent_table tr.torrent")
        ]
    elif kind == "Notifications":
        rows, clear_links = notifications(page)
    elif kind == "Bookmarks":
        rows = bookmarks(content)
    elif kind == "Collages":
        rows = collages(page)
    else:
        rows = search_results(content)
    account = page_account(page, response.url)
    return Listing(response.url, rows, pages, account, clear_links), number


def fetch_ranking(url, capacity, *, report):
    rows = []
    with session() as client:
        while not queue_cleared() and not stop_requested():
            result = read_page(client, url, "Ranking", report)
            if stop_requested():
                return
            listing, _ = result
            rows.extend(listing.rows)
            if len(rows) >= capacity or "Next >" not in listing.pages:
                break
            url = urljoin(listing.url, listing.pages["Next >"])
    return rows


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
        if queue_cleared():
            if stop_requested():
                return
            prune = False
            break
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


def change_bookmarks(site, items, action, cache, *, report):
    with session() as client:
        response = client.get(site + BOOKMARKS, timeout=30)
        if stop_requested():
            return
        page = BeautifulSoup(response.content, "html.parser")
        account = page_account(page, site)
        auth = page.select_one('input[name="auth"]')["value"]
        known = cache.bookmark_ids(account)
        known.update(row.number for row in bookmarks(page))
        added = []

        def save_partial():
            if added:
                cache.store_bookmarks(account, added[::-1])
            return cached_bookmarks(site, cache)

        for index, item in enumerate(items):
            if queue_cleared() or stop_requested():
                return save_partial()
            saved = item.number in known
            if saved != (action == "add"):
                sleep(1)
                if stop_requested():
                    return save_partial()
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
                if action == "add":
                    added.append(item)
            if action == "remove":
                cache.remove_bookmarks(account, [item])
            report(f"Checked bookmark for torrent {item.number}", index + 1, len(items))
            sleep(1)
        if queue_cleared() or stop_requested():
            return save_partial()

        def scan_progress(message, current=0, total=0, *, step=None):
            report(message, len(items), len(items), step=step)

        listing = scan_pages(client, site, cache, scan_progress)
        if stop_requested() and listing is None:
            return save_partial()
        return listing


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
        if item is None:
            report(f"Skipped torrent {number} (no download link)")
            return
        report(f"GET torrents.php download torrent {number}")
        with session() as client:
            try:
                response = client.get(
                    urljoin(site, item.download), timeout=30, allow_redirects=False
                )
            except (OSError, ValueError) as error:
                report(f"Skipped torrent {number} ({type(error).__name__})")
                return
            if stop_requested():
                return
            if "content-disposition" not in response.headers:
                report(
                    f"Skipped torrent {number} (HTTP {response.status_code}, no attachment)"
                )
                return
            data = response.content
        try:
            lt.load_torrent_buffer(data)
        except RuntimeError:
            report(f"Skipped invalid torrent {number}")
            return
        cache.store_torrent_by_key(source, data)
        cache.mark_grabbed(site, number)
        item.grabbed = True
        report(f"HTTP {response.status_code} received {len(data):,} bytes")
        return data, False


def download_torrents(listing, items, folder, *, report, cache, open_after=False):
    site = urljoin(listing.url, "/").rstrip("/")
    cache.store_sources(site, items)
    saved = 0
    for index, item in enumerate(items):
        if queue_cleared():
            break
        if stop_requested():
            return
        entry = cache.torrent_source(site, item.number)
        if entry is None:
            report(
                f"Skipped torrent {item.number} (no download link)",
                index + 1,
                len(items),
            )
            continue
        source, row = entry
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
        if result is None:
            continue
        data, _ = result
        # Two batches can save the same torrent to the same folder.
        with _downloads_lock:
            path = folder / f"{item.number}.torrent"
            copy = 1
            while path.exists():
                path = folder / f"{item.number} ({copy}).torrent"
                copy += 1
            with path.open("xb") as file:
                file.write(data)
        if open_after:
            os.startfile(path)
        saved += 1
        report(f"Saved torrent {item.number}", index + 1, len(items))
    return saved


def search_url(site, field, query):
    return site + "/torrents.php?" + urlencode({field: query})
