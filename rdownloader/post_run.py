"""Post-download refresh: re-read what a run wrote and decide each row again.

The download worker only knows what it was told. After a run the files on disk
are the truth, so every file of the run is stat'ed at its target and compared
with the remote size with the normal rules. A file the client reported as
finished must match the expected size; otherwise it is reported as incomplete
and stays a Retry candidate.
"""

from __future__ import annotations

import os
import stat as stat_module
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .local_index import refresh_directories
from .util import LocalStat, compare_stat, fs_path, normalize_user_path, path_key


@dataclass(frozen=True)
class RunFile:
    """One file of a finished run, as the GUI knows it before the refresh."""

    url: str
    target: Path | None
    remote_size: int | None
    remote_date: date | None
    previous_status: str          # New or Update, as shown before the run
    reported_ok: bool             # the client reported downloaded/resumed/complete/skipped
    #: Where the row's mapping says the file belongs. When *target* (the place
    #: actually written) differs, the row is Incomplete with "Wrong location".
    expected: Path | None = None


@dataclass(frozen=True)
class RunRow:
    """The refreshed state of one file."""

    url: str
    status: str                   # New / Update / Current
    local_path: Path | None
    local_size: int | None
    local_date: date | None
    incomplete: bool = False
    reason: str = ""


@dataclass
class RefreshResult:
    rows: dict[str, RunRow] = field(default_factory=dict)
    listings: dict[Path, dict[str, LocalStat]] = field(default_factory=dict)


def stat_local_file(path: Path) -> LocalStat | None:
    """Size and mtime of a regular file, or ``None`` when it is missing."""
    try:
        info = os.stat(fs_path(Path(path)))
    except OSError:
        return None
    if not stat_module.S_ISREG(info.st_mode):
        return None
    return LocalStat(info.st_size, info.st_mtime)


def refresh_run_files(files: list[RunFile], *, compare_root: Path | None,
                      cache_path: Path | None = None) -> RefreshResult:
    """Stat every run target, compare it again and refresh the saved index.

    Only the folders that received files are listed again (see
    :func:`local_index.refresh_directories`). Callers must run this off the
    GUI thread.
    """
    result = RefreshResult()
    folders: set[Path] = set()
    for item in files:
        if item.target is None:
            result.rows[item.url] = RunRow(
                item.url, item.previous_status, None, None, None,
                incomplete=item.reported_ok,
                reason="no local path" if item.reported_ok else "")
            continue
        local = stat_local_file(item.target)
        status, local_date, local_size = compare_stat(
            item.remote_date, item.remote_size, local)
        incomplete = False
        reason = ""
        if (item.reported_ok and item.expected is not None
                and path_key(item.target) != path_key(item.expected)):
            incomplete = True
            reason = (f"Wrong location: written to {item.target}, "
                      f"expected {item.expected}")
        elif item.reported_ok and item.remote_size is not None:
            if local is None:
                incomplete, reason = True, "file not found at its target"
            elif local.size != item.remote_size:
                incomplete = True
                reason = (f"{local.size:,} bytes on disk, expected "
                          f"{item.remote_size:,}")
        if incomplete:
            status = item.previous_status  # an incomplete file is never Current
        result.rows[item.url] = RunRow(item.url, status, item.target, local_size,
                                       local_date, incomplete, reason)
        folders.add(Path(item.target).parent)

    if compare_root is not None and folders:
        result.listings = refresh_directories(
            normalize_user_path(compare_root), cache_path, sorted(folders))
    return result
