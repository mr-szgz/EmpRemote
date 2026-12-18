# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Added a bookmark count to the Bookmarks toolbar.
- Added right-click actions to add or remove selected torrents from Favourites in bookmarks, search results, and collages.
- Added a Masonry layout alongside the default Grid layout for bookmarks, search results, and collages.
- Added right-click actions to add or remove one or more torrents from Favourites, skipping torrents already in the requested state.

### Changed

- Changed Bookmarks to load every page automatically when the cache is empty.
- Changed Refresh to stop at the first saved bookmark and show new bookmarks above existing results without clearing selections or filters.
- Updated bookmarks, search results, and collage grids to load saved tags and visible covers in batches.
- Kept the Activity progress bar visible after tasks finish.
- Moved Download below each torrent grid and placed Refresh beside it in Bookmarks.
- Improved cover scaling in Grid and Masonry layouts.
- Moved Download and Refresh below the torrent grid.

### Removed

- Removed the Load more and Load All buttons from Bookmarks.
- Replaced the Remove selected button with Remove from Favourites in the context menu.
- Removed redundant tag instructions, the single Tags tab, and the repeated Settings heading.
- Removed the old bookmark page loader and unused cache writes for search results and collage listings.
- Removed captions and title tooltips from torrent covers.
- Removed the Remove selected button from Bookmarks.

### Fixed

- Fixed Bookmarks starting empty instead of restoring the full saved list at startup.
- Fixed cover heights and scroll ranges in Masonry view.

## [0.4.1] - 2026-12-18

### Fixed

- Fixed a regression that prevented subscribed collage notifications from loading.

## [0.4.0] - 2026-12-18

### Added

- Added separate progress bars above the Activity log for overall progress and the current page or torrent, with counts and percentages.

### Fixed

- Fixed torrent lookups and indexing stopping when a torrent had no cover image.

## [0.3.0] - 2026-12-18

### Added

- Added a Minimize to Tray option to the View menu that defaults to on and remembers your choice between sessions.
- Added filters to include or exclude indexed tags in bookmarks, search results, and collage notifications.
- Added separate tabs for browsing torrents from subscribed collage notifications.

### Changed

- Changed search results and collage notifications to use the same cover grid as bookmarks.

## [0.2.0] - 2026-12-18

### Added

- Added the EmpRemote logo to the app window, Windows taskbar, installer, shortcuts, and installed apps list.
- Added minimize-to-tray support with a click to restore EmpRemote and a tray menu to show or quit the app.

### Changed

- Changed the default theme from Dracula to GitHub Dark while preserving saved theme choices.

## [0.1.0] - 2026-12-18

### Added

- Added a Qt desktop app with tracker selection, Chrome sign-in, service status, subscribed collages, and torrent and tag searches.
- Added a bookmark grid with incremental loading, multi-selection, torrent downloads, and server-side removal and cleanup.
- Added Load All to append remaining bookmark pages and index torrent details in the background.
- Added torrent lookup by ID or URL, a details dock with cover art and properties, and closable tabs for descriptions and file lists.
- Added gallery-dl scanning for links in torrent descriptions and a preview gallery in each torrent tab.
- Added a timestamped Activity log with automatic scrolling, a Copy logs button, separate progress bars for concurrent tasks, and elapsed time in the status bar.
- Added a DuckDB cache for bookmarks, collages, torrent details, images, and downloaded torrent files.
- Added draggable tabs, saved window and dock layouts, and theme selection with Dracula as the default.
- Added a Settings tab with cache usage, individual and combined cache clearing, and editable cache lifetime.
- Added a shared worker limit in Settings that defaults to one thread.
- Added mise tasks, a Windows installer, and checksum-verified updates.

### Fixed

- Fixed bookmark loading stopping at previously downloaded torrents.
