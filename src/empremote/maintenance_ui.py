from functools import partial

from PySide6.QtCore import QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QLabel,
    QProgressBar,
    QPushButton,
    QToolTip,
)

from .maintenance import compact, remove_installers


def size(n):
    return QLocale().formattedDataSize(n)


class FocusHelp:
    def focusInEvent(self, event):
        super().focusInEvent(event)
        QToolTip.showText(
            self.mapToGlobal(self.rect().bottomLeft()), self.toolTip(), self
        )

    def focusOutEvent(self, event):
        QToolTip.hideText()
        super().focusOutEvent(event)


class ActionButton(FocusHelp, QPushButton):
    pass


class Action:
    def __init__(self, grid, title, consequence):
        row = grid.rowCount()
        self.button = ActionButton(title, enabled=False)
        self.button.setToolTip(consequence)
        self.button.setAccessibleDescription(consequence)
        grid.addWidget(self.button, row, 0)
        self.values = [QLabel() for _ in range(3)]
        for column, label in enumerate(self.values, 1):
            grid.addWidget(label, row, column, Qt.AlignRight)
        self.stage = QLabel(wordWrap=True)
        self.bar = QProgressBar()
        grid.addWidget(self.stage, row + 1, 0, 1, 4)
        grid.addWidget(self.bar, row + 2, 0, 1, 4)
        self.bar.hide()
        self.stage.hide()

    def show_state(self, enabled, file_size="", reclaimable="", temporary=""):
        self.button.setEnabled(enabled)
        for label, value in zip(self.values, (file_size, reclaimable, temporary)):
            label.setText(value)

    def progress(self, text, done, total):
        self.stage.setText(text)
        self.stage.show()
        self.bar.setRange(0, total)
        self.bar.setValue(done)
        self.bar.setFormat("%v / %m")
        self.bar.show()


class Maintenance(QGroupBox):
    stage = Signal(str, int, int)

    def __init__(self, settings):
        super().__init__("Database maintenance")
        self.settings = settings
        self.host = settings.host
        self.cache = settings.cache
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self.finished)
        self.stage.connect(self.progress)
        grid = QGridLayout(self)
        for col, title in enumerate(("File size", "Reclaimable", "Temporary space"), 1):
            grid.addWidget(QLabel(title, wordWrap=True), 0, col, Qt.AlignRight)
            grid.setColumnStretch(col, 1)
        self.active = Action(
            grid, "Compact active database", "Pauses cache access during the rebuild."
        )
        self.cleanup = Action(
            grid,
            "Remove old installers",
            "Keeps current and pending updates and unfinished downloads.",
        )
        self.rows = [self.active, self.cleanup]
        self.active.button.clicked.connect(
            lambda: self.run(self.active, partial(compact, self.cache), self.compacted)
        )
        self.cleanup.button.clicked.connect(
            lambda: self.run(
                self.cleanup, partial(remove_installers, self.cache), self.recovered
            )
        )

    def render(self, stats):
        active, count, volume = stats
        self.active.show_state(
            bool(active.free),
            size(active.size),
            size(active.free),
            size(active.temporary),
        )
        self.cleanup.button.setText(
            f"Remove old installers ({count:,})" if count else "Remove old installers"
        )
        self.cleanup.show_state(bool(count), reclaimable=size(volume))

    def progress(self, message, done, total):
        self.running.progress(message, done, total)

    def report(self, message, done=0, total=0):
        self.stage.emit(message, done, total)

    def run(self, row, operation, receive):
        self.running = row
        self.receive = receive
        self.progress("Starting…", 0, 0)
        QTimer.singleShot(0, lambda: self.settings.scroll.ensureWidgetVisible(row.bar))
        self.settings.form_widget.setEnabled(False)
        self.settings.buttons.setEnabled(False)
        self.host.tabs.tabBar().setEnabled(False)
        self.host.connection.setEnabled(False)
        self.future = self.host.cache_pool.submit(operation, report=self.report)
        self.timer.start()

    def finished(self):
        if not self.future.done():
            return
        self.timer.stop()
        self.running.bar.hide()
        self.settings.form_widget.setEnabled(True)
        self.settings.buttons.setEnabled(True)
        self.host.tabs.tabBar().setEnabled(True)
        self.host.update_connection()
        self.receive(self.future.result())
        self.settings.refresh()

    def result(self, text):
        self.running.stage.setText(text)
        self.host.activity.write(f"[Maintenance] {text}")

    def compacted(self, sizes):
        before, after = sizes
        self.result(f"Previously {size(before)}. Recovered {size(before - after)}.")

    def recovered(self, amount):
        self.result(f"Recovered {size(amount)}")
