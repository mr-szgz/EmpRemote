# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.47.0] - 2026-12-20

### Added

- Showed pending jobs and individual wait times when quitting from the window, tray or updater. Added a confirmed Force Quit action that stays available when the app stops responding.

### Fixed

- Stopped queued work and released the database before exit.
- Prevented canceled updates from starting on a later quit. Kept progress visible until the Windows installer opened.

## [0.46.0] - 2026-12-19

### Changed

- Queued bookmark additions and removals from all grids in click order with one progress entry.
- Combined notification clears from the main grid and individual groups. Overlapping selections added only new targets.

### Fixed

- Kept completed bookmark changes and notification clears visible when stopping a job or clearing its queue.

## [0.45.0] - 2026-12-19

### Changed

- Shared one linked-image queue across torrent grids. Added selections joined the running job without repeating torrents or resetting progress.
- Kept Fetch Linked Images available for new selections, including while paused. Fetch All Linked Images included filtered and offscreen torrents.

## [0.44.0] - 2026-12-19

### Changed

- Loaded missing primary covers automatically as torrents came into view in Grid and Masonry.
- Prioritized visible covers after scrolling or filtering and kept Fetch Images available for the entire grid.

### Fixed

- Fixed a Windows freeze when reading cached cover dimensions while drawing the interface.

## [0.43.0] - 2026-12-19

### Added

- Added a checkmark for snatched torrents beside the bookmark position in Grid and Masonry.
- Added a bottom-left cover badge showing the reported torrent size when known.

## [0.42.0] - 2026-12-19

### Changed

- Paged torrent grids on demand and made the scrollbar cover the full filtered result set immediately.
- Kept sorting, filters, tag counts, selection and whole-grid actions consistent across unloaded pages.
- Stabilized Grid and Masonry scrolling as covers loaded and the window resized.

## [0.41.0] - 2026-12-19

### Added

- Added a shared image cache memory limit, live usage and a Clear button in Settings → Cache. Clearing decoded covers kept disk images intact.

### Changed

- Moved grid cover reads and decoding off the UI thread and prioritized visible covers across tabs.
- Kept cover dimensions and orientation available after eviction and grouped Masonry layout updates.

## [0.40.0] - 2026-12-19

### Changed

- EmpRemote starts with a fresh version 3 cache. Previous databases stay on disk and are ignored. Cached listings and images will repopulate as you browse.

### Removed

- Removed legacy database review, import, compaction and removal from Settings. Active database compaction, installer cleanup and torrent storage conversion remain available.

## [0.39.0] - 2026-12-19

### Added

- Clear Filters shows all torrents in the current grid while keeping its source, sort order, layout and Selection Mode.

### Changed

- Each grid now remembers Selection Mode, title and tag filters, tag search and tag scope across restarts.
- Individual collages, notification groups, rankings and Related Torrents tabs remember their own sorting and filters when reopened.

## [0.38.1] - 2026-12-19

### Fixed

- Corrected shared poster badges in Grid and Masonry to include the current torrent. A pair now shows 2 on each cover. Unique posters have no badge, and Torrent Details still lists only the other matches.

## [0.38.0] - 2026-12-19

### Changed

- Separated Cache preferences from the Storage table in Settings.
- Aligned database sizes, reclaimable space and temporary space estimates in Database maintenance. Removed repeated descriptions and duplicate size labels.
- Renamed “Preview link lifetime” to “Reuse image link scans for” in Settings and added a tooltip explaining when links are rescanned.

## [0.37.0] - 2026-12-19

### Added

- Remembered the selected collage and notification group independently across restarts, including both All options. Each grid restores its choice by name when the list loads.

### Changed

- Hid cover badges for single matches in Grid and Masonry. Torrent Details still lists every related torrent, including a single match.

## [0.36.0] - 2026-12-19

### Added

- Added Fetch All Linked Images to every torrent grid. It includes filtered, offscreen and deferred torrents.
- Added Minimum linked image size in Settings. The default is 10 KB. Set it to 0 KB to include all sizes. The cutoff uses original download sizes and leaves primary covers unchanged.

### Changed

- Limited Fetch Linked Images to the torrents selected when the batch starts. Both actions share progress and Stop controls.
- Excluded undersized linked images from new cache writes, previews and gallery counts. With filtering enabled, older previews without a recorded original size are fetched again when requested.

## [0.35.0] - 2026-12-19

### Added

- Added Database maintenance below Caches in Settings. It shows database sizes, reusable space and estimated temporary storage, with progress and measured savings for each action.
- Added verified compaction for the active and legacy databases. EmpRemote checks the rebuilt schema, indexes, row counts and checksums before replacing a file.
- Added offline review and selective import of legacy cache records. Current values stay in place. You can save conflicting copies separately and confirm removal of the older database after verification.
- Added cleanup for completed installer downloads older than the installed version. Current, pending and in-progress updates stay in place.

## [0.34.0] - 2026-12-19

### Added

- Added a storage selector beside Torrent files in Settings. Choose Zstd 1 or 3, LZ4, gzip 1 or 6, ZIP Deflate 6, uncompressed or automatic DuckDB storage, or raw files on disk. The choice applies immediately to new writes.
- Added Migrate to convert only cached torrents that use a different storage setting. Conversion runs offline in the background and can resume after an interruption.

### Changed

- Switched new torrent files to independent Zstd level 1 compression for faster random reads. Existing files keep their current format until you choose Migrate.

## [0.33.0] - 2026-12-19

### Changed

- Sped up tag counts and torrent grid lookups by storing tags, cover URLs and upload dates separately. Existing caches upgrade locally on first use without downloading torrents again.
- Reused parsed Torrent Details for unchanged listings and files while keeping tracker status and peer counts current. Refresh still reads the torrent file again.

## [0.32.0] - 2026-12-19

### Added

- Added Related Torrents to Torrent Details and a match count on covers in Grid and Masonry. Select a related title to jump to it or open it in a temporary grid when the current view excludes it.
- Added local poster matching for possible alternate releases on the same tracker. EmpRemote indexes cached primary covers in the background without downloading them again. Linked gallery images are excluded and releases stay separate.

## [0.31.0] - 2026-12-19

### Added

- Remembered the selected ranking and result limit across restarts. The first fetch uses both choices even when the tracker changes the ranking order.

### Changed

- Renamed Top 10 to Top Torrents while preserving saved tab positions, layouts, sorting and filters.
- Replaced Refresh with Fetch Bookmarks, Fetch Rankings, Fetch Collages and Fetch Notifications in the corresponding grids.

## [0.30.0] - 2026-12-19

### Added

- Added Fetch Linked Images beside Fetch Images in every torrent grid. It scans description links for all results, including hidden and offscreen torrents, and reuses cached scans and images. Track or stop the batch in Activity.
- Added arrows, a position indicator, and mouse-wheel navigation to the Torrent Details cover preview. Browsing linked images leaves the primary cover and Orientation unchanged.

### Changed

- Gave linked images separate workers so slow scans and downloads no longer hold up torrent covers. Fetch Images remains cover-only.

## [0.29.0] - 2026-12-19

### Added

- Added three tag scopes. All Tags shows the current tracker’s locally indexed tags. Current View includes every result before filtering. On-Screen Torrents follows fully and partially visible tiles as you browse.

### Changed

- Moved Tags into a dock below Torrent Details to give the grid more room. Move, float, or hide the dock and reopen it from View. Each grid keeps its own search and tag filters when you switch tabs.

## [0.28.0] - 2026-12-19

### Added

- Added New to every torrent grid’s status filter. It shows torrents you haven’t snatched or bookmarked, including grabbed-only torrents. Existing saved status selections retain their meaning.

### Fixed

- Kept active filters and sort order when refreshing a grid. Selected tags stay visible at zero matches and update as details load.
- Reordered bookmarks when a refresh changes their Snatched or Grabbed status.

## [0.27.0] - 2026-12-19

### Added

- Added Open Torrents, Download Torrents, and Download to Folder to the right-click menu in every torrent grid. Right-click a selected torrent to act on the whole selection, or another torrent to act on it alone.
- Added Clear Notifications with the selected count to the right-click menu in Notifications and individual notification groups.

## [0.26.0] - 2026-12-19

### Changed

- Kept tabs, filters, and selection available while updating bookmarks, removing snatched bookmarks, clearing notifications, opening torrents, or downloading files.
- Gave overlapping batches separate progress and controls in Activity. Each batch keeps its original selection and download destination.

### Fixed

- Kept completed notification clears in sync across open groups after Stop, leaving unprocessed notifications intact.
- Prevented simultaneous downloads of the same torrent from choosing the same filename.

## [0.25.0] - 2026-12-19

### Added

- Remembered orientation, torrent status, and size filters independently for Search, Bookmarks, Collages, Notifications, and Top 10 across restarts. Saved size selections include multiple ranges and the 25 GB and up preset.

### Fixed

- Kept size and status filters active when results reload.

## [0.24.0] - 2026-12-19

### Added

- Added an Orientation filter to every torrent grid. Choose Portrait or Landscape, or keep All Orientations to include torrents without covers. Square covers count as Landscape.
- Added Orientation to Torrent Details. Both the filter and the details panel update as covers load.

### Changed

- Renamed the Index Details button to Fetch Details in torrent grids.

## [0.23.0] - 2026-12-19

### Changed

- Replaced the Top 10 size presets with a Limit field that accepts 1 to 500 torrents and defaults to 100.
- Showed one ranking at a time in a continuous list, with additional pages loaded automatically in rank order.

## [0.22.0] - 2026-12-19

### Added

- Added sorting by seeder count, Snatched status, and Grabbed status to every torrent grid. Choose either direction without changing filters, or select Tracker order to restore the original sequence.
- Kept Grid and Masonry results in the selected order as more torrents loaded or account status changed.

## [0.21.0] - 2026-12-19

### Changed

- Replaced the global Stop button in Activity with Pause, Stop, and Clear beside each queue’s progress bar. Pause keeps waiting items for Resume. Stop cancels the queue. Clear removes waiting items and lets active items finish.
- Gave every active queue its own row in Activity, including when more than two queues run at once.

## [0.20.0] - 2026-12-19

### Added

- Added a Top 10 tab with selectable torrent rankings and Top 100, 250, and 500 views that share indexed details.
- Added five image cache quality presets for new covers and previews, with Medium selected by default.
- Added a DuckDB memory limit for the disk cache. It defaults to 4 GiB and takes effect when you save settings.

### Changed

- Resized and compressed newly cached images as WebP and logged the original and compressed sizes.

### Fixed

- Marked torrents as grabbed after successful `.torrent` downloads, including background indexing.
- Counted seeding and previously snatched torrents as both grabbed and snatched, and leeching torrents as grabbed.
- Kept Grabbed and Snatched filters and open torrent properties in sync across grids.

## [0.19.0] - 2026-12-19

### Changed

- Deferred loading cached bookmarks and notifications until their tabs open. Cards and covers now load in batches of 128 as you scroll.
- Kept bookmark badges available at startup without loading the Bookmarks grid.

### Fixed

- Preserved the order of results when sorting or clearing a filter in a partially loaded grid.
- Prevented a pending cache read from undoing a newer bookmark change on screen.

## [0.18.0] - 2026-12-19

### Added

- Added a Launch button beside Sign In to open the selected tracker in the default browser.

### Changed

- Renamed the torrent menu actions to Bookmark and Remove Bookmark and updated activity messages to match.
- Clarified the Selection Mode label, shortened sort options, and removed redundant tooltips from torrent grids.

## [0.17.1] - 2026-12-19

### Fixed

- Fixed an empty Loading torrents dialog that overlapped the startup progress window. Slow history loads now show progress inside the Torrents tab.

## [0.17.0] - 2026-12-19

### Added

- Added Grabbed, Snatched, and Bookmarked to Torrent Details.
- Added bookmark icons and a status filter beside Sizes in every torrent grid.
- Added progress dialogs with step names and counters for slow startup and torrent history loads.

### Changed

- Changed Clear Notifications to show the selected count and clear those notifications immediately without a confirmation prompt.
- Displayed file extensions and counts in separate columns in Torrent Details.
- Loaded torrent history in pages of 128 rows and kept up to three pages in memory while scrolling.
- Moved database reads off the main thread during startup and restored bookmarks and notifications in batches.

### Fixed

- Kept the status filter and selections in other grids intact when removing a bookmark.

## [0.16.1] - 2026-12-18

### Fixed

- Fixed a startup issue where unreachable image hosts could stop all background workers. Cover and preview downloads now skip unavailable images and continue through the queue.
- Fixed link scans and torrent indexing so one broken item no longer stops the batch. Missing items remain eligible for later scans.
- Fixed torrent downloads to skip unavailable or invalid files and count only files saved.

## [0.16.0] - 2026-12-18

### Added

- Added a Clear logs button to the Activity panel to clear displayed messages without interrupting running tasks.

## [0.15.0] - 2026-12-18

### Added

- Browse tracker notifications by group or open a group in its own tab. Scans combine torrents from every page and show new items as they arrive.
- Restore notifications from the local cache at startup. Refresh scans every page again and updates open groups.
- Clear selected notifications after confirming the count. Clearing is permanent. Stopping a batch leaves completed clears in effect.

## [0.14.0] - 2026-12-18

### Added

- Added automatic gallery-dl scans for supported links when viewing torrent details. Hover over a thumbnail in the Images group to see a larger preview.
- Added Hide Snatched and Hide Grabbed filters to Bookmarks. Hide Snatched is on by default.
- Added Remove Snatched to remove snatched bookmarks across all pages after confirmation.
- Added sortable columns for cached torrent files, covers, grab and snatch status, file counts, and link counts in Torrents.

### Changed

- Made included tags match any selected tag. Click a tag to cycle through included, excluded, exclusive, and cleared. Exclusive matches still respect exclusions.
- Saved grid layouts, sort orders, bookmark filters, and Torrents column settings between sessions.
- Displayed each file extension and its count on a separate row in Torrent Details. Tags, Files, and Extensions start collapsed. The app remembers which groups you expand or collapse between sessions.

### Fixed

- Fixed duplicate image loads by sharing previews between the properties list and the torrent tab.
- Skipped automatic image scans when browsing lists with Torrent Details hidden.
- Fixed bookmark refreshes so they update grab and snatch status across all pages while retaining cached bookmarks.
- Preserved active filters when only bookmark status changed.

## [0.13.0] - 2026-12-18

### Added

- Added `--no-profile` to launch EmpRemote without reading or writing user data. Settings, cookies, and cached items stay in memory for the session.
- Added an optional setting to fetch missing torrent covers in the background while image downloads are idle.
- Added exception messages to the Activity log alongside error types and tracebacks. Review copied logs for sensitive URLs and file paths before sharing.

### Changed

- Made cover downloads follow the grid’s sort order and prioritize torrents that match the current filters.
- Made background downloads yield to grid and preview requests, then skip covers already fetched.

### Fixed

- Fixed cover previews in Torrent Details so they fit the available space when resizing the pane.
- Stopped treating the tracker's missing artwork placeholder as a torrent cover.
- Fixed missing covers when switching grids while earlier downloads were being cancelled.
- Fixed background downloads so a shared cover appears on every matching torrent.
- Stopped automatically starting another image batch after a failed batch.

## [0.12.0] - 2026-12-18

### Added

- Added Stop to Activity to cancel queued and running work across tabs, including indexing and image downloads. Requests already in progress may take time to finish.

### Changed

- Made torrent grids show titles until covers arrive and display each cover as it downloads during indexing.
- Made Bookmarks fetch missing covers when reopening saved listings without reindexing torrents.

## [0.11.0] - 2026-12-18

### Added

- Added Open Torrent to save a separate `.torrent` file and open it in the default client. The cached copy stays available even if the client deletes the file.
- Added a Downloads folder setting with an option to restore the system default.
- Added Open in Browser to the torrent context menu to open the listing on EMP.

### Changed

- Made Download save selected torrents directly to the configured folder. Renamed the folder picker action to Download to Folder.
- Numbered duplicate downloads to preserve existing files.

## [0.10.0] - 2026-12-18

### Changed

- Collages now uses the Bookmarks grid with sorting, filters, selection, and downloads. Browse all subscribed collages together or open one in a separate tab.
- Opening Collages no longer loads listings or indexes torrents. Use Refresh to load listings, Fetch Images to get covers, and Index Details to index missing details. Tiles show titles until covers are available.

### Fixed

- Fixed Fetch Images failures caused by older bookmarks with missing download links. EmpRemote starts with a fresh cache and leaves the old file on disk. Refresh Bookmarks to repopulate the cache.

## [0.9.0] - 2026-12-18

### Added

- Added sorting by size, title, and upload date to every torrent grid, with an option to restore tracker order.
- Added collapsible folders with file counts and a summary of file counts by extension to Torrent Details.

### Changed

- Limited Activity to two progress bars and moved individual worker updates to the log.
- Switched indexing, Torrent Details, and Refresh to read metadata from cached `.torrent` files with libtorrent. EMP marks a torrent as grabbed when the app downloads a missing file.
- Shared cached files between indexing, viewing properties, and saving torrents. Linked previously cached files to their EMP listing IDs.
- Limited opening torrents by ID or listing URL to entries with a known download link or cached file.
- Shared the encrypted sign-in session across workers and spaced tracker requests at least two seconds apart.

### Removed

- Removed bulk bookmark cleanup. Bookmark and Remove Bookmark still apply to selected torrents.
- Removed requests for torrent details pages and separate tag lists.

### Fixed

- Excluded the file table header from the Files list and file counts in Torrent Details.
- Stopped EmpRemote from downloading other bookmarks when removing a bookmark.
- Kept cached torrent files accessible after clearing torrent listings.
- Skipped history entries and saved tabs that lacked both a download link and a cached file.

## [0.8.0] - 2026-12-18

### Added

- Added a size filter to every torrent grid. Select multiple ranges or choose “25 GB and up” alongside title and tag filters.
- Added click-to-select mode, Select All, Select None, and Invert Selection to torrent grids.

### Changed

- Renamed Cleanup to Bulk remove bookmarks and moved it to the footer. The confirmation now names the account and explains that removal includes hidden and unselected matches across all pages.

## [0.7.0] - 2026-12-18

### Added

- Added Fetch Images to download and cache missing covers across the entire grid, including filtered and offscreen torrents.
- Added separate thread settings for general tasks, image downloads, and torrent detail indexing.
- Added overall and per-worker progress bars in Activity for image downloads and detail indexing.
- Added full-value tooltips and Ctrl+C copying to Torrent Details.

### Changed

- Updated Bookmarks to show new torrents as each page arrives.
- Limited Refresh to updating the bookmark list.
- Changed torrent grids to show cached covers without waiting for scrolling.
- Grouped tags, collages, file types, links, and files in Torrent Details with item counts and collapsible lists.

## [0.6.0] - 2026-12-18

### Added

- Added a live title filter above each torrent grid that works alongside tag filters.

## [0.5.1] - 2026-12-18

### Fixed

- Opening EmpRemote again now restores the existing window, including when minimized to the system tray, and prevents duplicate tray icons.

## [0.5.0] - 2026-12-18

### Added

- Added a bookmark count to the Bookmarks toolbar.
- Added a Masonry layout alongside the default Grid layout for bookmarks, search results, and collages.
- Added right-click actions to bookmark one or more torrents or remove their bookmarks, skipping torrents already in the requested state.

### Changed

- Changed Bookmarks to load every page automatically when the cache is empty.
- Changed Refresh to stop at the first saved bookmark and show new bookmarks above existing results without clearing selections or filters.
- Updated bookmarks, search results, and collage grids to load saved tags and visible covers in batches.
- Kept the Activity progress bar visible after tasks finish.
- Moved Download below each torrent grid and placed Refresh beside it in Bookmarks.
- Improved cover scaling in Grid and Masonry layouts.

### Removed

- Removed the Load more and Load All buttons from Bookmarks.
- Replaced the Remove selected button with Remove Bookmark in the context menu.
- Removed redundant tag instructions, the single Tags tab, and the repeated Settings heading.
- Removed the old bookmark page loader and unused cache writes for search results and collage listings.
- Removed captions and title tooltips from torrent covers.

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
