from contextvars import Context, ContextVar
from queue import SimpleQueue
from threading import Event

from PySide6.QtCore import QTimer, Signal

_stop = ContextVar("stop", default=None)


def stop_requested():
    event = _stop.get()
    return event is not None and event.is_set()


class Job(QTimer):
    log_only = False
    progress = Signal(int, int)
    finished = Signal()

    def __init__(self, controls, activity, *, background=False, pool=None):
        super().__init__(controls)
        self.background = background
        self.controls = controls
        self.activity = activity
        self.pool = pool
        self.events = SimpleQueue()
        self.timeout.connect(self.poll)

    def report(self, message, done=0, total=0, *, step=None):
        self.events.put((message, done, total, step))

    def start(self, name, operation, receive, *, advance=None):
        if not self.background:
            self.controls.setEnabled(False)
        self.activity.begin(
            self, name, self.background, pool=self.pool, log_only=self.log_only
        )
        self.receive = receive
        self.advance = advance
        self.stop_event = Event()
        self.submit(operation)

    @property
    def cancelled(self):
        return self.stop_event.is_set()

    def cancel_sequence(self):
        self.stop_event.set()
        if self.future is None or self.future.cancel():
            self.finish()

    def finish(self, error=None):
        self.stop()
        self.error = error
        if not self.background:
            self.controls.setEnabled(True)
        self.activity.finish(self, error, cancelled=self.cancelled and error is None)
        self.finished.emit()

    def submit(self, operation):
        pool = self.activity.pool if self.pool is None else self.pool
        context = Context()
        context.run(_stop.set, self.stop_event)
        self.future = pool.submit(context.run, operation, report=self.report)
        super().start(60)

    def poll(self):
        if self.future is None:
            self.submit(self.pending)
            return
        finished = self.future.done()
        while not self.events.empty():
            message, done, total, step = self.events.get()
            self.activity.update_task(self, message, done, total, step=step)
            self.progress.emit(done, total)
        if not finished:
            return
        # Advance on the GUI thread, releasing the worker between items.
        future = self.future
        if (
            self.advance is not None
            and not self.cancelled
            and future.exception() is None
        ):
            step = self.advance(future.result())
            if step is not None:
                self.pending, delay = step
                self.future = None
                super().start(delay)
                return
        self.finish(future.exception())
        result = future.result()
        if not self.cancelled and self.receive is not None:
            self.receive(result)
