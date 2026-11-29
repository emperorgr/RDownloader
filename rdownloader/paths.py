"""Portable-first locations for state and cache files.

A portable copy keeps everything next to the executable. When that folder is
read-only (for example an installed copy under ``Program Files``), state and
cache move to ``%APPDATA%\\RDownloader`` instead. Create ``portable.txt`` next
to the executable to force portable mode.
"""

from __future__ import annotations

import os
from pathlib import Path

from .config import APP_NAME
from .util import app_dir

PROBE_NAME = ".rdownloader-write-test"
PORTABLE_MARKER = "portable.txt"


def is_writable(folder: Path) -> bool:
    """Whether *folder* can hold files (creates it when necessary)."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / PROBE_NAME
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def choose_state_dir(base: Path, appdata: Path, portable: bool = False) -> Path:
    """Pick the portable folder when possible, otherwise *appdata*."""
    if portable or is_writable(base):
        return base
    try:
        appdata.mkdir(parents=True, exist_ok=True)
    except OSError:
        return base
    return appdata if is_writable(appdata) else base


def appdata_dir() -> Path:
    root = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    parent = Path(root) if root else Path.home() / ".local" / "share"
    return parent / APP_NAME


def state_dir() -> Path:
    base = app_dir()
    return choose_state_dir(base, appdata_dir(),
                            portable=(base / PORTABLE_MARKER).exists())


def cache_dir() -> Path:
    return state_dir() / "cache"
