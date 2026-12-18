from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from traceback import extract_tb

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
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
    step: tuple[str, int, int] | None = None


class Activity(QDockWidget):
    def __init__(self, window, threads=1):
        super().__init__("Activity", window)
        self.setObjectName("activity")
        self.status = window.statusBar()
        self.active = {}
        self.threads = self.pool_size = threads
        self.pool = ThreadPoolExecutor(max_workers=threads)
        self.bars = []
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.display)
        panel = QWidget()
        self.setWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 0, 4, 4)
        self.copy_button = QPushButton("Copy logs")
        self.copy_button.clicked.connect(self.copy_logs)
        layout.addWidget(self.copy_button, alignment=Qt.AlignRight)
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=5000)
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log.verticalScrollBar().rangeChanged.connect(self.scroll_to_bottom)
        self.progress_layout = QVBoxLayout()
        layout.addLayout(self.progress_layout)
        layout.addWidget(self.log, stretch=1)
        self.progress = QProgressBar()
        self.hide_progress = QTimer(self, singleShot=True, interval=950)
        self.hide_progress.timeout.connect(self.progress.hide)
        self.progress.hide()
        self.progress_layout.addWidget(self.progress)
        self.bars.append(self.progress)

    def configure_threads(self, threads):
        self.threads = threads
        if not self.active:
            self.pool.shutdown(wait=False)
            self.pool = ThreadPoolExecutor(max_workers=threads)
            self.pool_size = threads

    def copy_logs(self):
        QApplication.clipboard().setText(self.log.toPlainText())

    def scroll_to_bottom(self):
        scrollbar = self.log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def write(self, text):
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log.appendPlainText(f"{stamp}  {text}")
        self.scroll_to_bottom()

    def begin(self, key, name, background=False):
        self.hide_progress.stop()
        self.clock.start()
        self.active[key] = Task(name, monotonic(), background)
        self.update_task(key, "Started")

    def update_task(self, key, message, done=0, total=0, *, step=None):
        task = self.active[key]
        task.done, task.total = done, total
        if step is not None:
            task.step = (message, *step)
        count = f"  {done:,}/{total:,}" if total else ""
        self.write(f"[{task.name}] {message}{count}")
        self.display()

    def finish(self, key, error=None, *, cancelled=False):
        task = self.active.pop(key)
        result = "Completed" if error is None else f"Failed ({type(error).__name__})"
        if cancelled:
            result = "Cancelled"
        self.write(f"[{task.name}] {result} in {monotonic() - task.start:.2f}s")
        if error is not None:
            for frame in extract_tb(error.__traceback__):
                self.write(f"    {frame.name}  {frame.filename}:{frame.lineno}")
        if self.active:
            self.display()
        else:
            self.clock.stop()
            for bar in self.bars[1:]:
                bar.hide()
            if self.pool_size != self.threads:
                self.configure_threads(self.threads)
            if task.total and task.done == task.total:
                self.hide_progress.start()
            else:
                self.progress.hide()
            self.status.showMessage(
                f"{task.name}  {monotonic() - task.start:.2f}s", 4000
            )

    def display(self):
        # Keep foreground operations visible while previous covers finish.
        tasks = sorted(self.active.values(), key=lambda item: item.background)
        task = tasks[0]
        duration = int(monotonic() - task.start)
        self.status.showMessage(f"{task.name}  {duration // 60:02}:{duration % 60:02}")
        rows = []
        for item in tasks:
            rows.append((item.name, item.done, item.total))
            if item.step is not None:
                rows.append(item.step)
        while len(self.bars) < len(rows):
            bar = QProgressBar()
            self.progress_layout.addWidget(bar)
            self.bars.append(bar)
        for bar, (name, done, total) in zip(self.bars, rows):
            bar.setRange(0, total)
            bar.setValue(done)
            bar.setFormat(f"{name}   %v / %m   (%p%)")
            bar.show()
        for bar in self.bars[len(rows) :]:
            bar.hide()
