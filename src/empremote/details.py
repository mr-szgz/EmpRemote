import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from threading import Lock
from time import sleep
from urllib.parse import parse_qs, urljoin, urlsplit
from weakref import WeakValueDictionary

from bs4 import BeautifulSoup
from markdownify import markdownify
from playwright.sync_api import sync_playwright

from .browser import SITE
from .tracker import session


def torrent_id(value):
    text = str(value).strip()
    if "?" in text:
        return int(parse_qs(urlsplit(text).query)["id"][0])
    return int(text)


@dataclass
class Details:
    number: int
    title: str
    cover: str | None
    properties: dict
    links: list
    description: str
    files: list


def parse_details(page, url, number, tags):
    row = page.select_one("tr.group_torrent")
    cells = row.find_all("td", recursive=False)
    uploaded = page.select_one(".boxstat .time")
    description = page.select_one("#descbox .body")
    artwork = page.select_one("#coverimage")
    cover = urljoin(url, artwork.img["src"]) if artwork is not None else None
    sources = [urljoin(url, a["href"]) for a in description.select("a[href]")]
    sources.extend(
        re.findall(r"https?://[^\s<>]+", description.get_text(" ", strip=True))
    )
    links = list(
        dict.fromkeys(
            link
            for link in sources
            if urlsplit(link).scheme in {"http", "https"}
            and urlsplit(link).hostname != urlsplit(url).hostname
            and link != cover
        )
    )
    files = []
    for tr in page.select('div[id^="files_"] tr:not(.smallhead)'):
        columns = tr.find_all("td", recursive=False)
        if len(columns) == 2:
            files.append([cell.get_text(" ", strip=True) for cell in columns])
    properties = {
        "ID": str(number),
        "Category": row.select_one(".cats_icon").get_text(strip=True),
        "Size": cells[2].get_text(strip=True),
        "Seeders": cells[4].get_text(strip=True),
        "Leechers": cells[5].get_text(strip=True),
        "Snatched": cells[3].get_text(strip=True),
        "Uploaded": uploaded.get_text(strip=True),
        "Uploader": uploaded.find_parent("td")
        .get_text(" ", strip=True)
        .removesuffix(uploaded.get_text(strip=True))
        .strip(),
        "Files": ", ".join(
            span["title"] for span in page.select("td.filetypes span[title]")
        ),
        "Tags": ", ".join(tag["name"] for tag in tags),
        "Collages": ", ".join(
            a.get_text(strip=True) for a in page.select("table#collages a")
        ),
    }
    for element in description.select("script,style,img"):
        element.decompose()
    markdown = markdownify(str(description), strip=["a"], heading_style="ATX").strip()
    return Details(
        number,
        page.select_one(".details > h2").get_text(" ", strip=True),
        cover,
        properties,
        links,
        markdown,
        files,
    )


class IndexSession:
    """Share only the signed-in storage state across a batch's worker threads."""

    def __init__(self):
        self.lock = Lock()
        self.state = None

    @contextmanager
    def open(self):
        with self.lock:
            if self.state is None:
                with session() as client:
                    self.state = client.storage_state()
        with sync_playwright() as playwright:
            request = playwright.request.new_context(storage_state=self.state)
            yield request
            request.dispose()


def get_torrent(value, site=SITE, *, report=print, open_session=session):
    """Read the tracker group identified by a numeric ID or a torrents.php?id= URL."""
    number = torrent_id(value)
    url = f"{site}/torrents.php?id={number}"
    report("Opening tracker session")
    with open_session() as client:
        report(f"GET torrents.php ID {number}", 1, 4)
        response = client.get(url, fail_on_status_code=True)
        page = BeautifulSoup(response.body(), "html.parser")
        report(f"HTTP {response.status} reading torrent properties", 2, 4)
        auth = page.select_one('input[name="auth"]')["value"]
        sleep(1)
        report("POST torrents.php get_tags", 3, 4)
        result = client.post(
            urljoin(response.url, "/torrents.php?action=get_tags"),
            form={"groupid": str(number), "auth": auth},
            headers={"Referer": response.url, "X-Requested-With": "XMLHttpRequest"},
            fail_on_status_code=True,
        )
        tags = result.json()
        details = parse_details(page, response.url, number, tags)
        report(
            f"HTTP {result.status} read {len(tags)} tags and {len(details.links)} links",
            4,
            4,
        )
        return details


_lookups = WeakValueDictionary()
_lookups_lock = Lock()


def lookup(cache, site, number, refresh, *, report):
    return read_details(cache, site, number, refresh, session, report=report)[0]


def read_details(cache, site, number, refresh, open_session, *, report):
    with _lookups_lock:
        lock = _lookups.setdefault((site, number), Lock())
    with lock:
        if not refresh:
            data = cache.details(site, number)
            if data is not None:
                report(f"DuckDB hit for torrent {number}", 1, 1)
                return Details(**data), True
        details = get_torrent(number, site, report=report, open_session=open_session)
        cache.store_details(site, number, asdict(details))
        return details, False


def index_detail(cache, site, open_session, number, index, total, *, report):
    def progress(message, done=0, steps=0):
        report(f"Torrent {number} - {message}", index, total, step=(done, steps))

    result = read_details(cache, site, number, False, open_session, report=progress)
    report(f"Indexed torrent {number}", index + 1, total)
    return result
