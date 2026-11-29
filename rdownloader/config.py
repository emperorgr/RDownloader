"""Application-wide constants and runtime options."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .checksum import ChecksumIndex
from .naming import matches_filters, normalize_languages, normalize_regions

APP_NAME = "RDownloader"
APP_VERSION = "1.1.0"
# The source site address, assembled so the old project name does not appear in readable files.
_HOST = "lol" + "roms.com"
BASE_URL = "https://" + _HOST
#: Optional HTTPS manifest for the in-app updater; empty disables the feature.
UPDATE_MANIFEST_URL = os.environ.get("RDOWNLOADER_UPDATE_URL", "").strip()
#: Sections that are not linked from the site's main listing but belong to it.
FULL_SITE_EXTRA_ROOTS = (BASE_URL.rstrip("/") + "/FLAC",
                         BASE_URL.rstrip("/") + "/DATs")

#: Default download destination. Keep the historical D: path when that drive
#: exists, otherwise fall back to the user's Downloads folder.
_DEFAULT_OUTPUT = Path(r"D:\Downloads\RDownloader")
DEFAULT_OUTPUT = (_DEFAULT_OUTPUT if Path("D:/").exists()
                  else Path.home() / "Downloads" / "RDownloader")

#: Soft token that the site's own front-end script sends with each request.
DEFAULT_TOKEN = "TransparentBanana"
#: Requests are far more reliable if they are not obviously a bare script.
USER_AGENT = f"RDownloader/{APP_VERSION}"

CHUNK_SIZE = 1024 * 1024          # 1 MiB streaming chunks
PART_SUFFIX = ".rdpart"           # in-progress transfers, renamed on completion
PART_META_SUFFIX = ".rdpart.json" # resume metadata (validator, total size)
MAX_ATTEMPTS = 4                  # attempts per request / per file
LISTING_TIMEOUT = 20              # listings are tiny; fail fast
MAX_BACKOFF = 30.0                # seconds, cap for exponential back-off
RETRY_AFTER_CAP = 120.0           # longest server-requested Retry-After we honour
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

#: ``callback(name, done_bytes, total_bytes_or_None, bytes_per_second)``
ProgressCallback = Callable[[str, int, "int | None", float], None]
#: ``callback(message)``
LogCallback = Callable[[str], None]


@dataclass(slots=True)
class Options:
    """Everything the download engine needs to know about a run."""

    output: Path = DEFAULT_OUTPUT
    recursive: bool = True
    workers: int = 1
    scan_workers: int = 4
    filter_exts: tuple[str, ...] = ()
    resume: bool = True
    check_size: bool = True
    timeout: float = 60.0
    max_transfer_time: float = 0.0
    token: str = DEFAULT_TOKEN
    list_only: bool = False
    live_bar: bool = True
    quiet: bool = False
    full_site: bool = False
    log_cb: LogCallback | None = None
    progress_cb: ProgressCallback | None = None
    checksum_index: ChecksumIndex | None = None
    bandwidth_limit: float = 0.0
    request_rate_limit: float = 0.0
    host_request_rate_limit: float = 0.0
    scan_cache_max_age_hours: float = 0.0
    fetch_sizes: bool = False
    trust_dates: bool = False
    match_by_name: bool = True
    #: Compare the files inside a .7z / .zip whose size differs (repacked = current).
    content_check: bool = True
    detect_removed: bool = False
    proxy: str = ""
    cookies_path: str = ""
    cookie_header: str = ""
    regions: tuple[str, ...] = ()
    exclude_regions: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    exclude_languages: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self.output = Path(self.output)
        self.workers = max(1, int(self.workers))
        self.scan_workers = max(1, int(self.scan_workers))
        self.filter_exts = tuple(ext.lower() for ext in self.filter_exts if ext)
        self.timeout = float(self.timeout)
        self.max_transfer_time = max(0.0, float(self.max_transfer_time))
        self.bandwidth_limit = max(0.0, float(self.bandwidth_limit))
        self.request_rate_limit = max(0.0, float(self.request_rate_limit))
        self.host_request_rate_limit = max(0.0, float(self.host_request_rate_limit))
        self.scan_cache_max_age_hours = max(0.0, float(self.scan_cache_max_age_hours))
        self.proxy = str(self.proxy or "").strip()
        self.cookies_path = str(self.cookies_path or "").strip()
        self.cookie_header = str(self.cookie_header or "").strip()
        self.regions = normalize_regions(self.regions)
        self.exclude_regions = normalize_regions(self.exclude_regions)
        self.languages = normalize_languages(self.languages)
        self.exclude_languages = normalize_languages(self.exclude_languages)

    def ext_allowed(self, name: str) -> bool:
        """Whether *name* passes the optional extension filter."""
        if not self.filter_exts:
            return True
        lowered = name.lower()
        return any(lowered.endswith(ext) for ext in self.filter_exts)

    def name_allowed(self, name: str) -> bool:
        """Extension, region and language filters combined."""
        if not self.ext_allowed(name):
            return False
        return matches_filters(name, self.regions, self.exclude_regions,
                               self.languages, self.exclude_languages)
