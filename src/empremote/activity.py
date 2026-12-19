from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from time import monotonic
from traceback import extract_tb

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QHBoxLayout,
    QLabel,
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
    locked: QWidget | None = None
    paused: bool = False
    ending: str = ""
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
        # Link extraction and extra images must never consume a cover worker.
        self.linked_pool = ThreadPoolExecutor(max_workers=2)
        self.destroyed.connect(partial(self.linked_pool.shutdown, wait=False))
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
        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)
        self.bars = []
        self.controls = []
        self.labels = []
        self.add_row()
        self.add_row()
        layout.addWidget(self.log, stretch=1)
        self.progress = self.bars[0]
        self.progress.setValue(0)
        self.progress.setFormat("Idle")
        self.progress.show()

    def add_row(self):
        row = QHBoxLayout()
        self.rows.addLayout(row)
        controls = QueueControls(self)
        row.addWidget(controls)
        self.controls.append(controls)
        label = QLabel()
        label.hide()
        row.addWidget(label)
        self.labels.append(label)
        bar = QProgressBar()
        bar.setMinimumHeight(22)
        row.addWidget(bar, 1)
        bar.hide()
        self.bars.append(bar)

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

    def begin(
        self, key, name, background=False, *, pool=None, log_only=False, locked=None
    ):
        if locked is not None:
            locked.setEnabled(False)
        self.clock.start()
        self.active[key] = Task(
            name,
            monotonic(),
            background,
            self.pool if pool is None else pool,
            log_only,
            locked,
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
        if task.locked is not None and not any(
            other.locked is task.locked for other in self.active.values()
        ):
            task.locked.setEnabled(True)
        if self.index_pool_size != self.index_threads:
            self.configure_index_threads(self.index_threads)
        if self.image_pool_size != self.image_threads:
            self.configure_image_threads(self.image_threads)
        if self.pool_size != self.threads:
            self.configure_threads(self.threads)
        result = "Completed" if error is None else f"Failed ({type(error).__name__})"
        if cancelled:
            result = "Cancelled"
        elif task.ending == "Clearing" and error is None:
            result = "Cleared"
        self.write(f"[{task.name}] {result} in {monotonic() - task.start:.2f}s")
        if error is not None:
            self.write(f"    {error}")
            for frame in extract_tb(error.__traceback__):
                self.write(f"    {frame.name}  {frame.filename}:{frame.lineno}")
        if self.active:
            self.display()
        else:
            self.clock.stop()
            for controls in self.controls:
                controls.unbind()
            for label in self.labels:
                label.hide()
            for bar in self.bars[1:]:
                bar.hide()
            self.progress.setRange(0, 100)
            self.progress.setValue(100 if result == "Completed" else 0)
            self.progress.setFormat(f"{task.name}   {result}")
            self.status.showMessage(
                f"{task.name}  {monotonic() - task.start:.2f}s", 4000
            )

    def display(self):
        # Keep foreground operations visible while previous covers finish.
        tasks = sorted(
            ((key, item) for key, item in self.active.items() if not item.log_only),
            key=lambda pair: pair[1].background,
        )
        task = tasks[0][1]
        duration = int(monotonic() - task.start)
        self.status.showMessage(f"{task.name}  {duration // 60:02}:{duration % 60:02}")
        rows = []
        for index, (key, item) in enumerate(tasks):
            if index == len(self.bars):
                self.add_row()
            self.controls[index].bind(key, item)
            state = item.ending or ("Paused" if item.paused else "")
            name = f"{item.name} ({state})" if state else item.name
            rows.append((name, item.done, item.total))
        for controls in self.controls[len(tasks) :]:
            controls.unbind()
        if len(rows) == 1 and task.step is not None:
            rows.append(task.step)
        # Qt hides the bar text while the total is unknown.
        for label, bar, (name, done, total) in zip(self.labels, self.bars, rows):
            label.setText(name)
            label.setVisible(total == 0)
            bar.setRange(0, total)
            bar.setValue(done)
            bar.setFormat(f"{name}   %v / %m   (%p%)")
            bar.show()
        for label in self.labels[len(rows) :]:
            label.hide()
        for bar in self.bars[len(rows) :]:
            bar.hide()


class QueueControls(QWidget):
    def __init__(self, activity):
        super().__init__()
        self.activity = activity
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.pause = QPushButton("Pause")
        self.stop = QPushButton("Stop")
        self.clear = QPushButton("Clear")
        self.pause.clicked.connect(self.toggle_pause)
        self.stop.clicked.connect(self.stop_queue)
        self.clear.clicked.connect(self.clear_queue)
        self.clear.setToolTip("Remove waiting items and let active items finish")
        self.stop.setToolTip("Cancel active items and remove waiting items")
        for button in (self.pause, self.stop, self.clear):
            row.addWidget(button)
        self.hide()

    def unbind(self):
        self.hide()
        self.key = self.task = None

    def bind(self, key, task):
        self.key = key
        self.task = task
        self.pause.setText("Resume" if task.paused else "Pause")
        self.pause.setVisible(not task.ending)
        self.clear.setVisible(not task.ending)
        self.setVisible(task.ending != "Stopping")

    def toggle_pause(self):
        self.task.paused = not self.task.paused
        self.key.set_paused(self.task.paused)
        self.activity.display()

    def stop_queue(self):
        self.task.ending = "Stopping"
        self.activity.display()
        self.key.cancel_sequence()

    def clear_queue(self):
        self.task.ending = "Clearing"
        self.activity.display()
        self.key.clear_sequence()
