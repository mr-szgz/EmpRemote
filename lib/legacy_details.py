"""Former EMP page requests, kept for reference outside the application package."""

from urllib.parse import urljoin

from bs4 import BeautifulSoup


def request_details(client, site, number):
    """Read a group page using a caller-supplied authenticated session."""
    response = client.get(f"{site}/torrents.php?id={number}", timeout=30)
    return BeautifulSoup(response.content, "html.parser"), response.url


def request_tags(client, page, url, number):
    auth = page.select_one('input[name="auth"]')["value"]
    response = client.post(
        urljoin(url, "/torrents.php?action=get_tags"),
        data={"groupid": str(number), "auth": auth},
        headers={"Referer": url, "X-Requested-With": "XMLHttpRequest"},
        timeout=30,
    )
    return response.json()
