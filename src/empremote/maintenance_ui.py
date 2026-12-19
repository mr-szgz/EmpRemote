from functools import partial
from urllib.parse import urlsplit

from PySide6.QtCore import QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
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
    QWidget,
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


class Hint(FocusHelp, QLabel):
    pass


class ActionButton(FocusHelp, QPushButton):
    pass


class Action(QWidget):
    def __init__(self, title, hint, description):
        super().__init__()
        self.description = description
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.button = ActionButton(title, enabled=False)
        self.figures = QLabel(wordWrap=True)
        row.addWidget(self.button)
        row.addWidget(self.figures, 1)
        self.hint = Hint(hint, wordWrap=True)
        self.hint.setFocusPolicy(Qt.StrongFocus)
        self.hint.setAccessibleName(title)
        layout.addWidget(self.hint)
        self.stage = QLabel(wordWrap=True)
        self.bar = QProgressBar()
        layout.addWidget(self.stage)
        layout.addWidget(self.bar)
        self.bar.hide()
        self.stage.hide()

    def show_state(self, text, disabled):
        self.figures.setText(text)
        self.button.setEnabled(not disabled)
        tip = f"{self.description} {disabled}".strip()
        for widget in (self, self.hint, self.button):
            widget.setToolTip(tip)
            widget.setAccessibleDescription(tip)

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
        layout.addWidget(
            QLabel(
                f"{unique:,} unique · {len(review.items) - unique:,} conflicting · {sum(review.counts.values()) - len(review.items):,} identical"
            )
        )
        layout.addWidget(
            QLabel(
                "Select missing records to import. Older bookmarks may have been removed deliberately. "
                "Selecting a bookmark also imports its missing torrent record and account mapping. "
                "Checked conflicts are saved in a separate DuckDB file beside the cache. Current values stay unchanged. "
                "Nothing is sent to the tracker or deleted.",
                wordWrap=True,
            )
        )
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
                groups[group_key] = group
            key = " / ".join(map(str, record.key))
            child = QTreeWidgetItem(
                groups[group_key], [f"{key}  {record.title}".strip()]
            )
            child.setCheckState(0, Qt.Unchecked)
            child.setToolTip(0, child.text(0))
            if conflict:
                child.setText(1, "Keep current and save older copy")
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
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                "The Caches section shows logical data sizes. DuckDB can reuse free blocks inside a database file. "
                "Compaction returns space to Windows. Legacy compaction and removal estimates overlap.",
                wordWrap=True,
            )
        )
        self.active = Action(
            "Compact database",
            "Return unused space to Windows while keeping cached items.",
            "Pauses cache access while copying and checking all tables. Needs temporary space for the rebuilt database. External torrent files stay in place.",
        )
        self.older = Action(
            "Compact legacy database",
            "Shrink the older cache and keep its contents.",
            "Uses temporary space for a verified copy of empremote.duckdb. The active cache stays intact. No items are imported or removed.",
        )
        self.review = Action(
            "Review legacy cache…",
            "Review older items before deciding whether to remove the legacy database.",
            "Compares records locally. Imports need space for selected items and saved conflicts. Cache writes pause during import. Removal requires a separate confirmation.",
        )
        self.cleanup = Action(
            "Remove old installers",
            "Remove obsolete downloads and keep your app and cached items.",
            "Only completed EmpRemote installers older than the installed version qualify. Skips current, pending and in-progress updates. No temporary copy or cache pause.",
        )
        self.rows = [self.active, self.older, self.review, self.cleanup]
        for row in self.rows:
            layout.addWidget(row)
        self.remove = ActionButton("Remove legacy database…")
        self.remove.setToolTip(
            "Permanently remove the reviewed database, including skipped items. The active cache and separately saved conflicts stay in place."
        )
        self.remove.hide()
        self.review.layout().addWidget(self.remove)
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
                row.show_state("No legacy database", "No legacy database was found.")
            else:
                row.show_state(
                    f"File {size(disk.size)} · reusable {size(disk.free)} ({disk.free:,} bytes) · temporary estimate {size(disk.temporary)}",
                    "" if disk.free else "There are no free blocks to reclaim.",
                )
        self.review.show_state(
            f"Removal estimate {size(older.size)}" if older else "No legacy database",
            "" if older else "No legacy database was found.",
        )
        if not older:
            self.remove.hide()
        self.cleanup.show_state(
            f"{count:,} files · {size(volume)} recoverable",
            "" if count else "No obsolete installers were found.",
        )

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
        self.result(
            f"{size(before)} → {size(after)} · recovered {before - after:,} bytes"
        )

    def recovered(self, amount):
        self.result(f"Recovered {amount:,} bytes")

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
            self.result("Review cancelled. No changes made.")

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
            f"{review.stamp[1]:,} bytes. {len(review.items):,} records differ from the active cache. "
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
