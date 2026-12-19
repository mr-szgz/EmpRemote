from collections import deque
from functools import partial

from PySide6.QtCore import QObject, QTimer

from .grid import TorrentBatch, TorrentGrid, fetch_cover
from .jobs import Job
from .torrents import TorrentTab


class BackgroundImages(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.enabled = window.settings.value("backgroundImages", False, type=bool)
        self.queue = deque()
        self.scan = Job(self, window.activity, background=True)
        self.batch = TorrentBatch(self, window.activity)
        self.timer = QTimer(self, singleShot=True, interval=150)
        self.timer.timeout.connect(self.scan_when_idle)
        window.cache.sources_changed.connect(self.refresh)
        window.activity.stop_requested.connect(self.stop)
        window.host.currentTextChanged.connect(self.change_site)

    def configure(self, enabled):
        self.enabled = enabled
        if enabled:
            self.refresh()
        else:
            self.stop()

    def stop(self):
        self.timer.stop()
        self.queue.clear()
        if self.scan.isActive():
            self.scan.cancel_sequence()
        if self.batch.isActive():
            self.batch.cancel_sequence()

    def change_site(self):
        self.stop()
        self.refresh()

    def refresh(self):
        # Drop unclaimed items immediately. Rebuild from the cache after priority work.
        self.queue.clear()
        if self.enabled:
            self.timer.start()

    def priority_active(self):
        details = self.window.details
        if (
            details.delay.isActive()
            or details.job.isActive()
            or details.loader.isActive()
        ):
            return True
        for tab in self.window.tab_widgets():
            if isinstance(tab, TorrentGrid) and (
                tab.view.loader.isActive()
                or (tab.isVisible() and (tab.awaiting_cache or tab.cover_queue))
            ):
                return True
            if isinstance(tab, TorrentTab) and (
                tab.gallery.timer.isActive() or tab.gallery.loader.isActive()
            ):
                return True
        return False

    def scan_when_idle(self):
        if self.scan.isActive() or self.batch.isActive() or self.priority_active():
            self.timer.start()
            return
        self.scan.pool = self.window.activity.image_pool
        self.scan.start(
            "Find missing covers",
            partial(self.window.cache.missing_covers, self.window.site()),
            self.start_batch,
        )

    def start_batch(self, items):
        if self.timer.isActive() or self.priority_active():
            self.refresh()
            return
        if items:
            # Unknown covers need individual lookups. Known URLs share a download.
            self.targets = {}
            by_url = {}
            for number, url in items:
                if url is None or url not in by_url:
                    self.queue.append((number, url))
                    self.targets[number] = [number]
                    if url is not None:
                        by_url[url] = number
                else:
                    self.targets[by_url[url]].append(number)
            activity = self.window.activity
            self.batch.start(
                "Background images",
                activity.image_pool,
                activity.image_pool_size,
                self.queue,
                partial(fetch_cover, self.window.cache, self.window.site()),
                self.display,
                shared=True,
            )

    def display(self, result):
        if self.priority_active():
            self.refresh()
        number, data = result
        if data is None:
            return 0
        for tab in self.window.tab_widgets():
            if isinstance(tab, TorrentGrid):
                for target in self.targets[number]:
                    if target in tab.view.numbers:
                        tab.display_image((target, data))
        return 0
