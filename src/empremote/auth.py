"""Per-worker HTTP sessions sharing the signed-in browser cookies."""

from contextlib import contextmanager
from threading import Lock, local
from time import monotonic, sleep

from requests import Session

from . import browser

_request_lock = Lock()
_next_request = 0.0


class TrackerSession(Session):
    def send(self, request, **kwargs):
        global _next_request
        with _request_lock:
            sleep(max(0, _next_request - monotonic()))
            # A different worker may have rotated the session during the wait.
            request.headers.pop("Cookie", None)
            request.prepare_cookies(self.cookies.copy())
            _next_request = monotonic() + 2
        response = super().send(request, **kwargs)
        response.raise_for_status()
        return response


class WorkerSession(local):
    client = None


_worker = WorkerSession()


@contextmanager
def session():
    cookies = browser.shared_cookies()
    if _worker.client is None or _worker.client.cookies is not cookies:
        if _worker.client is not None:
            _worker.client.close()
        _worker.client = TrackerSession()
        _worker.client.cookies = cookies
    yield _worker.client
