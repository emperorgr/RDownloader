# Roadmap

Priorities are ordered by user impact, then risk. Items marked **done** shipped in the
current unreleased changes; see `CHANGELOG.md`.

## P0 — correctness and data safety

- **done** Never treat a local file as complete when the remote size is unknown; resume
  or verify instead.
- **done** Restart on `416` when the local copy no longer matches the remote file.
- **done** Verify the finished byte count against the server's total and retry a
  mismatch.
- **done** Require the local file to still exist before trusting the download ledger.
- **done** Do not delete files that block a destination folder.
- **done** Handle Windows reserved device names.
- **done** Partial files — transfers go to `name.rdpart` and are `os.replace`d into
  place only after the size check, so a crash never leaves a half file under the
  final name.
- **done** Resume metadata — `ETag`/`Last-Modified` is stored per partial transfer and
  sent as `If-Range`; a changed remote file restarts instead of appending.
- **Disk-space preflight** — check free space against the planned byte total before a
  batch starts, and stop early with a clear message. **done** for each transfer: the
  engine now refuses to open a file when the drive cannot hold the remaining bytes.

## P1 — network behaviour

- **done** Global rate limit — one token bucket per run caps total bandwidth and HTTP
  requests per second across all workers. Optional per-host request caps are available
  with `--host-request-rate`, using lazily created buckets per URL host.
- **Cache freshness policy** — **done** configurable maximum age in the GUI (default
  24 h, `0` = never expire).
- **Conditional scans** — **done** each folder's listing is cached with its
  `ETag`/`Last-Modified`; a `304 Not Modified` reuses the cached entries. The crawl
  still visits every folder (the site has no recursive validator), but unchanged page
  bodies are not transferred or parsed.
- **HTTP hardening** — **done** for ranged downloads: `Accept-Encoding: identity` and
  separate connect/read timeouts. A total-transfer deadline (`--max-transfer-time`)
  aborts a transfer that runs too long and keeps the `.rdpart` for resume; it is off
  by default (`0`).
- **Proxy settings** — **done**: GUI **Proxy** field and `--proxy`; blank uses the
  environment proxy.

## P2 — integrity and verification

- **done** Checksums — GNU/BSD sum files, CSV/TSV and JSON manifests are supported; a
  finished `.rdpart` is verified before it is renamed, and an existing file is only
  skipped when it matches the manifest.
- **done** Size checks for scans — optional `--sizes` / **Fetch sizes on scan**, bounded
  by the scan workers and the shared request limiter.
- **done** Run manifests — `<output>\.rdownloader_runs\run-*.json` records status, size,
  path and error per file.

## P3 — UX and reliability

- **done** Persistent queue — `queue.json` is written at the start of a run and on
  Stop; the next launch offers to resume it.
- **done** Single-instance lock — a localhost socket guard prevents a second GUI.
- **done** Rotating log — `%STATE%\logs\rdownloader.log` (3 × 1 MB) with **Help → Open
  log file** and a global exception hook.
- **Better failure reporting** — **done** in part: **Retry failed** re-runs only failed
  files and manifests record the error text. Grouping by cause remains.
- **Large trees** — **done** for loading and sorting: rows are inserted and reordered
  in batched Tcl calls; status updates already touch only the changed row.
- **Portable vs installed mode** — **done**: state stays next to the exe when writable
  and falls back to `%APPDATA%\RDownloader`; `portable.txt` forces portable mode.
- **Accessibility** — **done** in part: DPI awareness, Tk scaling, initial focus and a
  dark theme and an optional system-theme follow mode. Full screen-reader labelling
  remains.
- **done** Settings redesign — tabbed Preferences window, slimmer main page,
  collapsible Filters strip, account indicator, persistent status bar, high-contrast
  theme, accent colours, font scaling and row density.
- **done** Naming filters — region/language tags in ROM names can be included or
  excluded from scans, downloads and RSS results.

## P4 — engineering and release

- **done** Split `gui.py` into `gui/` with `app.py`, `tree_model.py`, `dialogs.py`, a
  small `run_controller.py` state machine and a compatibility `__init__.py`.
- **Typed boundaries** — **done** in part: `rdownloader/plan.py` defines
  `DownloadPlan`/`DownloadOutcome`, used by the client and CLI, and the GUI delegates
  run state to `gui/run_controller.py`.
- **Quality gates** — **done** in part: `ruff` and `mypy` run in CI (non-blocking) and
  tests run on a Python 3.11/3.12/3.13 matrix; a coverage floor remains.
- **Deterministic tests** — **done**: `tests/fake_server.py` covers `429` +
  `Retry-After`, Range/`If-Range`, `416`, truncated bodies and mid-stream disconnects;
  seeded property tests cover URL-to-path mapping.
- **Supply chain** — **done** in part: exact-version lock files, a non-blocking
  `pip-audit` CI job and `tools/make_sbom.py` (CycloneDX) are in place; distribution
  hashes and executable signing remain.
- **Packaging** — consider `onedir` + zip for faster startup and add a proper icon;
  **done** hash-verified manifest updater (`--check-updates`, GUI **Check for updates**).
  A signed manifest/executable remains.
- **Docs** — **done** in part: a troubleshooting page and a short “how resume
  works” explainer; per-workflow screenshots remain.

## Deliberately out of scope

- Segmenting a single file across connections: more load on the source site for little
  user benefit on typical home connections.
- Bundling or linking copyrighted content; the tool stays a downloader only.
- Bypassing site rate limits, robots directives or access controls.
