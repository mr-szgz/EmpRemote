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
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


@dataclass
class Task:
    name: str
    start: float
    background: bool
    pool: ThreadPoolExecutor
    done: int = 0
    total: int = 0
    step: tuple[str, int, int] | None = None


class Activity(QDockWidget):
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
        self.progress_area = QScrollArea(widgetResizable=True)
        self.progress_area.setFrameShape(QScrollArea.NoFrame)
        bars = QWidget()
        self.progress_layout = QVBoxLayout(bars)
        self.progress_layout.setContentsMargins(0, 0, 0, 0)
        self.progress_area.setWidget(bars)
        self.progress_area.setFixedHeight(22)
        layout.addWidget(self.progress_area)
        layout.addWidget(self.log, stretch=1)
        self.progress = QProgressBar()
        self.progress.setMinimumHeight(22)
        self.progress.setValue(0)
        self.progress.setFormat("Idle")
        self.progress_layout.addWidget(self.progress)
        self.bars.append(self.progress)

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

    def begin(self, key, name, background=False, *, pool=None):
        self.clock.start()
        self.active[key] = Task(
            name, monotonic(), background, self.pool if pool is None else pool
        )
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
            for frame in extract_tb(error.__traceback__):
                self.write(f"    {frame.name}  {frame.filename}:{frame.lineno}")
        if self.active:
            self.display()
        else:
            self.clock.stop()
            for bar in self.bars[1:]:
                bar.hide()
            self.progress_area.setFixedHeight(
                max(22, self.progress.sizeHint().height())
            )
            self.progress.setRange(0, 100)
            self.progress.setValue(100 if result == "Completed" else 0)
            self.progress.setFormat(f"{task.name}   {result}")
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
        count = min(len(rows), 5)
        height = max(22, self.progress.sizeHint().height())
        self.progress_area.setFixedHeight(
            count * height + (count - 1) * self.progress_layout.spacing()
        )
        while len(self.bars) < len(rows):
            bar = QProgressBar()
            bar.setMinimumHeight(22)
            self.progress_layout.addWidget(bar)
            self.bars.append(bar)
        for bar, (name, done, total) in zip(self.bars, rows):
            bar.setRange(0, total)
            bar.setValue(done)
            bar.setFormat(f"{name}   %v / %m   (%p%)")
            bar.show()
        for bar in self.bars[len(rows) :]:
            bar.hide()
