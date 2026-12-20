from functools import partial
from urllib.parse import urlsplit

from PySide6.QtCore import QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import legacy
from .maintenance import compact, legacy_path, remove_installers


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
    def __init__(self, grid, title, consequence=""):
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


class ReviewDialog(QDialog):
    def __init__(self, parent, review):
        super().__init__(parent)
        self.setWindowTitle("Review legacy cache")
        self.resize(740, 520)
        layout = QVBoxLayout(self)
        unique = sum(r.current is None for r in review.items)
        summary = QHBoxLayout()
        layout.addLayout(summary)
        for label, count in (
            ("Missing", unique),
            ("Conflicts", len(review.items) - unique),
            ("Identical", sum(review.counts.values()) - len(review.items)),
        ):
            summary.addWidget(QLabel(f"{label}  {count:,}"))
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Category or record", "Action when selected"])
        self.tree.setColumnWidth(0, 450)
        layout.addWidget(self.tree)
        groups = {}
        self.entries = {}
        for record in review.items:
            conflict = record.current is not None
            group_key = record.table, conflict
            if group_key not in groups:
                name = legacy.TABLES[record.table][0]
                group = QTreeWidgetItem(
                    self.tree,
                    [
                        name,
                        "Save conflict separately" if conflict else "Import missing",
                    ],
                )
                group.setFlags(
                    group.flags() | Qt.ItemIsAutoTristate | Qt.ItemIsUserCheckable
                )
                if record.table == "bookmarks" and not conflict:
                    group.setToolTip(
                        1, "Also imports missing torrent records and account mappings."
                    )
                if conflict:
                    group.setToolTip(
                        1,
                        "Saves older values in a separate DuckDB file. Current values stay unchanged.",
                    )
                groups[group_key] = group
            key = " / ".join(map(str, record.key))
            child = QTreeWidgetItem(
                groups[group_key], [f"{key}  {record.title}".strip()]
            )
            child.setCheckState(0, Qt.Unchecked)
            child.setToolTip(0, child.text(0))
            if conflict:
                child.setToolTip(1, f"Current {record.current}\nLegacy {record.old}")
            self.entries[record] = child
        for group in groups.values():
            group.setText(0, f"{group.text(0)} ({group.childCount():,})")
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.confirm = buttons.addButton(
            "Verify without importing", QDialogButtonBox.AcceptRole
        )
        self.tree.itemChanged.connect(self.update_choice)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_choice(self):
        self.confirm.setText(
            "Apply selection and verify"
            if any(
                self.tree.topLevelItem(i).checkState(0) != Qt.Unchecked
                for i in range(self.tree.topLevelItemCount())
            )
            else "Verify without importing"
        )

    def selected(self):
        chosen = {
            r for r, item in self.entries.items() if item.checkState(0) == Qt.Checked
        }
        return legacy.with_dependencies(self.entries, chosen)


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
        self.older = Action(grid, "Compact legacy database")
        self.review = Action(
            grid, "Review legacy cache…", "Importing pauses cache writes."
        )
        self.remove = ActionButton("Remove legacy database…")
        self.remove.setToolTip("Permanently deletes skipped records.")
        grid.addWidget(self.remove, grid.rowCount(), 0)
        self.remove.hide()
        self.cleanup = Action(
            grid,
            "Remove old installers",
            "Keeps current and pending updates and unfinished downloads.",
        )
        self.rows = [self.active, self.older, self.review, self.cleanup]
        self.active.button.clicked.connect(
            lambda: self.run(
                self.active, partial(compact, self.cache, False), self.compacted
            )
        )
        self.older.button.clicked.connect(
            lambda: self.run(
                self.older, partial(compact, self.cache, True), self.compacted
            )
        )
        self.review.button.clicked.connect(self.start_review)
        self.cleanup.button.clicked.connect(
            lambda: self.run(
                self.cleanup, partial(remove_installers, self.cache), self.recovered
            )
        )
        self.remove.clicked.connect(self.confirm_removal)

    def render(self, stats):
        active, older, count, volume = stats
        for row, disk in [(self.active, active), (self.older, older)]:
            if disk is None:
                row.show_state(False)
            else:
                row.show_state(
                    bool(disk.free),
                    size(disk.size),
                    size(disk.free),
                    size(disk.temporary),
                )
        self.review.show_state(
            older is not None, reclaimable="Full file on removal" if older else ""
        )
        self.older.button.setVisible(older is not None)
        for label in self.older.values:
            label.setVisible(older is not None)
        self.review.values[0].setText("" if older else "No legacy database")
        if not older:
            self.remove.hide()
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
        self.remove.hide()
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
        if not self.timer.isActive():
            self.settings.refresh()

    def result(self, text):
        self.running.stage.setText(text)
        self.host.activity.write(f"[Maintenance] {text}")

    def compacted(self, sizes):
        before, after = sizes
        self.result(f"Previously {size(before)}. Recovered {size(before - after)}.")

    def recovered(self, amount):
        self.result(f"Recovered {size(amount)}")

    def start_review(self):
        self.run(self.review, partial(legacy.review, self.cache), self.choose)

    def choose(self, review):
        dialog = ReviewDialog(self, review)
        if dialog.exec() == QDialog.Accepted:
            selection = dialog.selected()
            self.run(
                self.review,
                partial(legacy.migrate, self.cache, review, selection),
                self.verified,
            )
        else:
            self.result("Review cancelled.")

    def verified(self, result):
        self.verification, archive = result
        self.host.bookmark_ids = self.cache.site_bookmark_ids(
            urlsplit(self.host.site()).hostname
        )
        self.host.bookmarks_changed.emit()
        self.result(
            f"Verified. {len(self.verification.items):,} records differ from the active cache."
            + (f" Older copies saved in {archive}" if archive else "")
            + (
                " Removal unavailable because some tables were not reviewed."
                if self.verification.unreviewed
                else ""
            )
        )
        self.remove.setVisible(not self.verification.unreviewed)

    def confirm_removal(self):
        review = self.verification
        message = (
            f"Delete {legacy_path(self.cache)} permanently?\n"
            f"{size(review.stamp[1])}. {len(review.items):,} records differ from the active cache. "
            "Skipped items will be lost. Separately saved copies stay in place."
        )
        if (
            QMessageBox.question(
                self, "Remove legacy database", message, defaultButton=QMessageBox.No
            )
            == QMessageBox.Yes
        ):
            self.run(
                self.review, partial(legacy.retire, self.cache, review), self.recovered
            )
