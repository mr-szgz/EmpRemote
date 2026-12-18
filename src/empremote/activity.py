from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from traceback import extract_tb

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QDockWidget,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)


@dataclass
class Task:
    name: str
    start: float
    background: bool
    done: int = 0
    total: int = 0


class Activity(QDockWidget):
    def __init__(self, window):
        super().__init__("Activity", window)
        self.setObjectName("activity")
        self.status = window.statusBar()
        self.active = {}
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.display)
        panel = QWidget()
        self.setWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 0, 4, 4)
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=5000)
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        layout.addWidget(self.log)
        self.progress = QProgressBar()
        self.hide_progress = QTimer(self, singleShot=True, interval=950)
        self.hide_progress.timeout.connect(self.progress.hide)
        self.progress.hide()
        layout.addWidget(self.progress)

    def write(self, text):
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log.appendPlainText(f"{stamp}  {text}")

    def begin(self, key, name, background=False):
        self.hide_progress.stop()
        self.clock.start()
        self.active[key] = Task(name, monotonic(), background)
        self.update_task(key, "Started")

    def update_task(self, key, message, done=0, total=0):
        task = self.active[key]
        task.done, task.total = done, total
        count = f"  {done:,}/{total:,}" if total else ""
        self.write(f"[{task.name}] {message}{count}")
        self.display()

    def finish(self, key, error=None):
        task = self.active.pop(key)
        result = "Completed" if error is None else f"Failed ({type(error).__name__})"
        self.write(f"[{task.name}] {result} in {monotonic() - task.start:.2f}s")
        if error is not None:
            for frame in extract_tb(error.__traceback__):
                self.write(f"    {frame.name}  {frame.filename}:{frame.lineno}")
        if self.active:
            self.display()
        else:
            self.clock.stop()
            if task.total and task.done == task.total:
                self.hide_progress.start()
            else:
                self.progress.hide()
            self.status.showMessage(
                f"{task.name}  {monotonic() - task.start:.2f}s", 4000
            )

    def display(self):
        # Keep foreground operations visible while previous covers finish.
        task = min(reversed(self.active.values()), key=lambda task: task.background)
        duration = int(monotonic() - task.start)
        self.status.showMessage(f"{task.name}  {duration // 60:02}:{duration % 60:02}")
        self.progress.setRange(0, task.total)
        self.progress.setValue(task.done)
        self.progress.setFormat("%v / %m")
        self.progress.show()
