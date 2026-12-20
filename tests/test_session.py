from contextlib import nullcontext
from unittest.mock import Mock

from empremote import auth, browser


def test_sign_in_replaces_encrypted_session(tmp_path, monkeypatch):
    monkeypatch.setattr(browser, "COOKIES", tmp_path / "session.bin")
    monkeypatch.setattr(browser, "_jar", None)
    monkeypatch.setattr(auth, "_worker", auth.WorkerSession())
    playwright = Mock()
    context = playwright.chromium.launch_persistent_context.return_value
    context.pages = [Mock(url=browser.SITE)]
    driver = Mock()
    monkeypatch.setattr(browser, "own_driver", driver)
    start = Mock(return_value=nullcontext(playwright))
    monkeypatch.setattr("playwright.sync_api.sync_playwright", start)
    cookie = {
        "name": "session",
        "domain": "www.empornium.sx",
        "path": "/",
        "secure": True,
        "expires": -1,
    }
    context.cookies.side_effect = [
        [dict(cookie, value=value)] for value in ("first-session", "second-session")
    ]
    browser.login(browser.SITE, report=Mock())
    assert b"first-session" not in browser.COOKIES.read_bytes()
    with auth.session() as first:
        assert first.cookies["session"] == "first-session"
    with auth.session() as same:
        assert same is first
    start.assert_called_once()
    browser.login(browser.SITE, report=Mock())
    with auth.session() as second:
        assert second is not first
        assert second.cookies["session"] == "second-session"
    assert start.call_count == 2
    assert driver.call_count == 2


def test_sign_in_driver_lifetime():
    import win32job
    from playwright.sync_api import sync_playwright

    from empremote.shutdown import browsers

    def processes():
        return win32job.QueryInformationJobObject(
            browsers, win32job.JobObjectBasicProcessIdList
        )

    manager = sync_playwright()
    with manager:
        pid = browser.own_driver(manager)
        assert pid in processes()
    assert pid not in processes()


def test_stop_during_request_spacing(monkeypatch):
    stopped = False

    def stop(seconds):
        nonlocal stopped
        stopped = True

    send = Mock()
    monkeypatch.setattr(auth, "sleep", stop)
    monkeypatch.setattr(auth, "stop_requested", lambda: stopped)
    monkeypatch.setattr(auth.Session, "send", send)
    with auth.TrackerSession() as client:
        assert client.get("https://test.invalid/") is None
    send.assert_not_called()


def test_request_spacing_across_sessions(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    now = [100.0]
    starts = []

    def advance(seconds):
        now[0] += seconds

    def send(self, request, **kwargs):
        starts.append(now[0])
        return Mock()

    monkeypatch.setattr(auth, "_next_request", 0)
    monkeypatch.setattr(auth, "monotonic", lambda: now[0])
    monkeypatch.setattr(auth, "sleep", advance)
    monkeypatch.setattr(auth.Session, "send", send)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(
            pool.map(
                lambda i: auth.TrackerSession().get(f"https://test.invalid/{i}"),
                range(4),
            )
        )
    assert starts == [100, 102, 104, 106]


def test_rotation_across_workers_and_restart(tmp_path, monkeypatch):
    import subprocess
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from requests import Request

    monkeypatch.setattr(browser, "COOKIES", tmp_path / "session.bin")
    monkeypatch.setattr(browser, "_jar", None)
    monkeypatch.setattr(auth, "_worker", auth.WorkerSession())
    monkeypatch.setattr(auth, "sleep", Mock())
    monkeypatch.setattr(auth, "_next_request", 0)
    browser.save_cookies(
        [
            {
                "name": name,
                "value": "initial",
                "domain": "127.0.0.1",
                "path": "/",
                "secure": False,
                "expires": -1,
            }
            for name in ("session", "obsolete")
        ]
    )
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen[self.path] = self.headers["Cookie"]
            if self.path == "/rotate":
                self.send_response(302)
                self.send_header("Location", "/next")
                self.send_header("Set-Cookie", "session=rotated; Path=/; HttpOnly")
                self.send_header("Set-Cookie", "obsolete=; Max-Age=0; Path=/")
                self.send_header(
                    "Set-Cookie", "extra=limited; Path=/private; Max-Age=3600"
                )
            else:
                self.send_response(200)
            self.end_headers()

    def rotate():
        with auth.session() as worker:
            worker.get(base + "/rotate", timeout=5)
            return worker

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        with auth.session() as client, ThreadPoolExecutor(1) as pool:
            queued = client.prepare_request(Request("GET", base + "/queued"))
            worker = pool.submit(rotate).result()
            assert worker is not client
            assert worker.cookies is client.cookies
            client.send(queued, timeout=5)
        assert b"rotated" not in browser.COOKIES.read_bytes()
        subprocess.run(
            [
                sys.executable,
                "-c",
                """
import sys
from pathlib import Path
from empremote import auth, browser
browser.COOKIES = Path(sys.argv[1])
with auth.session() as client:
    client.get(sys.argv[2], timeout=5)
""",
                str(browser.COOKIES),
                base + "/private/restart",
            ],
            check=True,
            timeout=15,
        )
        server.shutdown()
    assert set(seen["/rotate"].split("; ")) == {"session=initial", "obsolete=initial"}
    assert seen["/next"] == seen["/queued"] == "session=rotated"
    assert seen["/private/restart"] == "extra=limited; session=rotated"
