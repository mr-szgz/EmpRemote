from collections import deque
from contextvars import Context, ContextVar
from queue import SimpleQueue
from threading import Event

from PySide6.QtCore import QTimer, Signal

_job = ContextVar("job", default=None)


def stop_requested():
    job = _job.get()
    return job is not None and job.cancelled


def queue_cleared():
    """Wait between items in operations that run a loop in one future."""
    job = _job.get()
    if job is None:
        return False
    job.ready.wait()
    return job.cleared


class Job(QTimer):
    log_only = False
    progress = Signal(int, int)
    finished = Signal()
    clearing = Signal()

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

    def start(self, name, operation, receive, *, advance=None, lock_ui=None):
        if self.isActive():
            concurrent = Job(
                self.controls, self.activity, background=self.background, pool=self.pool
            )
            concurrent.finished.connect(concurrent.deleteLater)
            return concurrent.start(
                name, operation, receive, advance=advance, lock_ui=lock_ui
            )
        if lock_ui is None:
            lock_ui = not self.background
        self.activity.begin(
            self,
            name,
            self.background,
            pool=self.pool,
            log_only=self.log_only,
            locked=self.controls if lock_ui else None,
        )
        self.receive = receive
        self.advance = advance
        self.stop_event = Event()
        self.cleared = False
        self.ready = Event()
        self.ready.set()
        self.submit(operation)
        return self

    @property
    def cancelled(self):
        return self.stop_event.is_set()

    def set_paused(self, paused):
        if paused:
            self.ready.clear()
            if self.future is not None and self.future.cancel():
                self.future = None
        else:
            self.ready.set()

    def cancel_sequence(self):
        self.stop_event.set()
        self.clear_sequence()

    def clear_sequence(self):
        self.cleared = True
        self.clearing.emit()
        self.ready.set()
        if self.future is None or self.future.cancel():
            self.finish()

    def finish(self, error=None):
        self.stop()
        self.pending = None
        self.error = error
        self.activity.finish(self, error, cancelled=self.cancelled and error is None)
        self.finished.emit()

    def submit(self, operation):
        pool = self.activity.pool if self.pool is None else self.pool
        context = Context()
        self.pending = operation
        context.run(_job.set, self)
        self.future = pool.submit(context.run, operation, report=self.report)
        super().start(60)

    def publish_progress(self, message, done, total, step):
        self.activity.update_task(self, message, done, total, step=step)
        self.progress.emit(done, total)

    def poll(self):
        if self.future is None:
            if self.ready.is_set():
                self.submit(self.pending)
            else:
                super().start(60)
            return
        finished = self.future.done()
        while not self.events.empty():
            message, done, total, step = self.events.get()
            self.publish_progress(message, done, total, step)
        if not finished:
            return
        if (
            self.advance is None
            and not self.ready.is_set()
            and self.future.exception() is None
        ):
            return
        # Advance on the GUI thread, releasing the worker between items.
        future = self.future
        if (
            self.advance is not None
            and not self.cancelled
            and future.exception() is None
        ):
            step = self.advance(future.result())
            if step is not None and not self.cleared:
                self.pending, delay = step
                self.future = None
                super().start(delay)
                return
        receive = self.receive
        cancelled = self.cancelled
        self.finish(future.exception())
        result = future.result()
        if not cancelled and receive is not None:
            receive(result)


class QueueJob(Job):
    """Append batches on the GUI thread, including while a completed future awaits polling."""

    changed = Signal()

    def __init__(self, owner, activity, *, pool=None, background=True):
        super().__init__(owner, activity, background=background, pool=pool)
        self.waiting = deque()
        self.targets = set()
        self.clearing.connect(self.discard)
        self.finished.connect(self.reset_queue)

    def discard(self):
        self.waiting.clear()
        self.changed.emit()

    def reset_queue(self):
        self.targets.clear()
        self.discard()

    @property
    def accepting(self):
        return not self.isActive() or (
            self.advance == self.advance_batch and not self.cleared
        )

    def enqueue(self, name, operation, count, receive=None, *, keys=()):
        self.targets.update(keys)
        batch = (operation, count, receive)
        if self.isActive():
            self.waiting.append(batch)
            self.total += count
            done = self.activity.active[self].done
        else:
            self.offset = 0
            self.total = count
            done = 0
            self.start(
                name,
                self.activate(batch),
                None,
                advance=self.advance_batch,
                lock_ui=False,
            )
        super().publish_progress(f"Queued {count:,}", done, self.total, None)
        self.changed.emit()

    def activate(self, batch):
        operation, self.count, self.apply = batch
        return operation

    def publish_progress(self, message, done, total, step):
        if self.advance == self.advance_batch:
            done, total = self.offset + done, self.total
        super().publish_progress(message, done, total, step)

    def advance_batch(self, result):
        if self.apply is not None:
            self.apply(result)
        self.offset += self.count
        if self.waiting:
            return self.activate(self.waiting.popleft()), 0
