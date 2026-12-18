from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue

from PySide6.QtCore import QTimer, Signal


class Job(QTimer):
    progress = Signal(int, int)
    finished = Signal()

    def __init__(self, controls, activity, *, background=False):
        super().__init__(controls)
        self.background = background
        self.controls = controls
        self.activity = activity
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.events = SimpleQueue()
        self.timeout.connect(self.poll)

    def report(self, message, done=0, total=0):
        self.events.put((message, done, total))

    def start(self, name, operation, receive):
        if not self.background:
            self.controls.setEnabled(False)
        self.activity.begin(self, name, self.background)
        self.receive = receive
        self.future = self.worker.submit(operation, report=self.report)
        super().start(60)

    def poll(self):
        finished = self.future.done()
        while not self.events.empty():
            message, done, total = self.events.get()
            self.activity.update_task(self, message, done, total)
            self.progress.emit(done, total)
        if finished:
            self.stop()
            if not self.background:
                self.controls.setEnabled(True)
            self.activity.finish(self, self.future.exception())
            self.finished.emit()
            self.receive(self.future.result())
