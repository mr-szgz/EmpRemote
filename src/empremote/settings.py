from functools import partial

from platformdirs import user_downloads_path
from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import NO_PROFILE
from .cache import CACHES
from .covers import MIB
from .images import IMAGE_PRESETS
from .jobs import Job
from .maintenance import inspect_disk
from .maintenance_ui import Maintenance
from .storage import STORAGE


class SessionSettings(dict):
    def value(self, key, default=None, *, type=None):
        return self.get(key, default)

    contains = dict.__contains__
    setValue = dict.__setitem__


class Settings(QWidget):
    kind = "Settings"

    def __init__(self, window):
        super().__init__(window)
        self.hide()
        self.host = window
        self.cache = window.cache
        outer = QVBoxLayout(self)
        scroll = QScrollArea(widgetResizable=True)
        self.scroll = scroll
        self.form_widget = QWidget()
        scroll.setWidget(self.form_widget)
        outer.addWidget(scroll)
        layout = QVBoxLayout(self.form_widget)
        workers = QFormLayout()
        self.default_downloads = "" if NO_PROFILE else str(user_downloads_path())
        self.downloads_folder = window.settings.value(
            "downloadsFolder", self.default_downloads
        )
        folder = QHBoxLayout()
        self.downloads = QLineEdit(readOnly=True)
        folder.addWidget(self.downloads)
        browse = QPushButton("Browse…")
        browse.setEnabled(not NO_PROFILE)
        browse.clicked.connect(self.choose_folder)
        folder.addWidget(browse)
        restore = QPushButton("Use Default")
        restore.setEnabled(not NO_PROFILE)
        restore.clicked.connect(lambda: self.downloads.setText(self.default_downloads))
        folder.addWidget(restore)
        workers.addRow("Downloads folder", folder)
        workers.addRow("Default folder", QLabel(self.default_downloads))
        self.downloads.textChanged.connect(self.changed)
        self.threads = QSpinBox(minimum=1, maximum=32)
        self.threads.setMaximumWidth(145)
        workers.addRow("General worker threads", self.threads)
        self.image_threads = QSpinBox(minimum=1, maximum=32)
        self.image_threads.setMaximumWidth(145)
        workers.addRow("Fetch Images worker threads", self.image_threads)
        self.image_threads.valueChanged.connect(self.changed)
        self.background_images = QCheckBox("Enable fetch images in background")
        self.background_images.toggled.connect(self.changed)
        workers.addRow(self.background_images)
        self.index_threads = QSpinBox(minimum=1, maximum=32)
        self.index_threads.setMaximumWidth(145)
        workers.addRow("Torrent detail indexing threads", self.index_threads)
        self.index_threads.valueChanged.connect(self.changed)
        layout.addLayout(workers)
        self.threads.valueChanged.connect(self.changed)
        group = QGroupBox("Cache")
        layout.addWidget(group)
        ages = QFormLayout(group)
        self.image_quality = QComboBox()
        self.image_quality.addItems(list(IMAGE_PRESETS))
        self.image_quality.setMaximumWidth(145)
        self.image_quality.setToolTip(
            "Applies to newly downloaded covers and previews. "
            "Lower quality uses less disk space."
        )
        ages.addRow("Image cache quality", self.image_quality)
        self.covers = window.cover_cache
        self.image_memory = QSpinBox(minimum=4, maximum=65536, suffix=" MiB")
        self.image_memory.setMaximumWidth(145)
        self.image_memory.setToolTip("Shared by decoded covers in all torrent grids.")
        self.image_usage = QLabel()
        self.clear_images = QPushButton("Clear")
        self.clear_images.setToolTip(
            "Release decoded grid covers. Keep images on disk."
        )
        self.clear_images.clicked.connect(self.covers.clear)
        self.covers.changed.connect(self.show_usage)
        self.show_usage()
        controls = QHBoxLayout()
        for control in (self.image_memory, self.image_usage, self.clear_images):
            controls.addWidget(control)
        controls.addStretch()
        ages.addRow("Image cache memory limit", controls)
        self.linked_size = QSpinBox(minimum=0, maximum=2_097_151, suffix=" KB")
        self.linked_size.setMaximumWidth(145)
        self.linked_size.setToolTip(
            "Uses the original linked image size (1 KB = 1,024 bytes). Set 0 to include all sizes. Covers are exempt."
        )
        ages.addRow("Minimum linked image size", self.linked_size)
        self.memory = QSpinBox(minimum=1, maximum=1024, suffix=" GiB")
        self.memory.setMaximumWidth(145)
        self.memory.setToolTip(
            "Limits DuckDB buffers for the disk cache. Total app memory can be higher. "
            "Very low limits can prevent large cache operations."
        )
        if not NO_PROFILE:
            ages.addRow("DuckDB memory limit", self.memory)
        self.age = QSpinBox(minimum=1, maximum=525600, suffix=" min")
        self.age.setMaximumWidth(145)
        self.age.setToolTip(
            "After this time, the next request for linked images rescans the torrent’s "
            "description links. Downloaded images stay cached."
        )
        ages.addRow("Reuse image link scans for", self.age)
        storage = QGroupBox("Storage")
        layout.addWidget(storage)
        form = QVBoxLayout(storage)
        self.table = QWidget()
        form.addWidget(self.table)
        grid = QGridLayout(self.table)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setColumnStretch(0, 2)
        grid.setHorizontalSpacing(8)
        grid.setColumnMinimumWidth(2, 96)
        for column, label in enumerate(["Cache", "Items", "Data size"]):
            grid.addWidget(
                QLabel(label), 0, column, Qt.AlignLeft if column == 0 else Qt.AlignRight
            )
        self.rows = {}
        for row, (table, (label, _)) in enumerate(CACHES.items(), 1):
            count, size = QLabel(), QLabel()
            clear = QPushButton("Clear")
            clear.setAccessibleName(f"Clear {label.lower()}")
            clear.clicked.connect(partial(self.clear, table))
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(count, row, 1, Qt.AlignRight)
            grid.addWidget(size, row, 2, Qt.AlignRight)
            grid.addWidget(clear, row, 3)
            self.rows[table] = count, size, clear
            if table == "torrent_files":
                self.storage = QComboBox()
                self.storage.setAccessibleName("Torrent file storage")
                self.storage.setToolTip(
                    "Applies immediately to new files. Migrate converts existing files offline."
                )
                for mode, (title, _, _) in STORAGE.items():
                    if mode != "files" or not NO_PROFILE:
                        self.storage.addItem(title, mode)
                self.storage.setCurrentIndex(
                    self.storage.findData(self.cache.torrent_storage)
                )
                self.storage.currentIndexChanged.connect(self.change_storage)
                self.migrate = QPushButton("Migrate", enabled=False)
                self.migrate.setAccessibleName("Migrate torrent files")
                self.migrate.clicked.connect(self.migrate_torrents)
                grid.addWidget(self.storage, row, 4)
                grid.addWidget(self.migrate, row, 5)
        self.total = QLabel()
        self.all = QPushButton("Clear all")
        self.all.clicked.connect(partial(self.clear, None))
        grid.addWidget(QLabel("Total"), len(CACHES) + 1, 0)
        grid.addWidget(self.total, len(CACHES) + 1, 2, Qt.AlignRight)
        grid.addWidget(self.all, len(CACHES) + 1, 3)
        self.job = Job(self.table, window.activity)
        self.cache.torrent_files_changed.connect(self.update_migration)
        self.job.finished.connect(self.update_migration)
        if not NO_PROFILE:
            self.maintenance = Maintenance(self)
            layout.addWidget(self.maintenance)
            self.job.finished.connect(partial(self.maintenance.setEnabled, True))
        self.buttons = QWidget()
        outer.addWidget(self.buttons)
        buttons = QHBoxLayout(self.buttons)
        buttons.addStretch()
        self.save_button = QPushButton("Save")
        self.reset_button = QPushButton("Reset")
        buttons.addWidget(self.reset_button)
        buttons.addWidget(self.save_button)
        layout.addStretch()
        self.age.valueChanged.connect(self.changed)
        self.image_quality.currentTextChanged.connect(self.changed)
        self.linked_size.valueChanged.connect(self.changed)
        self.image_memory.valueChanged.connect(self.changed)
        self.memory.valueChanged.connect(self.changed)
        self.save_button.clicked.connect(self.save)
        self.reset_button.clicked.connect(self.reset)
        self.reset()

    def change_storage(self):
        mode = self.storage.currentData()
        self.cache.torrent_storage = mode
        self.host.settings.setValue("torrentStorage", mode)
        self.update_migration()

    def update_migration(self):
        if self.isVisible() and not self.job.isActive() and not self.busy():
            self.migrate.setEnabled(self.cache.migration_needed())

    def migrate_torrents(self):
        self.cache_job("Migrate torrent files", self.cache.migrate_torrents)

    def busy(self):
        return not NO_PROFILE and self.maintenance.timer.isActive()

    def cache_job(self, name, operation):
        if not NO_PROFILE:
            self.maintenance.setEnabled(False)

        def work(*, report):
            stats = operation(report=report)
            return stats, None if NO_PROFILE else inspect_disk(self.cache)

        def complete(result):
            stats, disk = result
            self.render(stats)
            if not NO_PROFILE:
                self.maintenance.render(disk)

        self.job.start(name, work, complete)

    def refresh(self):
        if not self.job.isActive() and not self.busy():
            self.cache_job("Measure caches", self.cache.measure)

    def render(self, stats):
        for table, (count, size) in stats.items():
            items, volume, clear = self.rows[table]
            items.setText(f"{count:,}")
            volume.setText(QLocale().formattedDataSize(size))
            clear.setEnabled(count > 0)
        self.total.setText(
            QLocale().formattedDataSize(sum(size for _, size in stats.values()))
        )
        self.all.setEnabled(any(count for count, _ in stats.values()))

    def clear(self, table):
        label = "all caches" if table is None else "cached " + CACHES[table][0].lower()
        if (
            QMessageBox.question(
                self, "Clear cache", f"Clear {label}?", defaultButton=QMessageBox.No
            )
            == QMessageBox.Yes
        ):
            self.cache_job("Clear cache", partial(self.cache.clear, table))

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Downloads folder", self.downloads.text()
        )
        if folder:
            self.downloads.setText(folder)

    def show_usage(self):
        self.image_usage.setText(f"{self.covers.used / MIB:,.2f} MiB used")
        self.clear_images.setEnabled(bool(self.covers.used))

    def dirty(self):
        return (
            self.downloads.text() != self.downloads_folder
            or self.age.value() != self.cache.minutes
            or self.image_quality.currentText() != self.cache.image_quality
            or self.linked_size.value() != self.cache.linked_kb
            or self.image_memory.value() != self.covers.limit
            or self.memory.value() != self.cache.memory_gib
            or self.threads.value() != self.host.activity.threads
            or self.image_threads.value() != self.host.activity.image_threads
            or self.background_images.isChecked() != self.host.background_images.enabled
            or self.index_threads.value() != self.host.activity.index_threads
        )

    def changed(self):
        dirty = self.dirty()
        self.save_button.setEnabled(dirty)
        self.reset_button.setEnabled(dirty)

    def reset(self):
        self.downloads.setText(self.downloads_folder)
        self.threads.setValue(self.host.activity.threads)
        self.image_threads.setValue(self.host.activity.image_threads)
        self.background_images.setChecked(self.host.background_images.enabled)
        self.index_threads.setValue(self.host.activity.index_threads)
        self.age.setValue(self.cache.minutes)
        self.image_quality.setCurrentText(self.cache.image_quality)
        self.linked_size.setValue(self.cache.linked_kb)
        self.image_memory.setValue(self.covers.limit)
        self.memory.setValue(self.cache.memory_gib)
        self.changed()

    def save(self):
        self.covers.set_limit(self.image_memory.value())
        self.host.settings.setValue("imageMemoryMiB", self.covers.limit)
        if self.memory.value() != self.cache.memory_gib:
            self.cache.set_memory_limit(self.memory.value())
            self.host.settings.setValue("cacheMemoryGiB", self.cache.memory_gib)
        if self.downloads.text() != self.downloads_folder:
            self.downloads_folder = self.downloads.text()
            self.host.settings.setValue("downloadsFolder", self.downloads_folder)
        self.cache.minutes = self.age.value()
        self.cache.image_quality = self.image_quality.currentText()
        self.cache.linked_kb = self.linked_size.value()
        self.host.settings.setValue("minimumLinkedKB", self.cache.linked_kb)
        self.host.settings.setValue("imageCacheQuality", self.cache.image_quality)
        self.host.settings.setValue("cacheMinutes", self.cache.minutes)
        if self.threads.value() != self.host.activity.threads:
            self.host.activity.configure_threads(self.threads.value())
            self.host.settings.setValue("workerThreads", self.threads.value())
        if self.image_threads.value() != self.host.activity.image_threads:
            self.host.activity.configure_image_threads(self.image_threads.value())
            self.host.settings.setValue("imageThreads", self.image_threads.value())
        if self.index_threads.value() != self.host.activity.index_threads:
            self.host.activity.configure_index_threads(self.index_threads.value())
            self.host.settings.setValue("indexThreads", self.index_threads.value())
        if self.background_images.isChecked() != self.host.background_images.enabled:
            enabled = self.background_images.isChecked()
            self.host.settings.setValue("backgroundImages", enabled)
            self.host.background_images.configure(enabled)
        if not NO_PROFILE:
            self.host.settings.sync()
        self.changed()
        self.host.activity.write(
            "Applied settings for this session"
            if NO_PROFILE
            else "Saved application settings"
        )

    def can_close(self):
        if self.busy():
            return False
        if not self.dirty():
            return True
        choice = QMessageBox.question(
            self.host,
            "Application Settings",
            "Save changes before closing?",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        if choice == QMessageBox.Cancel:
            return False
        if choice == QMessageBox.Save:
            self.save()
        else:
            self.reset()
        return True
