from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from traceback import extract_tb

from PySide6.QtCore import QTimer, Signal
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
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
    pool: ThreadPoolExecutor
    log_only: bool
    done: int = 0
    total: int = 0
    step: tuple[str, int, int] | None = None


class Activity(QDockWidget):
    stop_requested = Signal()

    def __init__(self, window, threads=1, image_threads=4, index_threads=1):
        super().__init__("Activity", window)
        self.setObjectName("activity")
        self.status = window.statusBar()
        self.active = {}
        self.threads = self.pool_size = threads
        self.pool = ThreadPoolExecutor(max_workers=threads)
        self.image_threads = self.image_pool_size = image_threads
        self.image_pool = ThreadPoolExecutor(max_workers=image_threads)
        self.index_threads = self.index_pool_size = index_threads
        self.index_pool = ThreadPoolExecutor(max_workers=index_threads)
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.display)
        panel = QWidget()
        self.setWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 0, 4, 4)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop_all)
        buttons.addWidget(self.stop_button)
        buttons.addStretch()
        self.clear_button = QPushButton("Clear logs")
        buttons.addWidget(self.clear_button)
        self.copy_button = QPushButton("Copy logs")
        self.copy_button.clicked.connect(self.copy_logs)
        buttons.addWidget(self.copy_button)
        self.log = QPlainTextEdit(readOnly=True, maximumBlockCount=5000)
        self.clear_button.clicked.connect(self.log.clear)
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log.verticalScrollBar().rangeChanged.connect(self.scroll_to_bottom)
        self.bars = (QProgressBar(), QProgressBar())
        for bar in self.bars:
            bar.setMinimumHeight(22)
            layout.addWidget(bar)
        self.bars[1].hide()
        layout.addWidget(self.log, stretch=1)
        self.progress = self.bars[0]
        self.progress.setValue(0)
        self.progress.setFormat("Idle")

    def stop_all(self):
        self.stop_requested.emit()
        for pool in (self.pool, self.image_pool, self.index_pool):
            pool.shutdown(wait=False, cancel_futures=True)
        self.pool = ThreadPoolExecutor(max_workers=self.pool_size)
        self.image_pool = ThreadPoolExecutor(max_workers=self.image_pool_size)
        self.index_pool = ThreadPoolExecutor(max_workers=self.index_pool_size)
        # Batches cancel their own log-only workers and may finish synchronously.
        for job, task in tuple(self.active.items()):
            if not task.log_only:
                job.cancel_sequence()

    def configure_threads(self, threads):
        self.threads = threads
        if not self.busy(self.pool):
            self.pool.shutdown(wait=False)
            self.pool = ThreadPoolExecutor(max_workers=threads)
            self.pool_size = threads

    def busy(self, pool):
        return any(task.pool is pool for task in self.active.values())

    def configure_image_threads(self, threads):
        self.image_threads = threads
        if not self.busy(self.image_pool):
            self.image_pool.shutdown(wait=False)
            self.image_pool = ThreadPoolExecutor(max_workers=threads)
            self.image_pool_size = threads

    def configure_index_threads(self, threads):
        self.index_threads = threads
        if not self.busy(self.index_pool):
            self.index_pool.shutdown(wait=False)
            self.index_pool = ThreadPoolExecutor(max_workers=threads)
            self.index_pool_size = threads

    def copy_logs(self):
        QApplication.clipboard().setText(self.log.toPlainText())

    def scroll_to_bottom(self):
        scrollbar = self.log.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def write(self, text):
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        self.log.appendPlainText(f"{stamp}  {text}")
        self.scroll_to_bottom()

    def begin(self, key, name, background=False, *, pool=None, log_only=False):
        self.clock.start()
        self.active[key] = Task(
            name, monotonic(), background, self.pool if pool is None else pool, log_only
        )
        self.update_task(key, "Started")

    def update_task(self, key, message, done=0, total=0, *, step=None):
        task = self.active[key]
        task.done, task.total = done, total
        if step is not None:
            task.step = (message, *step)
        count = f"  {done:,}/{total:,}" if total else ""
        self.write(f"[{task.name}] {message}{count}")
        if not task.log_only:
            self.display()

    def finish(self, key, error=None, *, cancelled=False):
        task = self.active.pop(key)
        if self.index_pool_size != self.index_threads:
            self.configure_index_threads(self.index_threads)
        if self.image_pool_size != self.image_threads:
            self.configure_image_threads(self.image_threads)
        if self.pool_size != self.threads:
            self.configure_threads(self.threads)
        result = "Completed" if error is None else f"Failed ({type(error).__name__})"
        if cancelled:
            result = "Cancelled"
        self.write(f"[{task.name}] {result} in {monotonic() - task.start:.2f}s")
        if error is not None:
            self.write(f"    {error}")
            for frame in extract_tb(error.__traceback__):
                self.write(f"    {frame.name}  {frame.filename}:{frame.lineno}")
        if self.active:
            self.display()
        else:
            self.clock.stop()
            self.bars[1].hide()
            self.progress.setRange(0, 100)
            self.progress.setValue(100 if result == "Completed" else 0)
            self.progress.setFormat(f"{task.name}   {result}")
            self.status.showMessage(
                f"{task.name}  {monotonic() - task.start:.2f}s", 4000
            )

    def display(self):
        # Keep foreground operations visible while previous covers finish.
        tasks = sorted(
            (item for item in self.active.values() if not item.log_only),
            key=lambda item: item.background,
        )
        task = tasks[0]
        duration = int(monotonic() - task.start)
        self.status.showMessage(f"{task.name}  {duration // 60:02}:{duration % 60:02}")
        rows = [(item.name, item.done, item.total) for item in tasks[:2]]
        if len(rows) == 1 and task.step is not None:
            rows.append(task.step)
        for bar, (name, done, total) in zip(self.bars, rows):
            bar.setRange(0, total)
            bar.setValue(done)
            bar.setFormat(f"{name}   %v / %m   (%p%)")
            bar.show()
        for bar in self.bars[len(rows) :]:
            bar.hide()
