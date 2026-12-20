import json
from http.cookiejar import DefaultCookiePolicy
from threading import Lock

import win32crypt
from platformdirs import user_data_path
from requests.cookies import RequestsCookieJar, create_cookie

from . import APP, NO_PROFILE
from .jobs import stop_requested
from .shutdown import own_driver

if not NO_PROFILE:
    PROFILE = user_data_path(APP, appauthor=False) / "Chrome"
    COOKIES = PROFILE.parent / "session.bin"
SITE = "https://www.empornium.sx"
_cookie_lock = Lock()
_jar = RequestsCookieJar() if NO_PROFILE else None


class TrackerCookies(RequestsCookieJar):
    def extract_cookies(self, response, request):
        if "Set-Cookie" not in response.info():
            return
        with _cookie_lock:
            super().extract_cookies(response, request)
            # A response from before a new sign-in belongs to the old session.
            if self is _jar:
                self.clear_expired_cookies()
                save_cookies(
                    [
                        {
                            "name": cookie.name,
                            "value": cookie.value,
                            "domain": cookie.domain,
                            "path": cookie.path,
                            "secure": cookie.secure,
                            "expires": -1 if cookie.expires is None else cookie.expires,
                        }
                        for cookie in self
                    ]
                )

    def copy(self):
        with _cookie_lock:
            return super().copy()


def shared_cookies():
    global _jar
    with _cookie_lock:
        if _jar is None:
            jar = TrackerCookies(
                policy=DefaultCookiePolicy(
                    strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain
                )
            )
            for record in load_cookies(COOKIES.read_bytes()):
                cookie = create_cookie(
                    record["name"],
                    record["value"],
                    domain=record["domain"],
                    path=record["path"],
                    secure=record["secure"],
                    expires=None if record["expires"] == -1 else int(record["expires"]),
                )
                cookie.domain_specified = cookie.domain_initial_dot
                jar.set_cookie(cookie)
            _jar = jar
        return _jar


def login(site, *, report):
    global _jar
    from playwright.sync_api import sync_playwright

    report("Waiting for sign-in in Chrome")
    manager = sync_playwright()
    with manager as playwright:
        own_driver(manager)
        context = playwright.chromium.launch_persistent_context(
            PROFILE, channel="chrome", headless=False
        )
        page = context.pages[0]
        page.goto(site + "/index.php", wait_until="domcontentloaded")
        username = page.locator("#userinfo_username a")
        while not username.count() and not stop_requested():
            page.wait_for_timeout(200)
        if stop_requested():
            context.close()
            return
        cookies = context.cookies([SITE, "https://www.emparadise.rs", page.url])
        context.close()
    with _cookie_lock:
        save_cookies(cookies)
        _jar = None


def save_cookies(cookies):
    encrypted = win32crypt.CryptProtectData(json.dumps(cookies).encode(), APP)
    pending = COOKIES.with_suffix(".tmp")
    pending.write_bytes(encrypted)
    pending.replace(COOKIES)


def load_cookies(encrypted):
    _, data = win32crypt.CryptUnprotectData(encrypted)
    return json.loads(data)


if __name__ == "__main__":
    login(SITE, report=print)
