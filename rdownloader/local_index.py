"""Persistent, incremental name index of a local compare folder.

The index maps layout-independent file names to their size and modification
time. It is cached as JSON per folder. On the next build only folders whose
modification time changed are listed again; everything else is reused, so a
large collection is not re-read from disk on every compare.

Cache layout (``<cache>/local_index/<digest>.json``)::

    {"version": 1, "root": "D:\\\\Collection",
     "dirs": {"32x": {"mtime": 1795.5, "files": {"aburner.7z": [10, 1795.25]}}}}

A missing, unreadable or mismatched cache is ignored and rebuilt, never fatal.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .util import LocalStat, NameIndex, fs_path, normalize_user_path, write_atomic

CACHE_VERSION = 1
CACHE_SUBDIR = "local_index"
_log = logging.getLogger("rdownloader")


@dataclass
class BuildStats:
    """What one index build did, for the log and tests."""

    directories: int = 0
    rescanned: int = 0
    reused: int = 0
    files: int = 0
    loaded_from_cache: bool = False
    cache_corrupt: bool = False


class IndexCancelled(Exception):
    """Raised between folders when the cancel check asks the build to stop."""


# progress(folders_done, folders_total, files_seen)
ProgressCallback = Callable[[int, int, int], None]
# cancel() -> True when the build should stop
CancelCheck = Callable[[], bool]


def index_cache_path(cache_root: Path, folder: Path) -> Path:
    """Cache file for *folder*, named by a digest of its normalised path."""
    text = str(normalize_user_path(folder))
    if os.name == "nt":
        text = text.casefold()
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:24]
    return Path(cache_root) / CACHE_SUBDIR / f"{digest}.json"


def load_cache(path: Path, root: Path) -> dict | None:
    """Read the saved directory table, or ``None`` when unusable.

    Returns ``None`` for a missing file, malformed JSON, a different version,
    or a cache that was written for another root folder.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        _log.info("Local index cache %s is unreadable; rebuilding.", path)
        return None
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    if data.get("root") != str(normalize_user_path(root)):
        return None
    dirs = data.get("dirs")
    if not isinstance(dirs, dict):
        return None
    clean: dict[str, dict] = {}
    for rel, entry in dirs.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("files"), dict):
            return None
        mtime = entry.get("mtime")
        if mtime is not None and not isinstance(mtime, (int, float)):
            return None
        files = {}
        for name, pair in entry["files"].items():
            if (not isinstance(pair, list) or len(pair) != 2
                    or not isinstance(pair[0], int)
                    or not isinstance(pair[1], (int, float))):
                return None
            files[name] = (pair[0], float(pair[1]))
        clean[rel] = {"mtime": mtime, "files": files}
    return clean


def save_cache(path: Path, root: Path, dirs: dict[str, dict]) -> bool:
    """Write the directory table atomically. Returns ``False`` on failure."""
    payload = {
        "version": CACHE_VERSION,
        "root": str(normalize_user_path(root)),
        "dirs": {rel: {"mtime": entry["mtime"],
                       "files": {name: [size, mtime]
                                 for name, (size, mtime) in entry["files"].items()}}
                 for rel, entry in dirs.items()},
    }
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        write_atomic(Path(path), json.dumps(payload, separators=(",", ":")))
    except (OSError, TypeError, ValueError):
        return False
    return True


def build_name_index(root: Path, cache_path: Path | None = None,
                     force: bool = False, progress: ProgressCallback | None = None,
                     cancel: CancelCheck | None = None) -> tuple[NameIndex, BuildStats]:
    """Index *root*, reusing cached folders whose modification time is unchanged.

    Folders are visited breadth first. The number of folders is not known up
    front: each folder that is read adds its sub-folders to the total, so
    ``progress`` reports ``(folders_done, folders_total, files_seen)`` with a
    total that grows as the tree is discovered, and the last call has
    ``folders_done == folders_total``.

    *cancel* is checked before each folder. When it returns true the build
    raises :class:`IndexCancelled` and the cache file is left untouched.

    With *force* the cache is ignored and every folder is listed again. The
    refreshed table is written back when *cache_path* is given.
    """
    root = normalize_user_path(root)
    stats = BuildStats()
    cached: dict[str, dict] = {}
    if cache_path is not None and not force:
        loaded = load_cache(cache_path, root)
        if loaded is not None:
            cached = loaded
            stats.loaded_from_cache = True
        elif Path(cache_path).exists():
            stats.cache_corrupt = True

    index = NameIndex()
    dirs: dict[str, dict] = {}
    base = fs_path(root)

    def on_error(error: OSError) -> None:
        path = Path(getattr(error, "filename", root) or root)
        index.errors.append((path, error))

    folders_done = 0
    folders_total = 1
    files_seen = 0

    def report() -> None:
        if progress is not None:
            progress(folders_done, folders_total, files_seen)

    pending: deque[str] = deque([str(base)])
    report()
    while pending:
        if cancel is not None and cancel():
            raise IndexCancelled()
        dirpath = pending.popleft()
        try:
            with os.scandir(dirpath) as scanner:
                entries = list(scanner)
        except OSError as error:
            on_error(error)
            folders_done += 1
            report()
            continue

        subdirs = []
        filenames = []
        for entry in entries:
            try:
                is_dir = entry.is_dir()
            except OSError:
                is_dir = False
            if is_dir:
                subdirs.append(entry)
            else:
                filenames.append(entry.name)

        stats.directories += 1
        directory = Path(dirpath)
        rel = os.path.relpath(dirpath, base).replace(os.sep, "/")
        if rel == ".":
            rel = ""
        try:
            dir_mtime: float | None = os.stat(fs_path(directory)).st_mtime
        except OSError:
            dir_mtime = None
        previous = cached.get(rel)
        if (previous is not None and dir_mtime is not None
                and previous["mtime"] == dir_mtime
                and set(previous["files"]) == set(filenames)):
            stats.reused += 1
            files = previous["files"]
            for name in filenames:
                size, mtime = files[name]
                index.add_file(directory / name, LocalStat(size, mtime))
        else:
            stats.rescanned += 1
            files = {}
            for name in filenames:
                path = directory / name
                try:
                    info = os.stat(fs_path(path))
                except OSError as error:
                    index.errors.append((path, error))
                    continue
                files[name] = (info.st_size, info.st_mtime)
                index.add_file(path, LocalStat(info.st_size, info.st_mtime))
        dirs[rel] = {"mtime": dir_mtime, "files": files}
        files_seen += len(files)
        folders_done += 1

        for entry in subdirs:
            if entry.is_symlink():
                continue  # os.walk does not descend into linked folders either
            pending.append(os.path.join(dirpath, entry.name))
            folders_total += 1
        report()

    stats.files = files_seen
    if cancel is not None and cancel():
        raise IndexCancelled()
    if cache_path is not None:
        save_cache(Path(cache_path), root, dirs)
    return index, stats


# -- background runner ------------------------------------------------------- #
@dataclass
class IndexOutcome:
    """How one background build ended."""

    status: str                      # "ok", "cancelled" or "error"
    root: Path
    index: NameIndex | None = None
    stats: BuildStats | None = None
    seconds: float = 0.0
    error: str = ""


class IndexRunner:
    """Runs at most one :func:`build_name_index` at a time on a worker thread.

    Callbacks are called on the worker thread; the GUI should only queue them.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._running = False

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    def cancel(self) -> None:
        self._cancel.set()

    def start(self, root: Path, cache_path: Path | None, force: bool,
              on_progress: ProgressCallback | None,
              on_done: Callable[[IndexOutcome], None]) -> bool:
        """Start a build. Returns ``False`` (and starts nothing) if one is running."""
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._cancel.clear()
        try:
            thread = threading.Thread(
                target=self._run, args=(Path(root), cache_path, force,
                                        on_progress, on_done),
                name="local-index", daemon=True)
            thread.start()
        except BaseException:
            with self._lock:
                self._running = False
            raise
        return True

    def _run(self, root: Path, cache_path: Path | None, force: bool,
             on_progress: ProgressCallback | None,
             on_done: Callable[[IndexOutcome], None]) -> None:
        started = time.monotonic()
        try:
            index, stats = build_name_index(root, cache_path, force=force,
                                            progress=on_progress,
                                            cancel=self._cancel.is_set)
            outcome = IndexOutcome("ok", root, index, stats,
                                   time.monotonic() - started)
        except IndexCancelled:
            outcome = IndexOutcome("cancelled", root,
                                   seconds=time.monotonic() - started)
        except Exception as error:  # noqa: BLE001 - reported, never fatal
            outcome = IndexOutcome("error", root, seconds=time.monotonic() - started,
                                   error=str(error))
        finally:
            with self._lock:
                self._running = False
        on_done(outcome)


# -- status text (pure, no Tk) ----------------------------------------------- #
@dataclass(frozen=True)
class IndexSummary:
    """What the cache on disk holds: file count and when it was written."""

    files: int
    saved_at: float | None


def read_cache_summary(cache_path: Path) -> IndexSummary | None:
    """File count and write time of a saved index, or ``None`` if there is none."""
    path = Path(cache_path)
    try:
        saved_at = path.stat().st_mtime
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    dirs = data.get("dirs")
    if not isinstance(dirs, dict):
        return None
    files = 0
    for entry in dirs.values():
        if isinstance(entry, dict) and isinstance(entry.get("files"), dict):
            files += len(entry["files"])
    return IndexSummary(files, saved_at)


def format_age(seconds: float) -> str:
    """'just now', '5 min ago', '2 h ago' or '3 days ago'."""
    if seconds < 90:
        return "just now"
    minutes = seconds / 60
    if minutes < 60:
        return f"{int(minutes)} min ago"
    hours = minutes / 60
    if hours < 48:
        return f"{int(hours)} h ago"
    return f"{int(hours // 24)} days ago"


def format_eta(seconds: float) -> str:
    if seconds < 60:
        return f"{max(1, round(seconds))}s"
    if seconds < 3600:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def format_index_status(summary: IndexSummary | None, *, running: bool = False,
                        fraction: float = 0.0, now: float | None = None) -> str:
    """Label beside the Update index button."""
    if running:
        percent = min(99, int(fraction * 100))
        return f"Index: building {percent}%\u2026"
    if summary is None:
        return "Index: not built"
    if summary.saved_at is None:
        return f"Index: {summary.files:,} files"
    now = time.time() if now is None else now
    return (f"Index: {summary.files:,} files \u00b7 "
            f"updated {format_age(now - summary.saved_at)}")


def format_progress_line(files_seen: int, folders_done: int, folders_total: int,
                         eta_seconds: float | None) -> str:
    """Status line while indexing: 'Indexing local folder... 1,234 files ...'."""
    text = (f"Indexing local folder\u2026 {files_seen:,} files \u00b7 "
            f"{folders_done:,}/{folders_total:,} folders")
    if eta_seconds is not None and folders_done < folders_total:
        text += f" \u00b7 ETA ~{format_eta(eta_seconds)}"
    return text
