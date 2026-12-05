# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.3.0] - 2026-12-05

### Added

- **Remote size**, **Local size**, **Remote date**, **Local date** and **Match** columns for
  both file and folder rows. Folder rows total the sizes below them (`~` while some sizes
  are unknown, `—` while none is known); a folder's local date is its newest matched local
  file. The Match column keeps the match source (`same path`, `other folder`, `ambiguous`).
- **Files to delete** toolbar menu: **Select files to delete**, **Move to _removed folder…**,
  **Delete permanently…** and **Show list…**. Every move or delete asks first and shows the
  count, the size and a sample of paths. Right-click a folder for **Review files to delete
  in this folder…**. Nothing is deleted automatically.
- **More > Reset columns** restores the default widths, visibility and sort order.
- Every column can be resized by dragging, with a small minimum width; the widths are saved
  and restored within sane limits.

- **More > Find nested duplicate folder** (read-only until confirmed): checks only
  `<Output>/<URL base folder>` (for example `<Output>/FBNeo`), reports its file count and
  size per subfolder, and offers to move its files to the matching relative paths under
  Output. Existing files are kept, nothing is deleted, and the rest of the share is never
  scanned.

### Changed

- The Update column reads `None` when nothing changed (it used to read `Current`). Files
  show `New`, `Update` or `To delete`; folder rows read `12 upd, 3 new, 5 to delete`.
  Internal statuses, filters, the Status column, the log and the CSV report keep their
  names.
- Files to delete are only checked inside the local folders of the scanned remote folders.
  A file counts as to delete when no remote file matched it, including name matches in any
  scanned folder. Local sub-folders that have no remote counterpart are not checked.

- Files whose listing shows only a rounded size now get one exact size request each on
  the first scan (cached afterwards), instead of trusting the rounded number.

- After a download run the files are read from disk again. Each file's Local size,
  Local date, Match and Update value are refreshed, the Remote size cell shows the exact size
  instead of the live `downloaded/total` text, and rows that are now `None` drop out of the
  list when **Only changes** is on (folders with nothing left drop out too). Only the folders
  that received files are listed again, and the saved local index is updated for them; the
  Index label shows the new time. Nothing else on the share is scanned.

### Fixed

- A file that the client reports as downloaded must now match its expected size. When the
  server sends no Content-Length, the size from the listing is used. A short transfer keeps its
  partial file, is not reported as Downloaded, and is listed as **Incomplete** with a Retry.
- Match by name no longer crosses into another scanned remote folder. A local file in a folder
  that belongs to another remote folder of the scan (for example `nes\game.7z` for a remote
  `spectrum/game.7z`) is never the match of a remote file, so the file is **New** and goes to
  its own folder. The other file is left alone, and Removed detection uses the same rule.
  Name matching still works for files in unrelated folders, such as a reorganised flat folder.
- Download targets are checked before a run. A target inside another scanned remote folder falls
  back to the mapped path with a `[path]` log line. Two remote files that resolve to one local
  path, or a path that is the matched file of another remote file, are skipped with a `[path]`
  line instead of overwriting.
- After a run, a file that was written somewhere other than its mapped path is marked
  **Incomplete** with the reason **Wrong location** instead of Downloaded.

- A same-size local file that was skipped is labelled `Skipped (already here)` instead of
  `✓ Skipped`, so a skipped file is never shown as downloaded.

- Local-only folders (for example `_Extra`, or a nested `FBNeo` folder inside a scanned
  folder) are no longer listed, counted or offered for deletion as removed files.

- Sizes now use one unit base (1 KB = 1024 bytes) everywhere: the Size and Local size
  columns, the status bar volume, log lines and the size sort order. Before, sizes read
  from listings were parsed as decimal KB/MB while the app displayed binary units, so
  files that matched the server were shown as "Update" with sizes about 2.4% smaller
  than the file on disk.
- Listings that show a rounded size (for example "886 KB") are read as an approximate
  hint, with the rounding tolerance kept alongside it. The hint never marks a file
  Current by itself: the exact size is still read from the server before comparing.
- Scan and listing-page caches written by earlier builds no longer keep sizes that were
  derived from rounded listings (they are always whole multiples of 1000 bytes). Those
  files are probed once more on the next scan; caches written from now on carry a
  `sizes_v` marker and are trusted as written. Older caches still load.
- Downloads no longer re-create the URL base folder inside Output (the reported
  `Output\FBNeo\a2600\...` duplicate layout). The one path rule is now
  `<Output>\<path relative to the URL base>`, e.g. `Output\a2600\file.7z`, for
  Download New, Download Updates, Download All, Download Selected, folder-scoped and
  entire-site downloads, with or without a Compare folder. Existing Update rows keep
  the exact local path they were matched at. A safety guard logs and corrects any plan
  (including old resume/retry targets) that would create `<Output>\<URL base folder>`;
  Site `downloads/` stripping and its legacy migration keep working.
- The local compare-folder index no longer appears to rebuild on every startup/load.
  The saved index is shown immediately (`Index: N files · updated X ago`) and a quick
  background refresh only `stat`s folders; a folder is listed again only when its
  modification time changed. Unchanged folders reuse their cached files and child
  folders without calling `os.scandir`. Removed files/folders are dropped and new ones
  added.
- Cache keys are normalised (separator style, case and trailing separators), so the
  same UNC share always maps to one cache file, and the stored root is compared the same
  way. Directory times are stored as integer nanoseconds and compared with a small
  tolerance, so SMB rounding or old float caches no longer invalidate unchanged folders.
  Version 1 caches are upgraded in place.
- Long index builds checkpoint atomically every few seconds, so an interrupted build
  resumes instead of starting over; an explicit cancel still restores the previous cache.
- Loading/Compare no longer starts a second index build while the startup quick refresh
  is running; it waits for and reuses that result.
- The main window no longer freezes while thousands of archive content checks finish.
  `_poll` now drains worker events for at most ~30 ms per tick and reschedules after
  15 ms while a backlog remains, instead of blocking Tk until the whole queue is empty.
- Content/size batches update only the rows they touch. Folder counters are maintained
  incrementally, folder-row/tree-filter/stats refreshes are coalesced to about four per
  second, and the tree is not normalised on every batch when neither sorting nor
  **Only changes** is active. The content worker also throttles progress reports to
  ~200 ms and loads the signature cache off the GUI thread. The status line now advances
  consistently from `Checking contents: 0/N` to `N/N`.

### Changed

- The main **Update index** button now starts a forced full rescan. Right-click it for
  **Update (changed folders only)**. Automatic startup/path-change refreshes remain quick.

## [1.1.0] - 2026-11-29

### Added

- Content check for repacked `.7z` and `.zip` archives. When a remote archive differs
  in size from the local copy, the app reads the member list (names, sizes and CRC32)
  of both archives and treats an identical list as `Current (repacked)`: such rows are
  not counted or downloaded by **Download Updates**. The check runs in a background
  thread with progress and Stop, and its signatures are cached under the cache folder
  (`content/`). Setting **Compare archive contents when the size differs (.7z / .zip)**
  (Settings > Downloads, on by default, state key `content_check`). Pure stdlib readers
  in `rdownloader/archive_sig.py`, orchestration in `rdownloader/content_check.py`. A
  `.7z` is only compared with a `.7z` and a `.zip` with a `.zip`; the server must answer
  HTTP Range requests; encrypted 7z archives stay `Update` (encrypted zips still compare
  from their central directory).
- Settings hint labels now wrap to the window width, so long explanations are no longer
  clipped with large fonts or on narrow windows.
- Removed-on-server detection after a compare: local files under the compared folder that
  no remote file matched are listed as `Removed` (never selected or downloaded). A local
  folder with no remote counterpart is itself listed as a `Removed` folder row with all of
  its files counted as Removed. Setting **Detect files removed on the server** (Settings >
  Advanced, on by default, state key `detect_removed`). Pure helpers in
  `rdownloader/removed.py`.
- Removed-file actions: right-click a Removed row or folder, or use the **Removed files**
  menu. **Keep (hide)** is the default and only hides rows for the session. **Move to
  _removed folder** and **Delete permanently** ask for confirmation with the count and
  total size (a second confirmation above 50 files). Nothing is overwritten; every move and
  delete is logged.
- Compare log line now reports `N removed`; the status bar shows `Removed: N`. Removed rows
  count as changes for **Only changes**.
- **Local size** column (sortable) next to **Size**, and a **Local path** column (hidden by
  default, shown from the column chooser on the heading right-click menu). Matches found by
  name are marked `(matched by name)`. Update log lines show local and server sizes.
- **More > Export compare report…** writes a CSV with status, remote path, remote size,
  local path, local size, remote date and local date for all compared and Removed rows.

- Remembered file selections per start URL and output folder (`selection.json` in the
  state folder); a fresh scan with nothing saved still starts with nothing selected.
- Determinate progress everywhere: scans show folders read against folders queued, size
  checks show files sized, downloads show bytes done. Each phase shows an ETA from a
  moving average (`rdownloader/progress.py`, `ProgressEstimator`). The main bar is no
  longer an indeterminate marquee.
- Persistent local compare index (`rdownloader/local_index.py`): cached per folder under
  `cache/local_index/`, re-reading only folders whose modification time changed. It is
  built in a background thread when the compare folder is set or at startup, with
  **Update local index** in Settings > Advanced, the right-click menu and **More > Index
  local folder now**, and a **Cache local folder index** setting (on by default).
- Compare folder row on the main window, sharing one value with Settings > Advanced and
  saved between runs.
- **Update index** button on the main window's Compare row, with a status label such as
  `Index: 15,631 files · updated 2 h ago` (or `Index: not built`, or `Index: building 42%…`
  while it runs). Indexing runs on a background thread with a thin progress bar and a
  status line (`Indexing local folder… 1,234 files · 17/30 folders · ETA ~12s`). The button
  becomes **Cancel index**; a cancelled index keeps the previous cache. Right-click the
  button for **Full rebuild**. Only one index can run at a time.
- Indexing progress is counted per folder as the tree is discovered; the bar never reaches
  100% before the index is complete. Unchanged folders are reused from the cache, so
  repeated updates are quick. The log reports `Local index updated: N files in M folders (X s)`.
- Right-click on a remote folder highlights it, ticks its contents and offers **Compare
  this folder with local folder…**, which uses the main window's compare folder (asking
  for one when empty).
- **Download New**, **Download Updates**, **Download All** buttons with live counts,
  next to **Download Selected**; **Select New** and **Select Updates** in the selection
  toolbar.
- **⚙ Settings** button in the header next to **More**.

- Total-transfer deadline: `--max-transfer-time SECONDS` aborts a single transfer that
  runs longer than the limit, keeps its `.rdpart` file for resume, and defaults to `0`
  (disabled).
- `docs/how-resume-works.md` explains `.rdpart`/`.rdpart.json`, `Range` and `If-Range`,
  restart rules for `416` and changed files, and checksum verification before rename.
- `docs/troubleshooting.md` covers login/cookies for login-required sites, the 100 files
  per 24 hours allowance, long paths, antivirus/SmartScreen warnings and log locations;
  both pages
  are linked from the README.
- Optional per-host request caps with `--host-request-rate`, applied on top of the
  global request limit using lazily created, thread-safe buckets per URL host.
- A deterministic threaded HTTP test fixture (`tests/fake_server.py`) for `429` +
  `Retry-After`, Range/`If-Range`, `416`, truncated bodies and mid-stream disconnects,
  plus seeded property-style tests for URL-to-path mapping.
- Typed `DownloadPlan`/`DownloadOutcome` dataclasses in `rdownloader/plan.py`, used by
  the download engine and CLI for queuing and reporting.
- Exact-version `requirements.lock` and `requirements-dev.lock`, the
  `tools/make_sbom.py` CycloneDX generator, and a non-blocking `pip-audit` CI job.
- The GUI is now a package: `rdownloader/gui/` contains `app.py`, `tree_model.py`,
  `dialogs.py`, `run_controller.py` and `common.py`, with `__init__.py` preserving the
  old `rdownloader.gui` imports.
- **Settings > Follow system theme** reads the Windows light/dark preference (a no-op on
  other platforms) and is saved in the existing state file.
- Explicit tab focus on the main entries, tree and log, plus label-to-field focus, for a
  more consistent keyboard and accessibility order.
- New tabbed **Preferences** window (General, Appearance, Downloads, Network, Accounts,
  Filters, Advanced) with OK/Apply/Close and a live appearance preview.
- The main page is slimmer: settings moved into Preferences, regions/languages became a
  collapsible Filters strip, and authenticated sites show a one-line account indicator.
- Persistent bottom status bar showing state, files remaining/total, speed, ETA and the
  daily allowance; **Download Updates** shows the live count and disables at zero.
- High-contrast theme, accent colours, S/M/L font scaling and compact/normal row
  density, persisted with the existing settings file.
- Window geometry and tree column widths are restored, clamped to the visible screen;
  first-run users get a skippable output-folder/site welcome dialog.

### Changed

- During a compare, size fetch or content check, folders and their files now stay
  `Pending…` instead of showing partial `New`/`Update`/`Current` counts. A folder shows
  its final summary and all file statuses in one step when every file below it is
  verified; **Stop** leaves unfinished folders as `Pending (stopped)`. The global
  `New`/`Updates`/`Sizes`/`Current` counters show `—` while anything is pending, and the
  Download/Select actions plus remembered selection only use finished folders. **Only
  changes** keeps pending folders visible while hiding their children.
- The **Local** column now explains how each file was matched (`same path`,
  `other folder: <folder>`, `ambiguous`, or blank for `New`), folder rows show
  `matched/total`, and **Local size** is filled in for file rows. **Tags** hides itself
  automatically when no row in the list has region/language tags.
- Column layout: **File** stretches to fill the window, **Status** keeps a content-sized
  width and no longer absorbs all extra space, **Update** is wide enough for
  `10 new, 15 upd, 6 removed`, and numeric columns stay compact.
- The repacked-archive content check now runs in the same worker batch as the remote
  size fetch. As soon as a `.7z` / `.zip` size is known and differs, its member
  signature is compared immediately, so the row shows `Current (repacked)` or `Update`
  directly instead of a false `Update` that flips later. Progress reads
  `Checking sizes & contents: N/M` with a determinate bar and ETA, Stop keeps the
  partial results and cache, and files whose sizes came from the scan cache still use
  the short fallback pass (usually served from the signature cache).
- **Update local index** (Settings > Advanced), **More > Index local folder now** and the
  tree menu all start the same background index as the main window button. The Settings
  window stays open and responsive while it runs.
- The file list appears as soon as the scan finishes; remote sizes are fetched in the
  background in batches and the Size column fills in as they arrive. Rows stay
  `Pending…` until their folder finishes. The list stays selectable, and Stop cancels the
  size check. Downloads wait until sizing is done.
- **Preferences...** is renamed **Settings** (menu item, window title, docs).
- **Download Updates** now covers only `Update` files (and legacy `Size differs`);
  **Download All** covers `New` and `Update`. The old "new + updates" meaning moved to
  Download All.
- The main window groups its controls top to bottom: header, source, folders, filters,
  progress and status, selection toolbar, tree, then the action row.
- Settings > Downloads explains in one line why dates are ignored by default; the compare
  log repeats it when same-size files with newer dates were skipped.

- CI now runs `ruff check` and `mypy` (both non-blocking) plus the unit tests on Python
  3.11, 3.12 and 3.13. Both tools are in `requirements-dev.txt`, with lenient
  configuration in `pyproject.toml`.
- CI also runs a non-blocking `pip-audit` job against `requirements.lock`.
- The header now has one **More** menu instead of separate View/Help/Settings menus;
  theme options moved fully into Preferences, and cache/update/shortcut/About actions
  are grouped in More with separators.
- Comparison is now size-first: equal byte sizes stay `Current` even when the server
  date changes. Different sizes are `Update`; when the size cannot be determined an
  existing local file also stays `Current`. `--trust-dates` / the Preferences Downloads
  checkbox opts into date-only updates. Missing sizes are fetched automatically for
  existing files and cached with the scan, and compare logs report new/update/current
  plus ignored date-only changes. Public-site `div.row` sizes are parsed when present,
  HEAD/range size probing retries throttled/5xx responses, and case-insensitive names
  and the legacy `downloads/` layout for a login-required site count as existing.
- Compare now normalizes UNC paths, reports unreadable compare folders instead of
  marking everything New, and falls back to a cached recursive name+size index when the
  local layout differs (`match_by_name`, default on; `--no-match-by-name` to disable).
  The Download Updates count is scoped to the focused folder and the compare log reports
  how many files were matched elsewhere.

### Fixed

- Reloading with **Use cached scan** fetched the sizes of every file again, even when the
  scan cache already had them. Sizes now stay in the scan cache: they are written as they
  arrive (every 500 files and at the end, also after Stop), so an interrupted size check
  resumes where it stopped. A reload fetches only the sizes that are still missing, and a
  fresh scan keeps the sizes of files whose URL and listing date are unchanged. The status
  line names the cached sizes (`Sizes: using cached sizes for N files, fetching M/T`), and
  no size check runs when nothing is missing. Stop no longer drops the sizes of the batch
  it interrupted.
- The remembered selection re-ticked files that were now `Current`, so **Download Selected
  (N)** counted files that were already up to date. A restored selection now ticks only
  `New` and `Update` files, after their status is known, and the saved selection is trimmed
  to match. **Download Selected** counts and downloads only `New`/`Update` files, plus a
  `Current` file you ticked by hand in this scan.

- Folder-scoped compare reported files as New when a local file with the same name had a
  different size (a real Update). The whole scan, folder compare, Compare button and
  post-scan check now share one lookup (`rdownloader/localmatch.py`), so the same folder
  gets the same status from every entry point. Same-name files that cannot be told apart
  are reported as ambiguous and are never reported as Removed. Each compare logs a
  `Matched:` summary line.
- Download buttons no longer read their own disabled state as "a download is running";
  an explicit flag is used, so they re-enable when files appear.

- A login-required site no longer mirrors the site's leading `downloads/` folder into
  the output: a site-root or `/downloads/` start writes `D:\Downloads\raine\...` instead
  of `D:\Downloads\downloads\raine\...`. Existing files under the old layout are moved
  automatically before the skip check, including `.rdpart`/`.rdpart.json` sidecars, so
  they are not downloaded again or charged against the 100 files/24 h allowance.
  Public-site paths keep their `FLAC`/`DATs` roots.
- Font scaling now updates every named Tk font, ttk paddings, tree row height and menu
  fonts, so the Preferences tabs and OK/Apply/Close bar stay readable at S/M/L.
- The Preferences window sizes itself from its requested content, keeps the button bar
  pinned to the bottom, and re-fits after a font-scale change.
- New scans load with no files selected by default, so nothing is downloaded until the
  user chooses items with Select All, the new/updated shortcut, or the tree.

## [1.2.0] - 2026-11-20

### Added

- Multi-site support with a **Site** selector and URL auto-detection: a public listing
  site and a login-required listing site.
- Login-required site listing support (h5ai-style table) with file/folder parsing,
  sizes and dates.
- Authenticated downloads through a Netscape `cookies.txt` (**Cookies** field or
  `--cookies`) or an embedded WebView2 **Login�??** window that captures the session
  (in memory for the current run).
- Rolling **100 files / 24 h** allowance tracker for login-required sites
  (`limits.json`), synced from the server's `N of 100 files in the last 24 hours`
  banner when you sign in or reload the site, with a **Refresh server allowance**
  action; runs are limited to the remaining count in the GUI and CLI.
- **Remember session** saves the captured login as a plain-text session-cookie file
  so later runs can sync the server counter without signing in again.
- The embedded login shows a **Finish sign-in** action; after it (or closing the
  window), the app hides the window, reloads the signed-in listing page, reads the
  server allowance, and closes. It no longer auto-closes while you are entering
  credentials.
- Clearer messages explain that a browser login is not shared with the app; the
  embedded **Login�??** window is required to read the counter.
- `RDOWNLOADER_COOKIE` for a raw session cookie header.
- Listing-provided sizes are used to skip already-complete files without a `HEAD`
  request.
- Per-site full-site roots, RSS availability and request headers (token vs. referer).

### Fixed

- A public browser subpath is mapped to the browse host without losing the path.
- Direct file URLs are no longer given a trailing slash.
- Non-retryable HTTP `4xx` responses (including `403` from a login-required site
  without cookies) and permission/disk-space errors fail immediately instead of
  retrying four times.
- A login-required site without cookies reports a clear "signed-in cookies.txt" error.

## [1.1.0] - 2026-11-20

### Added

- Crash-safe transfers: downloads are written to `<file>.rdpart` and renamed into
  place only after the expected byte count matches.
- Resume metadata sidecar (`<file>.rdpart.json`) storing `ETag`, `Last-Modified` and
  the expected size.
- `If-Range` is sent when resuming, so a changed remote file restarts cleanly instead
  of appending mismatched bytes.
- Checksum verification from GNU/BSD sum files, CSV/TSV or JSON manifests, supporting
  SHA-256/SHA-512, SHA-1, MD5 and CRC32 (`--checksums` or the GUI **Checksums** field).
- Existing files that fail the manifest are downloaded again; verified downloads are
  logged with the algorithm that matched.
- Shared bandwidth (`--limit-rate`, GUI **Limit**) and HTTP request-rate
  (`--request-rate`) limits using a token bucket; smaller stream chunks keep a
  bandwidth cap smooth.
- Scan caches now expire after a configurable age (GUI **Cache max age (h)**,
  default 24, `0` = never), so stale listings refresh automatically.
- Conditional scans: each folder's listing is cached with its `ETag`/`Last-Modified`
  validator, and a `304 Not Modified` reuses the cached entries instead of parsing
  the page again.
- Region and language filters for ROM names, in the GUI (**Regions**/**Languages**) and
  on the CLI (`--regions`, `--languages`, `--exclude-regions`,
  `--exclude-languages`, `--english-only`). Untagged files are kept; exclusions only
  drop files whose tags are all excluded. RSS results respect the same filters.
- New sortable **Tags** column showing each file's region/language summary.
- The file tree is inserted and re-sorted in batched Tcl calls, so large scans no
  longer spend most of their time in per-row Tkinter calls.
- Portable-first settings and cache: state stays next to the exe when writable and
  falls back to `%APPDATA%\RDownloader`; `portable.txt` forces portable mode.
- Preferences are remembered across sessions: URL, output, filters, rate limit, cache
  age, theme, Fetch sizes, and window size/position.
- Light and dark themes under the **View** menu, Windows high-DPI awareness, DPI-aware
  Tk scaling, and initial focus on the URL field.
- Optional in-app updater: `--check-updates` and **Help → Check for updates…** read an
  HTTPS manifest and verify the downloaded binary's SHA-256 before installation.
- Direct **DAT/XML** support (MAME, FBNeo, Logiqx) for checksum manifests, plus
  **Help → Verify folder against checksums…** to audit an existing collection.
- The unfinished download queue is persisted and offered again after a restart;
  per-file **Cancel** and **Retry failed** are available from the file list and
  toolbar.
- Optional remote size lookup during scans (`--sizes` / **Fetch sizes on scan**), so
  `Size differs` appears without the manual comparison step.
- Proxy support (`--proxy` / GUI **Proxy**) and HTTP hardening (`Accept-Encoding:
  identity`, separate connect/read timeouts).
- Windows long-path (`\\?\`) support and detection/skipping of case-only filename
  collisions.
- Per-run JSON audit manifests in `<output>\.rdownloader_runs\`.
- Rotating log file (`logs\rdownloader.log`, 3 × 1 MB), a global exception hook,
  **Help → Open log file**, and single-instance protection. Every GUI log line is
  written to the file with a timestamp.
- RSS seen-cache pruning (90 days / 5,000 entries) and optional automatic RSS checks
  every 30 minutes.
- The main window opens at up to 1020 × 1100 (capped by the screen), the stats/log
  area is pinned to the bottom so it is always visible, and the buttons are split into
  selection and download rows so none are clipped on smaller screens.
- Disk-space preflight: a transfer fails immediately, before opening the file, when the
  destination cannot hold the remaining bytes.
- `release.ps1` packages the exe with the docs and a `SHA256SUMS.txt` into a versioned
  zip.
- The default output falls back to `~/Downloads/RDownloader` when the historical `D:`
  drive is not present; the GUI pre-fills that path when no previous output is saved.
- **Failed (N)** opens a window grouping the last run's errors, with **Copy URLs** and
  a retry action.
- Cached scans fill in missing remote sizes automatically when **Fetch sizes on scan**
  is enabled.
- Stopping a scan now aborts retry sleeps promptly, and listing retries honour the
  stop flag.
- Checksum verification reports ROMs that are present in the manifest but missing from
  the folder, alongside mismatches.

### Fixed

- An existing file is no longer treated as complete when the remote size cannot be
  determined; it is resumed/verified instead of being silently skipped.
- A `416 Range Not Satisfiable` response now restarts the transfer when the local copy
  no longer matches the remote file, instead of reporting success.
- Completed transfers are checked against the expected byte count and retried on a
  mismatch.
- Stopping during a retry wait now aborts within a fraction of a second instead of
  sleeping through the full back-off.
- `Retry-After` from the server is honoured (capped at two minutes) for `429`/`5xx`
  responses.
- The download ledger now requires the local file to still exist, so files that were
  moved or deleted are downloaded again.
- GUI downloads reuse one HTTP client per run instead of creating a session per file.
- Windows reserved device names (`CON`, `NUL`, `COM1`, `LPT1`, …) are prefixed instead
  of failing the download.
- A file that blocks a required folder is no longer deleted; the transfer fails with a
  clear error instead.
- Retry-failed and restored queue runs keep using the original download-ledger folder
  (the compared folder when one was set), so completed files are recorded correctly.

### Changed

- Settings, scan-cache and ledger writes are atomic (temporary file + `os.replace`),
  and the ledger no longer stores duplicate URLs.
- Stale `.rdpart` files are removed when the final file is already complete.
- The GUI reports the age of a cached scan when it is more than a day old.

## [1.0.0] - 2026-11-19

First public release.

### Added

- Recursive, resumable downloads with HTTP Range, retries and exponential back-off.
- Parallel transfers and parallel listing scans, with a per-thread HTTP session.
- Full-site scan covering every platform plus the hidden `FLAC` and `DATs` sections.
- Collapsible file tree with per-file and per-folder tick boxes.
- Local scan cache in a visible `cache/` folder, including migration from older paths.
- Date comparison (`New`, `Update`, `Current`) and optional size verification
  (`Size differs`), against the output folder or any existing local collection.
- Scoped folder comparison with a progress bar and a results window.
- "Only changes" filter and one-key selection of new/updated/resized files.
- "Download Updates" with overwrite, plus Resume after Stop for unfinished files.
- RSS feed watcher with a seen-items cache, folder/game filtering and download-ledger
  awareness.
- Sortable, resizable columns; adjustable File column width.
- Keyboard shortcuts and right-click actions for the common operations.
- Help menu with shortcuts, About and cache management.
- Built-in application log with its own scrollbar and context menu.
