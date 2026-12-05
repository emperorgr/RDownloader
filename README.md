# RDownloader

**Version 1.3.0** · A recursive, resumable downloader for
the supported source sites, with both a command-line interface and a Tkinter GUI.
Packaged as a single Windows executable.

This is a cleaned-up rebuild of the original single-file script: behaviour is preserved,
the code is split into focused modules, and the HTTP layer is thread-safe.

## Supported sites

RDownloader works with the supported ROM-listing sites configured in the app. Choose a
site in the **Site** dropdown or paste a supported start URL; the site is detected from
the URL. Some sites are public listing sites (one provides an RSS feed and a token
header), while others require a signed-in session for downloads. **Entire site** scans
that site's known roots (`FLAC`/`DATs` for a public site, `downloads/` for a
login-required site).

### Login-required sites and allowances

Use **Login�??** next to the Cookies field: it opens the site's real sign-in flow in an
embedded window. After signing in, click **Finish sign-in** on the page (or close the
window); the app hides it, reloads the signed-in listing page to read the 24-hour
counter, then closes it. It no longer auto-closes while you are still typing
credentials. Tick **Remember session** to save the session-cookie file in the app state
folder (plain text; delete that file to sign out).

The app cannot read your normal browser's cookies, so being signed in on the website
does not automatically sign in the downloader �?? use **Login�??** or export a
**Netscape `cookies.txt`** for the site and choose it in **Cookies** / pass
`--cookies`. The file contains login credentials; keep it private. Cookies are only
sent to matching domains. `RDOWNLOADER_COOKIE` can supply a raw `Cookie:` header for
advanced setups.

Some supported sites allow **100 file downloads per rolling 24 hours**. The login
window (and the listing page loaded with your session) reports `N of 100 files in the
last 24 hours`; the app reads that banner and syncs `limits.json` instead of trusting
only its own count. **More �?? Refresh server allowance** re-reads it on demand. A run
is limited to the remaining files, and the counter is shown in the log/status line.

The local counter is a safety net: downloads made in a browser are only reflected when
the server banner is refreshed, and the server�??s own window may reset on a different
schedule. The banner is only readable with the app's own session (**Login�??** or
`cookies.txt`); a session in your normal browser is not shared.

Some sites store files without their leading `downloads/` folder, so a site root or
`/downloads/` start writes `D:\Downloads\raine\...`, not
`D:\Downloads\downloads\raine\...`. Files already downloaded under the old layout are
moved automatically on first use (including partial `.rdpart` files), so they are not
downloaded again or counted against the 24-hour allowance.

## Features

- Recursive crawl of category pages, including multi-part subfolders (`Disc 1/`, `Disc 2/`, ...)
- Multi-site support: supported ROM-listing sites, auto-detected from the URL or chosen
  in the **Site** dropdown
- Authenticated downloads for login-required sites through an embedded **Login�??**
  window or a Netscape `cookies.txt`, plus listing sizes/dates where the site provides
  them
- Rolling **100 files / 24 h** allowance tracking for sites that publish it, synced from
  the server's `N of 100 files` banner, with remaining counts and per-run limits
- Full-site scan of every platform and category (`--full-site` or the *Entire site* checkbox),
  including the `FLAC` and `DATs` sections that are not linked from the main listing
- Collapsible tree with per-file and per-folder tick boxes (folder tick selects its subtree)
- Click any column header to sort (folders stay grouped first); all columns are resizable
- **Only changes** filter hides files whose Update column reads `None` and empty folders, leaving just what needs work
- **Failed (N)** groups the last run's errors by cause with copy/retry actions
- The file list appears as soon as the scan finishes. Remote sizes are then fetched in
  the background (batches, `Fetching sizes: N/M` in the status line); the Size column
  fills in as sizes arrive, while files and folder rows stay `Pending…` until the whole
  folder has been verified. The list stays selectable and **Stop** cancels the size
  check. Sizes needed to compare existing files are fetched automatically.
  When the content check is on, `.7z` / `.zip` files are compared against their local
  copy in the same batch as their size fetch (`Checking sizes & contents: N/M`), so a
  repacked archive shows `Current (repacked)` directly instead of flipping after a
  second pass.
  Sizes are kept in the scan cache as they arrive (every 500 files and at the end, also
  after Stop), and a reload with **Use cached scan** only fetches the sizes that are still
  missing; the status line then reads `Sizes: using cached sizes for N files, fetching M/T`.
  A fresh scan keeps the sizes of files whose URL and listing date are unchanged, and
  fetches again only new or re-dated files. When nothing is missing, no size check runs.
- The main progress bar is always determinate: scans show folders read against folders
  still queued, size checks show files sized, downloads show bytes done, each with an
  ETA from a moving average of the observed rate
- Downloads no longer scroll/follow the active rows, so the tree keeps your position and
  folders stay collapsed unless you open them
- Comparison is size-first: `New`, `Update` or `Current`, with per-folder summaries and
  site-wide totals. Equal sizes stay `Current` even when the server date changes; an
  existing file also stays `Current` when its remote size cannot be determined.
- `Settings > Downloads` has **Also treat a newer server date as an update**
  for sites that change file contents without changing the size; dates are ignored by
  default because a listing date can change without the file changing
- Comparison shows a live progress bar and a results window listing every changed file,
  with a button to tick them all
- Compare against any local folder, not just the download output; whole scan or one
  remote folder at a time
- Layout-tolerant compare: each remote file is looked up at its mapped path first, then by
  name in other subfolders (same size preferred). A same-name file with a different size is
  an Update, not New. Every compare path uses the same lookup (configurable in Advanced /
  `--match-by-name`)
- User-entered UNC paths are normalized, and an unreachable compare folder is reported
  instead of silently marking every file New
- Scan results are cached to disk and can be reloaded without hitting the site again
- Listing pages are revalidated with `If-None-Match`/`If-Modified-Since`; unchanged
  pages reuse their cached entries (HTTP 304) instead of downloading them again
- RSS feed watcher with a local seen-items cache; filters by platform/folder/game and
  ignores files already recorded in `.rdownloader_done.cfg`
- One-click/one-key selection of just the new, updated and resized files
- Resume interrupted transfers with HTTP `Range` requests
- Crash-safe transfers: data is written to `<name>.rdpart` and only renamed into
  place after the final size check succeeds
- Resume requests send `Range` plus `If-Range`; if the remote file changed, the
  transfer restarts cleanly instead of appending to a different version
- Automatic retries with exponential back-off and jitter (per request and per file)
- Skips files whose local size already matches the remote file; resumes them when smaller
- Verifies the finished byte count against `Content-Length`/`Content-Range` and retries
  the transfer on a mismatch
- Honours server `Retry-After` delays (up to two minutes) on throttled responses
- Optional checksum verification against GNU/BSD sum files, CSV or JSON manifests
  (SHA-256/512, SHA-1, MD5, CRC32), or MAME/FBNeo/Logiqx **DAT/XML** files; existing
  files that fail the manifest are downloaded again
- Verify an entire local collection against the manifest from **More → Verify folder
  against checksums…**
- The unfinished queue is saved and offered again after a restart; per-file cancel and
  **Retry failed** complement the global Stop
- Optional remote size lookup during scans, plus automatic size checks for existing
  files whose listing has no size
- Proxy support (`--proxy` or the GUI field), plus `Accept-Encoding: identity` and
  connect/read timeouts for range transfers
- Windows long-path support (`\\?\`), detection of case-only filename collisions, and
  reserved-name handling
- A JSON run manifest per batch (`<output>\.rdownloader_runs\`), a rotating log file,
  single-instance protection, and optional 30-minute RSS checks
- Parallel downloads (`--workers N`), one HTTP session per worker thread
- Shared rate limiting across all workers: bandwidth cap (`--limit-rate`, GUI
  **Limit**), HTTP request cap (`--request-rate`), and an optional per-host request
  cap (`--host-request-rate`)
- Free-space preflight before each transfer, so a full drive fails fast instead of
  producing a truncated file
- Extension filter (`--filter .7z,.flac`), list-only mode (`--list`)
- Region and language filters for ROM tags (`(USA)`, `(Europe, Australia)`,
  `(En,Fr)`, `(U)`, `(JUE)`, `[T+Eng]`) in the GUI and on the command line
- A sortable **Tags** column showing each file's regions and languages
- Light and dark themes, an optional Windows system-theme follow mode, high-DPI
  scaling, and focused URL entry on startup
- Portable-first state with an `%APPDATA%\RDownloader` fallback for read-only installs
- Optional hash-verified in-app updater (`--check-updates` or More → Check for updates)
- Live console progress bar and GUI per-file progress, aggregate speed, volume and ETA
- GUI groups files into collapsible folders (`+ 32x` / `- 32x`) with per-folder
  completion counts and Expand All / Collapse All
- Scrollable main window plus dedicated scrollbars for the file list and log
- Selected files are highlighted with a blue row background and `Not selected` when
  excluded; folders stay normal until their row is selected
- **⚙ Settings** button and a **More** menu at the top right (Settings, cache management,
  local index, updates, shortcuts, About); F1 opens the shortcut reference
- Right-click menu on the file list: select/deselect a file, select/deselect folder
  contents, compare one remote folder, copy URL, Select All / Deselect All, Expand/Collapse
  All, Download Selected. Right-clicking a folder highlights it and ticks its contents
- Shift+click range selection and keyboard shortcuts for every common action (F1)
- GUI remembers the last URL/output folder and tracks completed files per output folder,
  and it remembers which files were ticked for each site and output folder (kept in
  `selection.json` in the state folder; a fresh scan with nothing saved starts empty).
  When the list is shown again, only files that are still `New` or `Update` are ticked
  (restored after the status check finishes); the saved selection is trimmed to match.
  **Download Selected** counts the ticked `New`/`Update` files, plus any `Current` file
  you ticked by hand in this scan, and only those are downloaded.

## Settings window

**⚙ Settings** (next to **More**, or **More > Settings…**) opens a tabbed window with **General**, **Appearance**,
**Downloads**, **Network**, **Accounts**, **Filters** and **Advanced** pages. It covers
the output folder, theme/accent/font size/row density, workers and rate limits, proxy
and cache defaults, login-required site sign-in, region/language filters, checksums, compare
folder (the same field as the main window's **Compare** row), the local folder index
cache (**Cache local folder index** and **Update local index**, which runs in the background
and shows its progress on the main window), RSS checks and cache
management. **Apply** saves changes; **OK** saves and
closes. The main page keeps only the day-to-day controls: site, URL, output, per-run
filters, compare and download actions, the file tree and the log.

The collapsed **Filters** strip shows the current region/language summary and expands
to edit them; the same values are editable under **Settings > Filters**.
Authenticated
sites show a one-line account indicator under the site row with sign-in and allowance
status. A persistent bottom status bar shows the run state, remaining/total files,
speed, ETA and the daily allowance.

## Documentation

- [How resume works](docs/how-resume-works.md) - `.rdpart` files, `Range`/`If-Range`,
  restart on `416` or a changed remote file, and checksum verification before rename.
- [Troubleshooting](docs/troubleshooting.md) - login-required sites, the 100 files
  per 24 hours allowance, long paths, antivirus/SmartScreen warnings and log locations.

## Quick start (built executable)

```
dist\RDownloader.exe
```

Double-clicking the executable opens the GUI. It stores two small state files next to itself
and/or in the chosen output folder:

| File | Purpose |
| --- | --- |
| `.rdownloader_state.cfg` | Last URL, output folder, filters, theme (next to the exe, or `%APPDATA%\RDownloader` when that folder is read-only) |
| `.rdownloader_done.cfg` | URLs already downloaded into that output folder (download ledger) |
| `<file>.rdpart` | In-progress transfer; renamed to the real name only when complete |
| `<file>.rdpart.json` | Resume metadata (ETag, Last-Modified, expected size) for a partial file |
| `cache\scans\*.json` | Cached file lists/dates for every scanned start URL |
| `cache\pages\*.json` | Per-folder listing entries with `ETag`/`Last-Modified` validators |
| `queue.json` | Unfinished downloads, offered again on the next start |
| `limits.json` | Rolling 24-hour download counts per site |
| saved session-cookie file | Optional saved login session (plain text; only when **Remember session** is ticked) |
| `logs\rdownloader.log` | Rotating diagnostics log (3 × 1 MB) |
| `<output>\.rdownloader_runs\*.json` | Per-run audit manifest (status, size, path, errors) |
| `cache\feed.json` | RSS links already reported, so later checks only show new items |

The `cache` folder sits next to the executable; use **More → Open cache folder** to
inspect it. Older `scan_cache\` / `feed_cache.json` files are moved there automatically.

### File list columns

Click a column header to sort ascending/descending (folders stay grouped first); drag
the separators to resize any column. **Only changes** hides rows whose Update column reads `None` and folders
with no differences.

| Column | Meaning |
| --- | --- |
| Sel | Tick box. Click it to select/deselect; folder ticks select the whole subtree (partial = partly ticked) |
| Remote size | Size on the server once checked (folder rows: total of the known sizes below; `~` while some are still unknown, `—` while none is known); otherwise download progress |
| Local size | Byte size of the matching local file (folder rows: total of the matched files below) |
| Remote date | Date shown by the site's listing for that file; folder rows show the newest date below them |
| Local date | Modification date of the matching local file (folder rows: the newest matched local file below them) |
| Match | Where the local match came from: `same path`, `other folder: <folder>`, `ambiguous`, or blank for `New`. Folder rows show `matched/total` files |
| Tags | Region/language tags parsed from the ROM name (for example `USA · En`). Hidden automatically while no visible row has a tag |
| Update | `Pending…` while the file's folder still has sizes/content to verify. Files show `New`, `Update`, `To delete` (local file with no server counterpart) or `None` when nothing changed (this includes a repacked `.7z` / `.zip` with the same files inside). Folder rows summarise the finished folder as `12 upd, 3 new, 5 to delete`, or `None` when nothing changed |
| Status | Selection/download status: Pending / Not selected / Downloading / Downloaded / Skipped / Failed |
| Local path | Full local path of the matched file (hidden by default; right-click a heading to show it) |


While a compare, size fetch or content check runs, folder rows and their files stay
`Pending…` and the global `New`/`Updates`/`Current` counters show `—`. A folder flips to
its final counts and file statuses in one step as soon as every file below it is verified.
**Stop** leaves unfinished folders as `Pending (stopped)`. Selection restore, **Select
new + updates**, **Select All** and the Download button counts only use finished folders.
With **Only changes** on, a pending folder stays visible (its children are hidden until
it finishes).

Every column can be dragged wider or narrower (small minimum widths, nothing is locked).
The **File** column stretches with the window and stays resizable. Column widths are saved
with the other settings and restored at start-up within sane limits. **More > Reset
columns** puts every width, the column visibility and the sort order back to the defaults.
font scale/theme is selected.

**Repacked .7z / .zip archives.** When a remote `.7z` or `.zip` differs in size from the
local copy, the app can compare the files inside instead. It reads the member names,
sizes and CRC32 values from both archives and, when they are identical, shows
`Current (repacked)`: the row counts as current and **Download Updates** skips it. The
site sometimes repacks an archive without changing its contents, which is why sizes
alone can mislead. The check runs alongside the size fetch: the size and the archive
members are verified in the same batch, so rows show their final `Current (repacked)`
or `Update` status directly (`Checking sizes & contents: N/M`, with progress and ETA).
Sizes already known from the scan cache use the same check immediately after the
compare; cached signatures make that pass effectively free. The list stays usable and
Stop cancels it, keeping the results already checked. Turn it off with **Settings >
Downloads > Compare archive contents when the size differs (.7z / .zip)**. A `.7z` is
only compared with a `.7z` and a `.zip` with a `.zip`; the server must support HTTP
Range requests; encrypted 7z archives stay `Update` (encrypted zips are still read
from their central directory).

Check **Entire site** to scan from `https://source.invalid/` instead of the URL in the box.
The statistics line shows site-wide `New`, `Updates` and `Current` counts, the number of
files to delete (`To delete`) when there are any, plus the
number of date-only changes ignored because the size matched. While files are still being
verified those counters show `—`; only finished folders and files contribute. Use **Select
new + updates** in the right-click menu (or Ctrl+Shift+U) to tick everything that needs
downloading.

### Scan cache, local comparison and RSS

- **Use cached scan** (on by default) reloads the last cached result for the URL instead
  of rescanning. Uncheck it to refresh from the site. **Cache max age (h)** (default
  24, `0` = never expire) rescans automatically once a cached result is older than the
  limit. Clear caches from the **More** menu (this also removes the per-folder validators
  used for conditional scans).
- **Compare:** field (main window, second row under **Output**; also shown in
  **Settings > Advanced**) selects the folder to compare against. Leave it empty to
  compare with the **Output** folder. If a remote folder row is focused/selected when you
  press **Compare**, only that folder's files are compared; otherwise the whole scan is
  compared. The folder is remembered between runs. The mapped path is tried first. If it is missing and **Match files by name**
  is enabled, the app indexes the compare folder in a background thread as soon as the
  path is set (`Indexing local folder…`) and falls back to name + size (or a unique name
  when the size is unknown). A name match never uses a file whose folder belongs to another
  scanned remote folder: a local `nes\game.7z` is never the match of a remote
  `spectrum/game.7z` when the scan also has a `nes` folder, so that file is **New** and goes
  to `spectrum\game.7z`. Files in unrelated folders (a reorganised flat folder, `_Extra`) still
  match by name when the match is unique. The index is cached per folder under the cache folder
  (`local_index/`); at startup and on load the saved index is shown immediately and a
  quick background refresh only re-stats folders, re-reading a folder (and its files)
  only when its modification time changed. Removed files and folders are dropped and new
  ones added. The cache is written atomically and checkpointed during a long build, so an
  interrupted build resumes. The
  Compare row has **Update index** next to a status label (for example
  `Index: 15,631 files · updated 2 h ago`). It runs in a background thread with a progress
  bar and becomes **Cancel index** while running. **Update index** forces a full rebuild;
  right-click it for **Update (changed folders only)**. **Update local index**
  (Settings > Advanced), **More > Index local folder now** and the right-click menu on
  empty space start the same index and never
  block the window; a second start while one is running is refused. This handles flat collections,
  extra wrapper folders and files kept under different platform folders. Missing remote
  sizes are fetched for files that exist locally. An unreadable compare folder is
  reported as `Compare folder not reachable: ...` instead of showing everything as New.
- **Files to delete:** after a **Compare** (whole scan, a focused folder, or **Compare this
  folder with local folder…**), a local file is listed as `To delete` (Update column; Status
  `Not on server`) when it sits in a folder that belongs to a scanned remote folder, no
  remote file was matched to it (a by-name match counts as a match, but never from a folder
  that belongs to another scanned remote folder, so a file in `nes` is claimed only by its own
  `nes` counterpart),
  and it is not a sidecar, partial download, the session-cookie file, a hidden file or a file
  inside `_removed`. Only the local folders of the scanned remote folders are checked, so
  a local-only folder such as `_Extra`, or a local sub-folder that has no remote counterpart
  (for example `FBNeo` inside `32x`), is never listed, counted or offered for deletion; loading
  only one remote sub-folder checks only its local folder. Folder rows count them in the Update
  text (`5 to delete`) and the status line shows `To delete: N`. Turn detection off with
  **Settings > Advanced > Detect files removed on the server**. Nothing is deleted automatically.
  Use the **Files to delete** menu in the toolbar, or right-click a folder and choose
  **Review files to delete in this folder…**:
  - **Select files to delete** highlights the rows (they are never ticked for download).
  - **Show list…** opens the list with local size, local date and path, and the same actions.
  - **Move to _removed folder…** moves each file to `<compare folder>\_removed\<same path>`
    after a confirmation with the count, the total size and a sample of paths. Existing files
    are never overwritten.
  - **Delete permanently…** asks for confirmation with the count, the size and a sample of
    paths; more than 50 files ask a second time.
  - **Hide from list** (in the list dialog) hides the rows for this session only.
  Every move and delete is written to the log. See `docs/troubleshooting.md`.
  Every move and delete is written to the log. See `docs/troubleshooting.md`.
- **Match**, **Local size**, **Local date** and **Local path** columns show how each file was
  matched: `same path` for the mirrored location, `other folder: <name>` for a by-name match,
  `ambiguous` when several files could match, and blank for `New`. Local path is hidden by
  default; right-click a column heading to show it. A path matched by name in another folder
  is marked `(matched by name)`. The log sample shows sizes for updates, for example
  `Update (local 1.2 MB, server 1.4 MB)`.
- **More > Export compare report…** writes a CSV (UTF-8 with BOM for Excel) with one row
  per compared file and per Removed file: status, remote path, remote size, local path,
  local size, remote date and local date. Use it to audit a compare.
- Download buttons (bottom row of the main window), each with a live count and disabled
  at zero:
  - **Download New** downloads only files marked `New`.
  - **Download Updates** downloads only files marked `Update` (and legacy `Size differs`).
    Those files are re-downloaded from zero and overwrite the existing copy.
  - **Download All** downloads `New` and `Update` together.
  - **Download Selected** downloads the ticked files; it also overwrites files marked as
    updated.
  All of them respect the focused folder when one is selected. When **Compare** is set,
  the files are written to the exact compared paths. **Stop**, **Resume**, **Retry failed**
  and **Failed** sit on the right of the same row.
- **Resume** (toolbar, menu or Ctrl+Shift+R) appears after you press **Stop** during a
  download and continues only the files that were not finished; partial transfers resume
  with HTTP Range. Stop now aborts within a chunk and always returns the UI to an idle state.
- **Only changes** hides rows whose Update column reads `None`; Select All and Download
  Selected then act on the visible changed files only.
- To compare one remote folder with an existing collection, right-click the folder and
  choose **Compare this folder with local folder…**. It uses the main window's Compare
  folder and asks for one if the field is empty. This maps that remote folder onto the chosen
  local folder and uses known listing sizes or asks the site for each missing size, so
  different byte counts are detected even when dates match. The progress bar and status
  line show `Comparing 123/500 (25%)…`; when finished, a **Comparison results** window
  lists every changed file, the full `new/update/current` counts and any date-only
  changes ignored because the size matched, and offers **Select changed files**, while
  the Local/Update columns and folder summaries update in place.
- **RSS:** right-click a folder for *Check RSS for new files here*, a file for
  *Check RSS for this game*, or empty space / **F9** for the whole feed. The feed is
  filtered to the selection, checked against the local feed cache, and files already in
  `.rdownloader_done.cfg` are skipped. New matching entries are listed in the log and ticked
  in the tree when they are part of the current scan.

### Checksum verification

Choose a manifest in **Checksums** (GUI) or pass `--checksums FILE` (CLI). Every
completed download is hashed and compared before its `.rdpart` file is renamed into
place. A mismatch is retried once from zero and then reported as a failure. When
**Skip files that already exist on disk** is enabled, an existing file is skipped only
if it also matches the manifest; otherwise it is downloaded again.

Supported formats:

- GNU/BSD sum files: `<hex>  Game.7z` or `SHA256 (Game.7z) = <hex>`
- CSV/TSV: `Game.7z,<hex>` or `Game.7z,<hex>,sha256` (header optional); the algorithm
  is inferred from the digest length (8 CRC32, 32 MD5, 40 SHA-1, 64 SHA-256,
  128 SHA-512)
- JSON: `{"algorithm": "sha256", "files": {"Game.7z": "<hex>"}}`, a flat map, or a
  list of `{"path": "...", "hash": "..."}` records
- MAME, FBNeo and Logiqx **DAT/XML** files: every `<rom name=... crc=... sha1=...>`
  entry is loaded automatically (SHA-1 is preferred, then SHA-256, MD5, CRC32)

Paths match the site-relative path (for example `Disc 1/Game.7z`) case-insensitively
with either slash style. A unique file name also matches; ambiguous names are ignored.

**Verify an existing collection** with **More → Verify folder against checksums…**:
choose a folder, every file the manifest knows about is hashed, and mismatches are
listed with expected/actual digests and a **Copy list** button. ROMs present in the
manifest but missing from the folder are listed as `missing` (the CLI reports them
too).

### Region and language filters

ROM names carry their region and language in parentheses or brackets:
`Sonic (USA) (En,Fr,De) (Rev 1).md`. The **Regions** and **Languages** fields in
the GUI (or `--regions` / `--languages` on the command line) keep only files that
match. Both accept comma-separated values and are case-insensitive.

Rules:

- Include lists keep a file when **at least one** of its tags is allowed.
- Files with no recognised tag are **kept** (unknown), because most untagged ROMs
  simply carry no metadata. Use the region list for a stricter policy.
- `--exclude-regions` / `--exclude-languages` (CLI only) drop a file only when **all**
  of its tags are excluded, so `(Japan, USA)` survives `--exclude-regions Japan`.
- `World` is its own region; add it explicitly (`--regions USA,World`).
- Short tags work: `(U)`, `(E)`, `(J)`, `(W)`, `(UE)`, `(JUE)`, and aliases such as
  `United States`, `PAL`, `Eng` and `Jpn`.
- Changing filters only requires reloading the scan (the cache has every file), not
  rescanning the site.

Examples:

```
python rdownloader.py URL --regions USA,World --languages En
python rdownloader.py URL --english-only
python rdownloader.py URL --exclude-regions Japan,Korea --exclude-languages Ja,Ko
```

### Resume, cancel and retry

Pressing **Stop** (or cancelling a single row from its right-click menu) keeps the
remaining files in `queue.json`; the next launch offers to resume them, including
partially transferred `.rdpart` files. **Retry failed** re-runs only the files that
failed in the last batch, and **Failed (N)** opens a window grouping the errors with
**Copy URLs** and retry actions. A file that finished with the wrong size on disk is
listed as **Incomplete** and is retried the same way. Every run also writes an audit manifest to
`<output>\.rdownloader_runs\run-<timestamp>.json` with status, size, destination and
error for each file.

### Proxy and network limits

Set **Proxy** in the GUI or pass `--proxy http://host:port`; environment proxies are
used when the field is blank. **Limit (KB/s)** and `--limit-rate`/`--request-rate`
share one token bucket across all workers. `--host-request-rate N` adds a separate
request cap for each URL host, on top of the global limit. Downloads request
`Accept-Encoding: identity` and use separate connect/read timeouts so range responses
are not mangled and dead hosts fail quickly. `--max-transfer-time SECONDS` aborts a
transfer that runs longer than the limit and keeps its `.rdpart` file for resume;
`0` (the default) disables the deadline.

### Portable mode and settings

State and cache live next to the executable by default. If that folder is read-only
(for example an install under `Program Files`), they move to
`%APPDATA%\RDownloader`. Create `portable.txt` next to the exe to force portable mode.
The output field starts at `D:\Downloads\RDownloader`, or `~/Downloads/RDownloader`
when that drive is absent.
The last URL, output folder, region/language filters, rate limit, cache age, theme and
window size/position are restored on the next start. The GUI log is also written to
`logs\rdownloader.log` with timestamps.

### Themes and display

Theme and display options live only in **Settings > Appearance**: Light,
Dark and **High contrast** themes, six accent colours, S/M/L font scaling and
compact/normal row density, all with a live preview. **Follow system** reads the
Windows light/dark preference; the option has no effect on other platforms. Theme,
accent, font scale and density are saved. On Windows the app requests system DPI
awareness and scales Tk to the monitor, and the URL field is focused when the window
opens.

## Command line

```
python rdownloader.py "https://source.invalid/Acorn/Archimedes"
python rdownloader.py URL -o D:\roms -w 4 --filter .7z,.flac
python rdownloader.py URL --list
python rdownloader.py --full-site --list --scan-workers 8
python rdownloader.py URL --no-recursive --no-resume --no-check-size
python rdownloader.py URL --checksums sums\fbneo.txt -o D:\roms
python rdownloader.py URL --no-match-by-name -o "\\nas\roms"
python rdownloader.py URL --regions USA,World --languages En
python rdownloader.py URL --limit-rate 2M --request-rate 5 -w 2
python rdownloader.py URL --host-request-rate 2 -w 8
python rdownloader.py URL --sizes --proxy http://127.0.0.1:8080
python rdownloader.py URL --trust-dates --cookies cookies.txt
python rdownloader.py "https://start.example.invalid/site" --cookies cookies.txt
python rdownloader.py "https://start.example.invalid/site/downloads/platform" --list
python rdownloader.py --verify-folder D:\roms --checksums mame.dat
python rdownloader.py --check-updates
python rdownloader.py --gui
python rdownloader.py --version
```

Defaults: output `D:\Downloads\RDownloader`, 4 workers, recursive, resume on,
size check on, 60 s socket timeout. `--scan-workers` controls parallel listing
requests (default 4). `--limit-rate` caps total bandwidth (for example `500K` or
`2M`) and `--request-rate` caps all HTTP requests per second; both are shared by
every worker. `--host-request-rate N` caps requests per host as well (default:
unlimited). `--sizes` fetches each remote file size while scanning (one `HEAD` or
range probe per file); missing sizes for existing files are fetched automatically.
`--trust-dates` also treats a newer server date as an update when sizes match.
`--match-by-name` (default) matches local files in other subfolders by name and size;
use `--no-match-by-name` to require the exact mapped layout.
`--proxy` sets an HTTP(S) proxy. `--cookies FILE` loads a
Netscape cookies file for sites that require a login. `--full-site` ignores
the URL path and scans from the selected site's roots. Exit codes: `0` all files OK,
`2` some failures, `1` scan failure.

## Updates

The updater is disabled unless `RDOWNLOADER_UPDATE_URL` names an HTTPS JSON manifest:

```json
{
  "version": "1.3.0",
  "url": "https://example.com/RDownloader.exe",
  "sha256": "<64 hex characters>",
  "notes": "What changed"
}
```

`rdownloader --check-updates` prints whether a newer version exists. In the GUI,
**More → Check for updates…** downloads the binary, verifies its SHA-256, then (in the
packaged executable) closes the app, replaces it and restarts. HTTP is accepted only for
localhost. The digest protects against corrupted downloads; publish signed release
artifacts to protect against a compromised server.

## Keyboard and mouse shortcuts

The GUI shows the same list via **F1**.

| Input | Action |
| --- | --- |
| Click a file | Toggle its download selection |
| Ctrl+Click | Toggle a file |
| Shift+Click | Select the range from the last clicked row (folders count as their subtree) |
| Ctrl+Shift+Click | Deselect that range |
| Click a folder / its `+`/`-` | Expand or collapse |
| Right-click | Context menu |
| F5 / Ctrl+R | Load (scan the URL) |
| Ctrl+D | Download selected files |
| Esc | Stop the current scan/download |
| Ctrl+A | Select all |
| Ctrl+Shift+A | Deselect all |
| Ctrl+Shift+I | Invert selection |
| Ctrl+Shift+U | Select all new, updated and resized files |
| Ctrl+Shift+D | Download new/updated/resized files (overwrite) |
| Ctrl+Shift+R | Resume files left after Stop |
| Ctrl+E | Expand all folders |
| Ctrl+Shift+E | Collapse all folders |
| Space | Toggle the focused row |
| Delete | Deselect the focused file |
| Ctrl+C | Copy the focused file's URL (when the file list has focus) |
| Ctrl+L | Focus the URL field |
| Ctrl+F | Focus the filter field |
| Ctrl+O | Choose the output folder |
| F9 | Check the RSS feed for new files |
| Ctrl+Q | Quit |
| F1 | Shortcut help |

## Project layout

```
rdownloader.py     entry point (CLI + GUI), used by PyInstaller
app_gui.py                compatibility launcher for the GUI
RDownloader/
  config.py               constants and the Options dataclass
  util.py                 names, sizes, link extraction, path mapping, progress bar
  client.py               RDownloaderClient: crawl, remote size, resumable download
  checksum.py             manifest parsing and file digests (SHA/CRC family)
  ratelimit.py            shared token-bucket request/bandwidth limiter
  naming.py               region/language tag parsing and filters
  paths.py                portable vs %APPDATA% state/cache locations
  theme.py                light/dark ttk themes and DPI scaling
  sites.py                supported sites, URL detection and auth hints
  limits.py               rolling 24-hour download allowance per site
  login.py                embedded WebView2 sign-in helper (pywebview)
  update.py               update manifests and hash-verified downloads
  resume.py               persisted unfinished queue
  runlog.py               per-run JSON audit manifests
  instance.py             single-instance socket guard
  diagnostics.py          rotating log and global exception hook
  cli.py                  argparse front end
  plan.py                 typed DownloadPlan / DownloadOutcome models
  gui/
    __init__.py           compatibility re-exports for the former gui.py module
    app.py                main window, settings and run orchestration
    tree_model.py         tree rows, sorting, selection and folder summaries
    dialogs.py            help, login, cache and result dialogs
    run_controller.py     idle/scanning/downloading/stopping state machine
    common.py             shared constants and the DisplayFile row model
  state.py                persisted settings and completed-file registry
  cache.py                scan-result cache (one JSON file per start URL)
  feed.py                 RSS parsing, relevance matching and seen-item cache
  __main__.py             allows `python -m RDownloader`
tests/
  test_util.py            pure helper tests
  test_local_download.py  crawl/download tests against a local HTTP server
  test_partial_download.py .rdpart lifecycle, If-Range and 416 handling
  test_gui_tree.py        folder grouping, collapse and selection behaviour
  test_checksum.py        manifest parsing, lookup rules and digests
  test_ratelimit.py       token-bucket pacing and cancellation
  test_page_cache.py      per-folder validators and cached entries
  test_conditional_scan.py HTTP 304 revalidation during crawls
  test_naming.py          region/language tags and filter semantics
  test_paths.py           portable/appdata location selection
  test_theme.py           light/dark palette contracts
  test_sites.py           site detection, URL normalisation and headers
  test_limits.py          rolling allowance window and pruning
  test_login.py           login cookie-header conversion
  test_update.py          update manifests, versioning and verified downloads
  test_resume.py          saved download queues
  test_instance.py        single-instance socket guard
  test_runlog.py          run manifests and rotating logs
  test_cache.py           scan cache round-trip and corruption handling
  test_feed.py            RSS parsing, matching and seen-item cache
  test_state.py           settings/ledger persistence and atomic writes
smoke_test.py             launches the built exe and verifies the GUI window appears
RDownloader.spec    PyInstaller one-file, windowed build
build.ps1                 reproducible build script
.python/                  project-local CPython + pip + PyInstaller (not committed)
```

## Repository files

| File | Purpose |
| --- | --- |
| `README.md` | Overview, usage, build and development notes |
| `LICENSE` | MIT license |
| `CHANGELOG.md` | Release history |
| `CONTRIBUTING.md` | Development setup, tests and PR checklist |
| `CODE_OF_CONDUCT.md` | Community expectations |
| `SECURITY.md` | How to report vulnerabilities |
| `pyproject.toml` | Package metadata and console entry point |
| `version_info.txt` | Windows version resource embedded in the exe |
| `release.ps1` | Tests, builds and packages a versioned release zip |
| `ROADMAP.md` | Prioritised list of planned fixes and features |
| `.github/workflows/tests.yml` | CI: unit tests and PyInstaller build artifact |

## Build

The project ships with its own Python toolchain in `.python/` so the build does not depend
on a system-wide Python installation:

```powershell
.\.python\python.exe -m pip install -r requirements-dev.txt
.\build.ps1
```

Output: `dist\RDownloader.exe` (one file, no console window).

For a versioned release package (exe, README, changelog, license and `SHA256SUMS.txt`):

```powershell
.\release.ps1
```

Output: `release\RDownloader-<version>-win64.zip`.

If `.python/` is missing, install CPython 3.13 for the current user and point `build.ps1`
at that interpreter, or create the toolchain with:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## Development and tests

```powershell
.\.python\python.exe -m unittest discover -s tests -v
.\.python\python.exe rdownloader.py --help
.\.python\python.exe rdownloader.py --gui
.\.python\python.exe smoke_test.py        # verifies dist\RDownloader.exe opens its window
```

## How a run works

1. **Scan** — the start URL is fetched, `<nav>` links are ignored, and every content
   row is classified using the site's markup (rows with a date are files, the rest are
   folders), so versioned folder names such as `FBNeo 1.0.0.03` are crawled correctly.
   Folders are queued breadth-first when recursive mode is enabled; full-site scans
   fetch several listing pages in parallel. File rows carry the date published by the
   listing.
2. **Compare & plan** — each file is compared with its local copy: missing → `New`;
   known remote and local sizes differ → `Update`; equal sizes → `Current` even when
   the server date changed. If the size cannot be determined, an existing local file
   stays `Current` unless **trust dates** is enabled. Extension filters are applied;
   the GUI additionally hides URLs listed in the output folder's
   `.rdownloader_done.cfg` and lets you tick folders/files.
3. **Transfer** — each file is written to `<output>/<category>/<subfolders>/<file>`
   through a `.rdpart` file, then renamed into place. Existing files are compared with
   the remote size: equal/larger is skipped, smaller is resumed from its current length.
   Failed requests retry with jittered back-off.
4. **Finish** — the CLI prints a one-line summary; the GUI shows counts, volume, speed and ETA.
   The GUI then reads each file of the run from disk again (only the folders that received
   files are listed again) and updates its rows, so Local size, Update and **Only changes**
   reflect what is actually there.

## Notes

- Requests carry the selected site's required headers and a descriptive User-Agent.
  Respect each site's terms and the copyright status of ROMs in your jurisdiction.
- Without a checksum manifest, integrity is inferred from byte size only.
  With `--checksums` (or the GUI field), completed files are verified against the
  SHA-256/512, SHA-1, MD5 or CRC32 digest you supply.
- `--token` overrides the built-in public-site token if the site changes it.

## Requirements

- Windows 10/11
- Python 3.11+ with Tk (3.13 recommended for development)
- `requests` and `pywebview` (installed via `requirements.txt`; the embedded login
  uses the WebView2 runtime included with Windows 10/11)

The repository includes a project-local Python toolchain in `.python/` for building and
testing without touching a system installation; it is excluded from version control.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Run the test suite before opening a pull request:

```powershell
.\.python\python.exe -m unittest discover -s tests -t . -v
```

## License

[MIT](LICENSE) © 2026 RDownloader contributors.

This project is not affiliated with any source site. Download only material you are legally
allowed to use.
