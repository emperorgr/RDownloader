# Troubleshooting

## Login-required sites and cookies

Some supported sites allow public browsing but require a signed-in session for
downloads.

- Use the GUI **Login** window, sign in on the real site, then click **Finish sign-in**
  (or close the window). Do not type credentials directly into the app.
- Alternatively export a Netscape `cookies.txt` for the site and choose it in the
  **Cookies** field, or pass `--cookies FILE` on the command line.
- The normal browser session is not shared with RDownloader. Exporting the cookies or
  using the embedded login is required.
- **Remember session** saves the session-cookie file in the app state folder. The file
  is plain text and contains login credentials; keep it private and delete it to sign
  out.
- `RDOWNLOADER_COOKIE` can supply a raw `Cookie:` header for advanced setups. Cookies
  are only sent to matching domains.
- A `403` without a session is reported as needing a signed-in `cookies.txt`. Check
  that the cookie file is not expired and that you selected the right site.

## The 100 files / 24 hour allowance

Some supported sites allow 100 file downloads in a rolling 24-hour window.

- The login window and the signed-in listing page show `N of 100 files in the last 24
  hours`. RDownloader reads that banner and syncs `limits.json` instead of trusting
  only its own count.
- Use **Help > Refresh server allowance** to re-read the counter after downloading in a
  browser or signing in again.
- A run is limited to the remaining files. If no allowance is left, wait for the window
  to roll over.
- The local counter is a safety net. Browser downloads only appear after the server
  banner is refreshed, and the server may reset its window on a different schedule.

## Site folder layout

Some sites link files under a site-wide `downloads/` folder, but RDownloader does not
mirror that leading folder into the output. A site-root or `/downloads/` scan writes
`D:\Downloads\raine\...`, not `D:\Downloads\downloads\raine\...`.

If an older version already downloaded files under `<output>\downloads\`, the app moves
the file to the new location the next time it is selected (including its `.rdpart` and
`.rdpart.json` sidecars). The existing file is then skipped, so it is not downloaded
again or charged against the site's 24-hour allowance. If a file already exists in
the new location, the old copy is left untouched.

## A file shows as Update although it is unchanged

Comparison is size-first. If the remote and local byte sizes match, the file stays
`Current` even when the server reports a newer listing date. If the size is unknown,
the app fetches it for existing files before deciding; the result is cached with the
scan. If the size still cannot be determined, an existing file stays `Current` unless
date-based updates are enabled.

Some sites change file contents without changing the byte size. Enable **Settings > Downloads > Also treat a newer server date as an update (can cause
false updates)** or pass `--trust-dates` to opt into date-based updates. The compare
log also reports how many date-only changes were ignored because the size matched.

## A .7z shows as Update but its contents are the same

The site sometimes repacks an archive: the files inside are unchanged, but the archive is
compressed differently, so its size changes. A size-first compare then reports `Update`.

For `.7z` and `.zip` files whose size differs, the app reads the list of files inside both
archives (names, sizes and CRC32 checksums). When the lists match, the row shows
`Current (repacked)`, is treated as current and is skipped by **Download Updates**. The
log line `Content check: N archives compared, N identical (repacked, treated as current),
N different, N unreadable` gives the totals.

Limits:

- Only `.7z` with `.7z` and `.zip` with `.zip` are compared. Other formats or mixed pairs
  stay `Update`.
- The site must answer HTTP Range requests. If it ignores them, large archives stay `Update`.
- Encrypted 7z archives cannot be read and stay `Update`; encrypted zips are still read
  from their central directory.
- A row stays `Update` while the check is still running.
- Turn the check off with **Settings > Downloads > Compare archive contents when the size
  differs (.7z / .zip)**.

## Size column shows "…" or "?"

`…` means the remote size is still being fetched after the list appeared. The status
line shows `Fetching sizes: N/M` (or `Sizes: using cached sizes for N files, fetching M/T`
when some sizes came from the cache) and the rows fill in as batches arrive; you can select
files and browse the tree meanwhile. **Stop** cancels the size check; rows that were not
reached keep a date-only status. Sizes fetched before Stop are kept in the scan cache, so
the next load does not fetch them again. `?` means the site did not report a size for that
file even after the check, so the file is compared by date only.

If a reload with **Use cached scan** still shows `Fetching sizes` for most of the list, the
cached scan was saved without sizes (for example by an older version, or a size check that
was stopped before any sizes arrived). Let the check finish once; later reloads reuse the
sizes. A file whose listing date changed is sized again, as its size may have changed.

## Download buttons are disabled or show a count of 0

- A count is shown only for files in the current scope. Select a folder row to limit
  Download New/Updates/All to that folder, or click the tree background to clear it.
- **Download Updates** only covers files marked `Update` (and legacy `Size differs`).
  A folder with only new files has nothing for it; use **Download New** or **Download All**.
- While sizes are still being fetched the download buttons wait for the check to finish
  (a message says so); press **Stop** to end the check early.
- Run **Compare** first (or set the compare folder) so files have a New/Update status.

## Ticked files are not restored after a reload

Ticks are saved per start URL and output folder in `selection.json` in the state folder.
The key changes when either the URL or the output folder changes, so ticks made for one
output folder are not shown for another. Only files still present in the new scan are
restored, and a scan with nothing saved starts with nothing selected.

Only files that are still `New` or `Update` are ticked again. A file that is now `Current`
is not ticked, and the saved selection is rewritten without it. The restore happens after
the size check, so the ticks appear once every status is known. If **Download Selected**
shows a count that is higher than you expect, check the tree for ticked `Current` files:
they are downloaded only if you ticked them by hand in this scan.

## Local folder index looks out of date

The compare index is cached per folder in `cache\local_index\`. A folder is read again
only when its modification time changed, which Windows updates when files are added,
removed or renamed in it. A file overwritten in place without a rename can keep an old
size in the cache. Press **Update index** on the main window's Compare row, or right-click it
and choose **Full rebuild** to ignore the cache. **Update local index** (Settings > Advanced)
and **More > Index local folder now** start the same index. Untick **Cache local folder
index** to always read the folder. A cache file that cannot be read is ignored and rebuilt.

## Indexing seems stuck or takes a long time

The index runs in the background; the window stays usable. Progress shows in the status
line and the bar under the Compare row. Progress is counted per folder, so a folder with
many sub-folders can pause the count while it is read. Click **Cancel index** to stop; the
cancelled index keeps the previous cache, and the log says so. The Settings window can stay
open and the button there reports that indexing is running on the main window. If the
index keeps failing, the log shows `Local index failed: <error>` with the reason.

## Compare says every file is New

First check the log for `Compare folder not reachable: <path>: <error>`. The compare
folder must be readable by the account running RDownloader; a dropped network share or
missing permission is reported instead of silently marking files New.

If the folder is readable but its layout differs from the site (flat files, an extra
wrapper folder, or platform folders under a different parent), enable **Settings > Advanced > Match files by name when the folder layout differs**. The
default is on. Every compare path (whole scan, folder compare, the Compare button and the post-scan
check) uses the same lookup, so a file gets the same status wherever you start the compare:

1. Each remote file is looked up at the same relative folder under the compare folder,
   including its remote folder name (`coleco\1942sgm.7z`). When the compare was started
   from one remote folder and the compare folder is that folder itself, the app also
   tries the file directly in the compare folder.
2. If it is not there, the app looks for a file with the same name elsewhere under the
   compare folder, preferring a file of the same size, then one in a folder with the same
   name as the remote folder, then a single file with that name.
3. A file with the same name but a different size is an `Update`, never `New`.
4. Only when several same-name files cannot be told apart is the file left unmatched
   (`New`). The log reports these as `ambiguous`; they are never reported as Removed.

The log line `Matched: N at mapped path, N by name in other folders, N ambiguous, N not
found` after each compare shows how each file was resolved.

UNC paths entered with forward slashes (`//server/share`) are normalized to
`\\server\share` for Output, Compare and Checksum paths. Use `--no-match-by-name` on the
CLI to require the exact mapped layout.

## Files show as Removed

A `Removed` row is a file that is on disk in the compared folder but that no file on the
server matched. The logic, in plain words:

1. Each remote file is first looked up in the same subfolder locally, following the
   site's layout under the compare folder.
2. If it is not there, the app looks for a file with the same name elsewhere in the
   compare folder (see the lookup order above). A file found this way is matched and is
   not reported as removed; the **Local path** column shows where it was found, marked
   `(matched by name)`.
3. Sizes decide. A file with the same size is `Current` even if the server date changed.
   A different size, including a same-name file in the wrong folder, is `Update`. A file
   with no match is `New`.
4. Any local file that no remote file matched is `Removed` (on disk, not on the server).
   Only the folder for the start URL is checked, with the scan's extension filter.
   Sidecars, partial downloads, the cookies file, hidden files and the `_removed` folder
   are never reported.

Nothing is deleted or moved automatically. Keep (hide) is the default action. Move and
delete ask for confirmation first and log every file. If you see `Removed` rows you did
not expect, check that the **Compare** folder is the right one, that the listing was
complete (a partial scan can make files look removed), and that the layout matches the
site. Turn detection off in **Settings > Advanced** if you only want Current / Update /
New.

## Long paths

- RDownloader uses the Windows `\\?\` long-path prefix for file access, so deep
  output folders work even when the path is longer than the historical 260-character
  limit.
- Some external tools, antivirus scanners and archive programs still use the old limit.
  If another program cannot open the files, move the output closer to the drive root.
- On Windows 10/11 you can also enable long paths system-wide (Group Policy
  **Enable Win32 long paths**, or the `LongPathsEnabled` registry value).
- Reserved device names and case-only filename collisions are handled or skipped during
  scans; check the log for `[scan] case collision` messages.

## Antivirus and SmartScreen warnings

- The release executable is not code-signed, so Windows SmartScreen may show
  "Windows protected your PC". Use **More info > Run anyway** only if you downloaded it
  from the official release.
- Compare the download with the published `SHA256SUMS.txt`, or build the executable
  yourself from source.
- The one-file PyInstaller build extracts itself to a temporary folder at startup.
  Some antivirus products flag or quarantine that behaviour. If the app disappears on
  launch, check the antivirus quarantine and add an exclusion for the executable or its
  temporary extraction folder.
- Downloading many files quickly can also trigger heuristic network or file-write
  warnings. Review the alert before allowing the action.

## Where the logs are

- The rotating log is `logs\rdownloader.log`, next to the executable in portable mode,
  or in `%APPDATA%\RDownloader\logs\rdownloader.log` when the program folder is not
  writable.
- It keeps three files of up to 1 MB each. **Help > Open log file** opens the current
  one directly.
- Each run also writes an audit manifest to
  `<output>\.rdownloader_runs\run-<timestamp>.json` with the status, size, path and
  error for every file.
- Scan and page caches live in `cache\` next to the executable. **Help > Open cache
  folder** opens that location; clearing the cache forces a fresh scan.

If a problem persists, include the relevant log lines and the run manifest in a bug
report.
