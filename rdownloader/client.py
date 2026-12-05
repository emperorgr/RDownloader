"""HTTP engine: recursive crawling plus resumable, retrying downloads."""

from __future__ import annotations

import concurrent.futures as cf
import errno
import html
import json
import os
import random
import re
import shutil
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.cookiejar import LoadError, MozillaCookieJar
from pathlib import Path
from urllib.parse import urlparse

import requests

from .cache import PageCache
from .checksum import ChecksumEntry, ChecksumError, file_digest
from .config import (
    CHUNK_SIZE,
    LISTING_TIMEOUT,
    MAX_ATTEMPTS,
    MAX_BACKOFF,
    PART_META_SUFFIX,
    PART_SUFFIX,
    RETRY_AFTER_CAP,
    RETRYABLE_STATUS,
    USER_AGENT,
    Options,
)
from .limits import parse_usage_text
from .plan import DownloadPlan
from .ratelimit import RateLimitCancelled, RateLimiter
from .sites import DEFAULT_SITE, request_headers, site_for_url
from .util import (
    ListingEntry,
    ProgressBar,
    classify_entry,
    display_path_for,
    download_target,
    extract_listing,
    fs_path,
    human_bytes,
    local_path_for,
    write_atomic,
)

DOWNLOADED = "downloaded"
RESUMED = "resumed"
SKIPPED = "skipped"
ALREADY_COMPLETE = "complete"


class DownloadStopped(Exception):
    """Raised when the user asks to stop during a transfer."""


class ChecksumMismatch(OSError):
    """The downloaded bytes do not match the manifest digest."""


class InsufficientSpace(OSError):
    """The destination drive cannot hold the remaining bytes."""


class TransferDeadline(OSError):
    """A single transfer attempt ran longer than the configured deadline."""


@dataclass(frozen=True, slots=True)
class DownloadResult:
    path: Path
    status: str  # downloaded | resumed | skipped | complete

    @property
    def size(self) -> int:
        try:
            return fs_path(self.path).stat().st_size
        except OSError:
            return 0


def _backoff(attempt: int, cap: float = MAX_BACKOFF) -> float:
    return min(cap, 2.0 ** attempt) + random.random()


def _retry_after(error: Exception | None) -> float | None:
    """Seconds requested by a ``Retry-After`` header, if the server sent one."""
    response = getattr(error, "response", None) if error is not None else None
    headers = getattr(response, "headers", None) or {}
    value = str(headers.get("Retry-After") or "").strip()
    if not value:
        return None
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


def _delay_for(attempt: int, error: Exception | None = None) -> float:
    """Wait time before the next attempt: ``Retry-After`` first, else back-off."""
    requested = _retry_after(error)
    if requested is not None:
        return min(requested, RETRY_AFTER_CAP)
    return _backoff(attempt)


def _sleep(seconds: float, stop_check=None) -> None:
    """Sleep in small slices so *Stop* aborts a retry wait promptly."""
    if stop_check is None:
        time.sleep(seconds)
        return
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        if stop_check():
            raise DownloadStopped("Stopped by user")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.2, remaining))


def _remove(path: Path) -> None:
    try:
        fs_path(path).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _file_size(path: Path) -> int | None:
    try:
        return fs_path(path).stat().st_size
    except OSError:
        return None


def _read_part_meta(path: Path) -> dict:
    """Read resume metadata; a missing or corrupt sidecar is simply ignored."""
    try:
        payload = json.loads(fs_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_part_meta(path: Path, url: str, etag: str, last_modified: str,
                     total: int | None) -> None:
    payload = {
        "url": url,
        "etag": etag,
        "last_modified": last_modified,
        "total": total,
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        write_atomic(path, json.dumps(payload))
    except OSError:
        pass


def legacy_layout_path(file_url: str, target: Path, output: Path) -> Path | None:
    """Path of *target* under the old ``<output>/<strip_root>/`` layout."""
    site = site_for_url(file_url)
    strip = site.strip_root if site is not None else ""
    if not strip:
        return None
    try:
        relative = Path(target).relative_to(output)
    except ValueError:
        return None
    if not relative.parts or relative.parts[0].casefold() == strip.casefold():
        return None
    return Path(output) / strip / relative


class RDownloaderClient:
    """Talks to the site: crawls listings and downloads individual files."""

    def __init__(self, opts: Options) -> None:
        self.opts = opts
        #: Start URL, used both as crawl root and as path-mapping base.
        self.start: str | None = None
        self._site_value = None
        self._local = threading.local()
        self._log_lock = threading.Lock()
        self._cookies_lock = threading.Lock()
        self._cookies_logged = False
        self._cookies_error_logged = False
        self.rate = RateLimiter(opts.request_rate_limit, opts.bandwidth_limit,
                                host_requests_per_second=opts.host_request_rate_limit)

    # -- sessions ---------------------------------------------------------- #
    def site(self):  # noqa: ANN201 - returns sites.Site
        if self._site_value is None:
            self._site_value = site_for_url(self.start or "") or DEFAULT_SITE
        return self._site_value

    def _load_cookies(self, session: requests.Session) -> None:
        site = self.site()
        if not site.needs_auth:
            return

        raw = (self.opts.cookie_header or "").strip()
        if not raw:
            raw = os.environ.get("RDOWNLOADER_COOKIE", "").strip()
        if raw:
            session.headers["Cookie"] = raw
            return

        path = str(getattr(self.opts, "cookies_path", "") or "").strip()
        if not path:
            return
        jar = MozillaCookieJar(path)
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except (OSError, LoadError) as error:
            with self._cookies_lock:
                should_log = not self._cookies_error_logged
                self._cookies_error_logged = True
            if should_log:
                self._log(f"  [cookies] could not read {path}: {error}")
        else:
            session.cookies.update(jar)
            with self._cookies_lock:
                should_log = not self._cookies_logged
                self._cookies_logged = True
            if should_log:
                self._log(f"  [cookies] loaded {len(jar)} cookie(s) from {path}")

    @property
    def session(self) -> requests.Session:
        """One session per thread: safe under the worker pool, reuses sockets."""
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            headers = {"User-Agent": USER_AGENT}
            headers.update(request_headers(self.site(), self.opts.token))
            session.headers.update(headers)
            if self.opts.proxy:
                session.proxies.update({"http": self.opts.proxy,
                                        "https": self.opts.proxy})
            self._load_cookies(session)
            self._local.session = session
        return session

    # -- logging ----------------------------------------------------------- #
    def _log(self, message: str) -> None:
        with self._log_lock:
            if not self.opts.quiet:
                print(message, flush=True)
            if self.opts.log_cb is not None:
                try:
                    self.opts.log_cb(message)
                except Exception:  # noqa: BLE001 - callbacks must not kill a transfer
                    pass

    # -- HTTP with retry --------------------------------------------------- #
    def _timeouts(self, timeout: float | None = None) -> tuple[float, float]:
        """(connect, read) timeout pair so a dead host fails quickly."""
        value = float(self.opts.timeout if timeout is None else timeout)
        return (min(15.0, value), value)

    def _get(self, url: str, *, timeout: float | None = None,
             attempts: int | None = None, stop_check=None, **kwargs) -> requests.Response:
        timeout = self.opts.timeout if timeout is None else timeout
        attempts = MAX_ATTEMPTS if attempts is None else attempts
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            if stop_check and stop_check():
                raise DownloadStopped("Stopped by user")
            try:
                self.rate.wait_request(host=urlparse(url).hostname)
                response = self.session.get(url, timeout=self._timeouts(timeout), **kwargs)
                if response.status_code in RETRYABLE_STATUS:
                    raise requests.HTTPError(f"HTTP {response.status_code}", response=response)
                return response
            except requests.RequestException as error:
                last_error = error
                if attempt == attempts:
                    break
                delay = _delay_for(attempt, error)
                self._log(f"    retry {attempt}/{attempts - 1} after: {error} "
                          f"(sleeping {delay:.1f}s)")
                _sleep(delay, stop_check)

        raise last_error  # type: ignore[misc]

    def _head(self, url: str, *, timeout: float | None = None,
              attempts: int | None = None, stop_check=None, **kwargs) -> requests.Response:
        timeout = self.opts.timeout if timeout is None else timeout
        attempts = MAX_ATTEMPTS if attempts is None else attempts
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            if stop_check and stop_check():
                raise DownloadStopped("Stopped by user")
            try:
                self.rate.wait_request(host=urlparse(url).hostname)
                response = self.session.head(url, timeout=self._timeouts(timeout),
                                             **kwargs)
                if response.status_code in RETRYABLE_STATUS:
                    raise requests.HTTPError(f"HTTP {response.status_code}",
                                             response=response)
                return response
            except requests.RequestException as error:
                last_error = error
                if attempt == attempts:
                    break
                delay = _delay_for(attempt, error)
                self._log(f"    retry {attempt}/{attempts - 1} after: {error} "
                          f"(sleeping {delay:.1f}s)")
                _sleep(delay, stop_check)

        raise last_error  # type: ignore[misc]

    def fetch_entries(self, url: str) -> list[ListingEntry]:
        response = self._get(url, timeout=LISTING_TIMEOUT, attempts=2)
        if response.status_code != 200:
            raise RuntimeError(f"Listing failed: HTTP {response.status_code} for {url}")
        return extract_listing(response.text, url)

    def _fetch_for_crawl(self, url: str, page_cache: PageCache | None,
                         stop_check=None) -> tuple[list[ListingEntry], bool]:
        """Fetch a listing, reusing cached entries on HTTP 304.

        Returns ``(entries, changed)``. Without a cache this is a plain fetch.
        """
        if page_cache is None:
            if stop_check and stop_check():
                raise DownloadStopped("Stopped by user")
            return self.fetch_entries(url), True

        cached = page_cache.get(url)
        headers: dict[str, str] = {}
        if cached is not None:
            if cached.etag:
                headers["If-None-Match"] = cached.etag
            if cached.last_modified:
                headers["If-Modified-Since"] = cached.last_modified

        response = self._get(url, timeout=LISTING_TIMEOUT, attempts=2, headers=headers,
                             stop_check=stop_check)
        if response.status_code == 304 and cached is not None:
            return list(cached.entries), False
        if response.status_code != 200:
            raise RuntimeError(f"Listing failed: HTTP {response.status_code} for {url}")

        entries = extract_listing(response.text, url)
        page_cache.put(url, entries, response.headers.get("ETag", ""),
                       response.headers.get("Last-Modified", ""))
        return entries, True

    def fetch_feed(self, url: str | None = None) -> str:
        """Download the site's RSS feed as text."""
        target = (url or self.site().rss_url).strip()
        if not target:
            raise RuntimeError("This site does not provide an RSS feed.")
        response = self._get(target, timeout=LISTING_TIMEOUT, attempts=2)
        response.raise_for_status()
        return response.text

    def fetch_usage(self) -> tuple[int, int] | None:
        """Read the server's ``N of M files in the last 24 hours`` banner."""
        site = self.site()
        if not site.daily_limit:
            return None
        try:
            response = self._get(site.base_url, timeout=LISTING_TIMEOUT, attempts=1)
        except requests.RequestException:
            return None
        if response.status_code != 200:
            return None
        text = html.unescape(re.sub(r"<[^>]+>", " ", response.text))
        return parse_usage_text(re.sub(r"\s+", " ", text))

    def fetch_links(self, url: str) -> list[str]:
        return [entry.url for entry in self.fetch_entries(url)]

    def fill_sizes_batches(self, entries: list[ListingEntry], stop_check=None,
                           workers: int = 4, batch_size: int = 100):
        """Yield ``{url: size}`` dicts for the entries that lack a size.

        Batches are fetched in order so the caller can show progress and update
        the list while the rest is still being checked. Stops early when
        *stop_check* returns true; unfinished entries are simply not yielded.
        """
        missing = [entry for entry in entries if entry.size is None]
        step = max(1, batch_size)
        for start in range(0, len(missing), step):
            if stop_check and stop_check():
                return
            batch = missing[start:start + step]

            def size_of(entry: ListingEntry) -> int | None:
                if stop_check and stop_check():
                    return None
                return self.remote_size(entry.url)

            with cf.ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
                sizes = list(pool.map(size_of, batch))
            # Sizes already fetched are passed on even when Stop came mid-batch;
            # entries skipped by the stop come back as None (unknown).
            yield {entry.url: size for entry, size in zip(batch, sizes)}
            if stop_check and stop_check():
                return

    def fill_sizes(self, entries: list[ListingEntry], stop_check=None,
                   workers: int = 4) -> list[ListingEntry]:
        """Return *entries* with missing remote sizes filled in."""
        missing = [entry for entry in entries if entry.size is None]
        if not missing:
            return entries

        def size_of(entry: ListingEntry) -> int | None:
            if stop_check and stop_check():
                return None
            return self.remote_size(entry.url)

        with cf.ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
            sizes = list(pool.map(size_of, missing))
        mapping = {entry.url: size for entry, size in zip(missing, sizes)}
        return [entry if entry.size is not None
                else replace(entry, size=mapping.get(entry.url))
                for entry in entries]

    # -- crawling ---------------------------------------------------------- #
    def crawl(self, start_url: str, stop_check=None, scan_workers: int = 4,
              extra_starts=(), page_cache: PageCache | None = None,
              fetch_sizes: bool | None = None,
              on_progress=None) -> list[ListingEntry]:
        """Breadth-first walk of the category tree, returning files and dates.

        When *page_cache* is given, listing pages are revalidated with
        ``If-None-Match``/``If-Modified-Since`` and unchanged pages reuse their
        cached entries.

        *fetch_sizes* overrides ``opts.fetch_sizes``; pass ``False`` to list
        files first and size them later with :meth:`fill_sizes_batches`.
        *on_progress(pages_done, pages_pending)* is called after each listing.
        """
        files: list[ListingEntry] = []
        seen_files: set[str] = set()
        seen_targets: dict[str, str] = {}
        starts = [start_url]
        for extra in extra_starts:
            if extra not in starts:
                starts.append(extra)
        seen_dirs: set[str] = set(starts)
        pending: list[str] = list(starts)
        scanned_pages = 0
        cached_pages = 0
        first_error: Exception | None = None

        def consume(directory_url: str, entries: list[ListingEntry]) -> None:
            nonlocal scanned_pages
            scanned_pages += 1
            for entry in entries:
                child = classify_entry(entry, directory_url)
                if child is None:
                    continue
                if child.kind == "file":
                    if child.url in seen_files or not self.opts.ext_allowed(child.name):
                        continue
                    target_key = str(local_path_for(child.url, start_url)).casefold()
                    previous = seen_targets.get(target_key)
                    if previous is not None and previous != child.url:
                        self._log(f"  [scan] case collision: {child.url} would "
                                  f"overwrite {previous}; skipped")
                        continue
                    seen_targets[target_key] = child.url
                    seen_files.add(child.url)
                    files.append(ListingEntry(child.url, child.name, entry.date, "file",
                                              entry.size))
                elif self.opts.recursive and child.url not in seen_dirs:
                    seen_dirs.add(child.url)
                    pending.append(child.url)

        def _report() -> None:
            if on_progress is not None:
                try:
                    on_progress(scanned_pages, len(pending))
                except Exception:  # noqa: BLE001 - progress must never stop a scan
                    pass

        def note_failure(directory_url: str, error: Exception) -> None:
            nonlocal first_error
            if first_error is None:
                first_error = error
            self._log(f"  [scan] {directory_url} failed: {error}")

        if scan_workers <= 1:
            while pending:
                if stop_check and stop_check():
                    self._log("Scan stopped by user \u2014 returning files found so far.")
                    break
                directory_url = pending.pop(0)
                self._log(f"[scan] {directory_url}")
                try:
                    entries, changed = self._fetch_for_crawl(directory_url, page_cache,
                                                             stop_check)
                except DownloadStopped:
                    self._log("Scan stopped by user \u2014 returning files found so far.")
                    break
                except Exception as error:  # noqa: BLE001 - keep scanning other folders
                    note_failure(directory_url, error)
                    continue
                if not changed:
                    cached_pages += 1
                consume(directory_url, entries)
                _report()
                state = "done" if changed else "unchanged (cached)"
                self._log(f"  [scan] {directory_url} {state} | "
                          f"total files found: {len(files)}")
        else:
            with cf.ThreadPoolExecutor(max_workers=scan_workers) as pool:
                while pending:
                    if stop_check and stop_check():
                        self._log("Scan stopped by user \u2014 returning files found so far.")
                        break
                    batch = pending[:scan_workers]
                    del pending[:scan_workers]
                    futures: dict[cf.Future, str] = {}
                    for directory_url in batch:
                        self._log(f"[scan] {directory_url}")
                        futures[pool.submit(self._fetch_for_crawl, directory_url,
                                            page_cache, stop_check)] = directory_url
                    stopped_during_batch = False
                    for future in cf.as_completed(futures):
                        directory_url = futures[future]
                        try:
                            entries, changed = future.result()
                        except DownloadStopped:
                            self._log("Scan stopped by user \u2014 returning files "
                                      "found so far.")
                            stopped_during_batch = True
                            break
                        except Exception as error:  # noqa: BLE001
                            note_failure(directory_url, error)
                            continue
                        if not changed:
                            cached_pages += 1
                        consume(directory_url, entries)
                        _report()
                        state = "done" if changed else "unchanged (cached)"
                        self._log(f"  [scan] {directory_url} {state} | "
                                  f"total files found: {len(files)}")
                    if stopped_during_batch:
                        break

        want_sizes = self.opts.fetch_sizes if fetch_sizes is None else fetch_sizes
        if want_sizes and files:
            self._log(f"  [scan] fetching sizes for {len(files):,} file(s) \u2026")
            files = self.fill_sizes(files, stop_check=stop_check,
                                    workers=scan_workers)
            known = sum(1 for entry in files if entry.size is not None)
            self._log(f"  [scan] sizes: {known:,}/{len(files):,} known")

        if cached_pages:
            self._log(f"  [scan] {cached_pages} page(s) unchanged (HTTP 304); "
                      "reused cached listings.")
        if scanned_pages == 0 and first_error is not None:
            raise first_error
        return files

    # -- output paths ------------------------------------------------------ #
    def target_path(self, file_url: str) -> Path:
        return self.opts.output / local_path_for(file_url, self.start or file_url)

    def legacy_layout_path(self, file_url: str, target: Path) -> Path | None:
        """Path of *target* under the old ``<output>/<strip_root>/`` layout."""
        return legacy_layout_path(file_url, target, self.opts.output)

    def _migrate_legacy_layout(self, file_url: str, target: Path) -> bool:
        """Move a file from the old ``downloads/`` layout into the new location."""
        legacy = self.legacy_layout_path(file_url, target)
        if legacy is None:
            return False
        if not fs_path(legacy).is_file() or fs_path(target).exists():
            return False
        self.ensure_directory(target.parent)

        pairs = [(legacy, target)]
        for suffix in (PART_SUFFIX, PART_META_SUFFIX):
            pairs.append((legacy.with_name(legacy.name + suffix),
                          target.with_name(target.name + suffix)))
        moved = False
        for source, destination in pairs:
            if not fs_path(source).is_file() or fs_path(destination).exists():
                continue
            try:
                os.replace(fs_path(source), fs_path(destination))
            except OSError as error:
                self._log(f"    [migrate] {target.name}: could not move {source}: {error}")
                continue
            moved = True
        if moved:
            try:
                old_relative = legacy.relative_to(self.opts.output).as_posix()
            except ValueError:
                old_relative = str(legacy)
            self._log(f"    [migrate] {target.name}: moved legacy file from "
                      f"{old_relative}")
        return moved

    def plan_download(self, file_url: str,
                      target_override: Path | None = None,
                      known_size: int | None = None,
                      foreign_folders: frozenset[str] | None = None) -> DownloadPlan:
        """Build a typed plan for one file without touching the network.

        *foreign_folders* (see :func:`util.scanned_folder_keys`) makes a target
        inside another scanned remote folder fall back to the mapped path.
        """
        target, warning = download_target(
            self.opts.output, file_url, self.start or file_url,
            target_override=target_override, foreign_folders=foreign_folders)
        if warning is not None:
            self._log(f"    [path] {Path(file_url).name}: {warning}")
        return DownloadPlan(file_url, target, known_size)

    @staticmethod
    def ensure_directory(directory: Path) -> None:
        """Create *directory*, refusing to delete a file that blocks it."""
        for candidate in reversed((directory, *directory.parents)):
            if fs_path(candidate).is_file():
                raise OSError(f"Cannot create folder '{directory}': "
                              f"'{candidate}' is a file")
        fs_path(directory).mkdir(parents=True, exist_ok=True)

    # -- remote size ------------------------------------------------------- #
    def remote_size(self, url: str) -> int | None:
        """Remote file size in bytes, or ``None`` when it cannot be determined."""
        try:
            response = self._head(url, attempts=2,
                                  headers={"Accept-Encoding": "identity"})
            if response.status_code == 200:
                encoding = str(response.headers.get("Content-Encoding") or "").lower()
                length = response.headers.get("Content-Length")
                if (length and length.isdigit()
                        and encoding in ("", "identity")):
                    return int(length)
        except requests.RequestException:
            pass

        # Some servers reject HEAD; probe with a single-byte range instead.
        try:
            response = self._get(url, attempts=2,
                                 headers={"Range": "bytes=0-0",
                                          "Accept-Encoding": "identity"})
            if response.status_code in (200, 206):
                return self._total_size(response, 0)
        except requests.RequestException:
            pass
        return None

    @staticmethod
    def _total_size(response: requests.Response, start: int) -> int | None:
        content_range = response.headers.get("Content-Range")
        if content_range and "/" in content_range:
            tail = content_range.rsplit("/", 1)[1]
            if tail.isdigit():
                return int(tail)
        length = response.headers.get("Content-Length")
        if length and length.isdigit():
            return start + int(length)
        return None

    # -- checksums --------------------------------------------------------- #
    def _expected_checksum(self, file_url: str) -> ChecksumEntry | None:
        index = self.opts.checksum_index
        if index is None:
            return None
        relative = display_path_for(file_url, self.start or file_url)
        return index.lookup(relative, file_url)

    @staticmethod
    def _matches_checksum(path: Path, expected: ChecksumEntry) -> bool:
        try:
            return file_digest(path, expected.algorithm) == expected.digest
        except (OSError, ChecksumError):
            return False

    def _stream_chunk_size(self) -> int:
        """Smaller chunks keep a bandwidth limit smooth instead of bursty."""
        rate = self.opts.bandwidth_limit
        if rate <= 0:
            return CHUNK_SIZE
        return max(64 * 1024, min(CHUNK_SIZE, int(rate / 4) or 64 * 1024))

    @staticmethod
    def _require_space(directory: Path, needed: int, name: str) -> None:
        """Fail before writing when the destination cannot hold the remaining bytes."""
        try:
            free = shutil.disk_usage(directory).free
        except OSError:
            return
        if needed > free:
            raise InsufficientSpace(
                f"not enough free space for '{name}': need {human_bytes(needed)}, "
                f"only {human_bytes(free)} available")

    # -- one file: skip-if-complete, resume, retry ------------------------- #
    def download_file(self, file_url: str, stop_check=None,
                      overwrite: bool = False,
                      target_override: Path | None = None,
                      known_size: int | None = None,
                      foreign_folders: frozenset[str] | None = None) -> DownloadResult:
        plan = self.plan_download(file_url, target_override, known_size,
                                  foreign_folders=foreign_folders)
        target = plan.dest
        self.ensure_directory(target.parent)
        name = target.name
        part = target.with_name(target.name + PART_SUFFIX)
        meta_path = target.with_name(target.name + PART_META_SUFFIX)
        self._migrate_legacy_layout(file_url, target)
        expected = self._expected_checksum(file_url)

        start = 0
        work = part
        if not overwrite:
            target_size = _file_size(target)
            if self.opts.check_size and target_size is not None:
                remote = (known_size if known_size is not None
                          else self.remote_size(file_url))
                # Only a *known* remote size can prove the local copy is complete.
                # When HEAD/Range probing fails, fall through and resume instead of
                # silently treating a partial file as finished.
                if remote is not None and target_size >= remote:
                    if expected is None or self._matches_checksum(target, expected):
                        _remove(part)
                        _remove(meta_path)
                        return DownloadResult(target, SKIPPED)
                    self._log(f"    [verify] {name}: local file does not match the "
                              "manifest; downloading it again")
                    overwrite = True
            if not overwrite and self.opts.resume:
                part_size = _file_size(part)
                if part_size is not None:
                    start = part_size
                elif target_size is not None:
                    # Backwards compatibility: older versions left partial transfers
                    # at the final path. Resume that file in place; only new transfers
                    # use the .rdpart name.
                    work = target
                    start = target_size

        meta = _read_part_meta(meta_path) if start else {}
        initial = start
        restarted = False
        deadline = self.opts.max_transfer_time
        use_bar = self.opts.live_bar and self.opts.workers == 1
        last_error: Exception | None = None
        truncated = False
        completed = False
        checksum_failures = 0

        for attempt in range(1, MAX_ATTEMPTS + 1):
            if stop_check and stop_check():
                raise DownloadStopped(name)
            transfer_started = time.monotonic()
            try:
                self.rate.wait_request(stop_check, host=urlparse(file_url).hostname)
            except RateLimitCancelled:
                raise DownloadStopped(name) from None

            headers: dict[str, str] = {"Accept-Encoding": "identity"}
            if start and self.opts.resume:
                headers["Range"] = f"bytes={start}-"
                etag = str(meta.get("etag") or "")
                last_modified = str(meta.get("last_modified") or "")
                # Weak ETags are not valid for If-Range; dates work for both.
                validator = etag if etag and not etag.startswith("W/") else last_modified
                if validator:
                    headers["If-Range"] = validator

            timeout = self._timeouts()
            if deadline > 0:
                timeout = (min(timeout[0], deadline), min(timeout[1], deadline))
            try:
                with self.session.get(file_url, stream=True, headers=headers,
                                      timeout=timeout) as response:
                    if response.status_code == 416:  # nothing left to send
                        remote_total = self._total_size(response, 0)
                        if remote_total == start:
                            if (expected is not None
                                    and not self._matches_checksum(work, expected)):
                                self._log(f"    [verify] {name}: complete-sized partial "
                                          "does not match the manifest; restarting")
                                _remove(work)
                                _remove(meta_path)
                                start = 0
                                restarted = True
                                meta = {}
                                continue
                            self._finalize(work, target, meta_path)
                            return DownloadResult(target, ALREADY_COMPLETE)
                        # The local copy is larger than (or out of sync with) the
                        # remote file: discard it and start over.
                        self._log(f"    [dl] {name}: local copy does not match the "
                                  "remote file; restarting from zero")
                        _remove(work)
                        _remove(meta_path)
                        start = 0
                        restarted = True
                        meta = {}
                        continue
                    response.raise_for_status()
                    if start and response.status_code == 200:  # Range or validator refused
                        start = 0
                        restarted = True

                    etag = response.headers.get("ETag", "")
                    last_modified = response.headers.get("Last-Modified", "")
                    total = self._total_size(response, start)
                    if total is not None and total > start:
                        self._require_space(work.parent, total - start, name)
                    meta = {"etag": etag, "last_modified": last_modified, "total": total}
                    _write_part_meta(meta_path, file_url, etag, last_modified, total)

                    bar = ProgressBar(name, (total - start) if total else None) if use_bar else None
                    callback = self.opts.progress_cb
                    current = start
                    last_time = time.monotonic()
                    last_bytes = current

                    with open(fs_path(work), "ab" if start else "wb") as handle:
                        if not start:
                            truncated = True
                        for chunk in response.iter_content(self._stream_chunk_size()):
                            if stop_check and stop_check():
                                raise DownloadStopped(name)
                            if not chunk:
                                continue
                            try:
                                self.rate.wait_bytes(len(chunk), stop_check,
                                                     host=urlparse(file_url).hostname)
                            except RateLimitCancelled:
                                raise DownloadStopped(name) from None
                            handle.write(chunk)
                            current += len(chunk)
                            if bar:
                                bar.add(len(chunk))
                            if callback:
                                now = time.monotonic()
                                elapsed = now - last_time
                                if elapsed >= 0.25:  # throttle to ~4 reports/sec
                                    callback(name, current, total, (current - last_bytes) / elapsed)
                                    last_time, last_bytes = now, current
                            if (deadline > 0
                                    and time.monotonic() - transfer_started >= deadline):
                                raise TransferDeadline(
                                    f"transfer deadline of {deadline:g}s exceeded for "
                                    f"'{name}'")

                    # Verify the finished size before it is reported as downloaded.
                    # Some servers send no Content-Length; then the size listed
                    # earlier (known_size) is the only expectation we have.
                    written = _file_size(work) or 0
                    expected_size = total if total is not None else known_size
                    if expected_size is not None and written != expected_size:
                        if written > expected_size:
                            _remove(work)
                            _remove(meta_path)
                        raise OSError(f"size mismatch for '{name}': expected "
                                      f"{expected_size} bytes, got {written}")

                    if expected is not None:
                        actual = file_digest(work, expected.algorithm)
                        if actual != expected.digest:
                            _remove(work)
                            _remove(meta_path)
                            raise ChecksumMismatch(
                                f"checksum mismatch for '{name}': expected "
                                f"{expected.algorithm} {expected.digest}, got {actual}")
                        self._log(f"    [verify] {name}: {expected.algorithm} ok")

                if bar:
                    bar.finish()
                self._finalize(work, target, meta_path)
                completed = True
                break  # transfer finished; no more attempts needed
            except ChecksumMismatch as error:
                last_error = error
                checksum_failures += 1
                self._log(f"    [verify] {error}")
                if attempt == MAX_ATTEMPTS or checksum_failures >= 2:
                    break
                start = 0
                restarted = True
                _sleep(_delay_for(attempt), stop_check)
            except InsufficientSpace as error:
                last_error = error
                self._log(f"    [dl] {error}")
                break
            except (requests.RequestException, OSError) as error:
                last_error = error
                if isinstance(error, requests.HTTPError):
                    response = getattr(error, "response", None)
                    status = getattr(response, "status_code", 0)
                    if status and status < 500 and status not in RETRYABLE_STATUS:
                        if status in (401, 403) and self.site().needs_auth:
                            if not (self.opts.cookies_path
                                    or os.environ.get("RDOWNLOADER_COOKIE")):
                                last_error = RuntimeError(
                                    f"{self.site().name} downloads need a signed-in "
                                    "cookies.txt export (Cookies field)")
                        break
                if isinstance(error, OSError) and not isinstance(
                        error, requests.RequestException):
                    if error.errno in (errno.EACCES, errno.EPERM, errno.ENOSPC):
                        break
                if attempt == MAX_ATTEMPTS:
                    break
                work_size = _file_size(work)
                if work_size is not None and (not overwrite or truncated):
                    start = work_size
                else:
                    start = 0
                delay = _delay_for(attempt, error)
                self._log(f"    [dl] {error} -> retry in {delay:.1f}s "
                          f"(resuming at {human_bytes(start)})")
                _sleep(delay, stop_check)

        if not completed:
            raise RuntimeError(f"Download failed for '{name}': {last_error}")

        return DownloadResult(target,
                              RESUMED if initial > 0 and not restarted else DOWNLOADED)

    @staticmethod
    def _finalize(work: Path, target: Path, meta_path: Path) -> None:
        """Atomically move a finished transfer into place and drop its metadata."""
        if work != target:
            os.replace(fs_path(work), fs_path(target))
        _remove(meta_path)

    # -- cleanup ----------------------------------------------------------- #
    def close(self) -> None:
        """Close the calling thread's session, if one was opened."""
        session = getattr(self._local, "session", None)
        if session is not None:
            session.close()
            self._local.session = None
