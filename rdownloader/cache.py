"""Persistent cache of scan results, one JSON file per starting URL."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, replace
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from .util import ListingEntry, parse_listing_date, write_atomic

CACHE_VERSION = 3
PAGE_CACHE_VERSION = 1
#: Meaning of the stored ``size`` values. Version 2 caches hold byte counts from
#: exact probes (1024-based listings). Caches without the marker were written by
#: builds that read rounded listing sizes in decimal units; see
#: :func:`drop_unverified_sizes`.
SIZES_VERSION = 2


def _optional_int(value) -> int | None:  # noqa: ANN001
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _entries_to_payload(entries: list[ListingEntry]) -> list[dict]:
    return [
        {"url": entry.url, "name": entry.name,
         "date": entry.date.isoformat() if entry.date else None,
         "kind": entry.kind, "size": entry.size,
         "size_hint": entry.size_hint, "size_tolerance": entry.size_tolerance}
        for entry in entries
    ]


def _entries_from_payload(items) -> list[ListingEntry]:  # noqa: ANN001
    entries: list[ListingEntry] = []
    for item in items or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        kind = item.get("kind")
        if kind not in ("file", "dir"):
            kind = None
        raw_size = item.get("size")
        try:
            size = int(raw_size) if raw_size is not None else None
        except (TypeError, ValueError):
            size = None
        entries.append(ListingEntry(
            str(item["url"]),
            str(item.get("name") or ""),
            parse_listing_date(str(item.get("date") or "")),
            kind,
            size,
            _optional_int(item.get("size_hint")),
            _optional_int(item.get("size_tolerance")) or 0,
        ))
    return entries


def drop_unverified_sizes(entries: list[ListingEntry]) -> list[ListingEntry]:
    """Forget sizes that an older build may have derived from a rounded listing.

    Old builds read ``886 KB`` as 886 000 bytes, ``1.1 MB`` as 1 100 000 bytes and so on,
    which are always whole multiples of 1000. Exact byte counts are almost never
    multiples of 1000 (about one in a thousand), so dropping them only costs one
    more exact probe for that file. Sizes of 0 and 1000 are dropped as well (one probe).
    """
    result: list[ListingEntry] = []
    for entry in entries:
        if entry.size is not None and entry.size % 1000 == 0:
            entry = replace(entry, size=None)
        result.append(entry)
    return result


def normalize_cache_url(url: str) -> str:
    """Canonical cache key: no trailing slash, lowercase scheme/host."""
    parsed = urlparse((url or "").strip())
    if not parsed.scheme:
        return (url or "").strip().rstrip("/")
    path = parsed.path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}{query}"


@dataclass(frozen=True, slots=True)
class ScanSnapshot:
    start_url: str
    scanned_at: datetime
    complete: bool
    entries: tuple[ListingEntry, ...]


class ScanCache:
    """Stores the file list (URL, name, date) of a scan on disk."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)

    def path_for(self, start_url: str) -> Path:
        digest = hashlib.sha1(normalize_cache_url(start_url).encode("utf-8")).hexdigest()
        return self.directory / f"{digest}.json"

    def save(self, start_url: str, entries: list[ListingEntry],
             complete: bool = True, scanned_at: datetime | None = None) -> Path | None:
        """Write the file list. *scanned_at* keeps the original scan time when only
        sizes are being added, so the list's age is not reset by the size fetch."""
        canonical = normalize_cache_url(start_url)
        stamp = scanned_at or datetime.now()
        payload = {
            "version": CACHE_VERSION,
            "start_url": canonical,
            "scanned_at": stamp.isoformat(timespec="seconds"),
            "complete": bool(complete),
            "sizes_v": SIZES_VERSION,
            "files": _entries_to_payload(entries),
        }
        path = self.path_for(start_url)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            write_atomic(path, json.dumps(payload, ensure_ascii=False))
        except OSError:
            return None
        return path

    def load(self, start_url: str, max_age_hours: float = 0.0) -> ScanSnapshot | None:
        canonical = normalize_cache_url(start_url)
        path = self.path_for(canonical)
        if not path.exists():
            return None
        try:
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get("version") != CACHE_VERSION:
            return None
        if normalize_cache_url(str(payload.get("start_url") or "")) != canonical:
            return None

        entries = _entries_from_payload(payload.get("files"))
        if not entries:
            return None
        if payload.get("sizes_v") != SIZES_VERSION:
            entries = drop_unverified_sizes(entries)
        try:
            scanned_at = datetime.fromisoformat(str(payload.get("scanned_at")))
        except ValueError:
            scanned_at = datetime.fromtimestamp(path.stat().st_mtime)
        if max_age_hours and max_age_hours > 0:
            try:
                age = (datetime.now() - scanned_at).total_seconds() / 3600
            except TypeError:  # timestamp with a time zone from an older cache
                age = 0.0
            if age > max_age_hours:
                return None
        return ScanSnapshot(start_url, scanned_at, bool(payload.get("complete", True)),
                            tuple(entries))

    def age_hours(self, start_url: str) -> float | None:
        """Age of a cached scan in hours, or ``None`` when it cannot be read."""
        path = self.path_for(start_url)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            scanned_at = datetime.fromisoformat(str(payload.get("scanned_at")))
        except (OSError, ValueError, TypeError):
            return None
        return max(0.0, (datetime.now() - scanned_at).total_seconds() / 3600)

    def clear(self) -> int:
        """Delete every cached scan. Returns the number of files removed."""
        if not self.directory.exists():
            return 0
        removed = 0
        for path in self.directory.glob("*.json"):
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        return removed


@dataclass(frozen=True, slots=True)
class PageSnapshot:
    """Cached listing entries and HTTP validators for one folder URL."""

    url: str
    entries: tuple[ListingEntry, ...]
    etag: str = ""
    last_modified: str = ""
    fetched_at: datetime | None = None


class PageCache:
    """One JSON file per listing page, used for conditional re-scans.

    A crawl sends ``If-None-Match``/``If-Modified-Since`` using these validators.
    On ``304 Not Modified`` the cached entries are reused, so the site does not
    have to resend unchanged listing pages.
    """

    VERSION = PAGE_CACHE_VERSION

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._lock = threading.Lock()

    def path_for(self, url: str) -> Path:
        digest = hashlib.sha1(normalize_cache_url(url).encode("utf-8")).hexdigest()
        return self.directory / f"{digest}.json"

    def get(self, url: str) -> PageSnapshot | None:
        path = self.path_for(url)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get("version") != self.VERSION:
            return None
        canonical = normalize_cache_url(url)
        if normalize_cache_url(str(payload.get("url") or "")) != canonical:
            return None
        entries = _entries_from_payload(payload.get("entries"))
        if payload.get("sizes_v") != SIZES_VERSION:
            entries = drop_unverified_sizes(entries)
        try:
            fetched_at = datetime.fromisoformat(str(payload.get("fetched_at")))
        except (TypeError, ValueError):
            fetched_at = None
        return PageSnapshot(str(payload.get("url") or url), tuple(entries),
                            str(payload.get("etag") or ""),
                            str(payload.get("last_modified") or ""),
                            fetched_at)

    def put(self, url: str, entries: list[ListingEntry],
            etag: str = "", last_modified: str = "") -> None:
        payload = {
            "version": self.VERSION,
            "url": normalize_cache_url(url),
            "etag": etag or "",
            "last_modified": last_modified or "",
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
            "sizes_v": SIZES_VERSION,
            "entries": _entries_to_payload(entries),
        }
        with self._lock:
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                write_atomic(self.path_for(url), json.dumps(payload, ensure_ascii=False))
            except OSError:
                pass

    def clear(self) -> int:
        if not self.directory.exists():
            return 0
        removed = 0
        with self._lock:
            for path in self.directory.glob("*.json"):
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed


# -- remote sizes kept in the scan cache ------------------------------------ #
def carry_over_sizes(files: list[ListingEntry],
                     previous: list[ListingEntry]) -> list[ListingEntry]:
    """Copy sizes from an older scan onto *files* for unchanged entries.

    An entry keeps its old size only when the URL and the listing date both match;
    a changed date means the file may have changed, so its size is fetched again.
    Entries that already have a size are left alone.
    """
    old = {entry.url: entry for entry in previous if entry.size is not None}
    result: list[ListingEntry] = []
    for entry in files:
        if entry.size is None:
            known = old.get(entry.url)
            if known is not None and known.date == entry.date:
                entry = replace(entry, size=known.size)
        result.append(entry)
    return result


def with_sizes(files: list[ListingEntry], sizes: dict[str, int | None]) -> list[ListingEntry]:
    """*files* with *sizes* filled in where a size is known (``None`` values are ignored)."""
    result: list[ListingEntry] = []
    for entry in files:
        fetched = sizes.get(entry.url)
        if entry.size is None and fetched is not None:
            entry = replace(entry, size=fetched)
        result.append(entry)
    return result


class SizeCheckpoint:
    """Writes sizes into the scan cache as they arrive, so an interrupted size
    fetch resumes where it stopped on the next load.

    Call :meth:`add` with each ``{url: size}`` batch and :meth:`flush` at the end.
    """

    def __init__(self, cache: ScanCache, start_url: str, files: list[ListingEntry],
                 *, scanned_at: datetime | None = None, complete: bool = True,
                 every: int = 500, allow: Callable[[], bool] | None = None) -> None:
        self.cache = cache
        self.start_url = start_url
        self.files = files
        self.scanned_at = scanned_at
        self.complete = complete
        self.every = max(1, every)
        self.allow = allow  # e.g. "this scan is still the current one"
        self.sizes: dict[str, int] = {}
        self._unsaved = 0

    def add(self, batch: dict[str, int | None]) -> None:
        for url, size in batch.items():
            if size is not None:
                self.sizes[url] = size
                self._unsaved += 1
        if self._unsaved >= self.every:
            self.flush()

    def flush(self) -> bool:
        """Save the list with every size known so far. Returns ``False`` on a write error."""
        if not self._unsaved:
            return True
        if self.allow is not None and not self.allow():
            return True  # superseded: leave the cache to the newer scan
        self._unsaved = 0
        merged = with_sizes(self.files, self.sizes)
        return self.cache.save(self.start_url, merged, complete=self.complete,
                               scanned_at=self.scanned_at) is not None
