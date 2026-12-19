"""Per-worker HTTP sessions sharing the signed-in browser cookies."""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock, local
from time import monotonic, sleep

from requests import Session

from . import NO_PROFILE, browser
from .jobs import stop_requested

_request_lock = Lock()
_next_request = 0.0
_sending = ContextVar("sending", default=False)


class TrackerSession(Session):
    def send(self, request, **kwargs):
        global _next_request
        with _request_lock:
            # Redirects belong to an in-flight request and need a response.
            if not _sending.get() and stop_requested():
                return
            sleep(max(0, _next_request - monotonic()))
            if not _sending.get() and stop_requested():
                return
            # A different worker may have rotated the session during the wait.
            request.headers.pop("Cookie", None)
            request.prepare_cookies(self.cookies.copy())
            _next_request = monotonic() + 2
        token = _sending.set(True)
        response = super().send(request, **kwargs)
        _sending.reset(token)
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
        if NO_PROFILE:
            _worker.client.trust_env = False
        _worker.client.cookies = cookies
    yield _worker.client
