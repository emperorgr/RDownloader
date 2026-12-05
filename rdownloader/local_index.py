"""Persistent, incremental name index of a local compare folder.

The index maps layout-independent file names to their size and modification
time. It is cached as JSON per folder. On the next build the cached tree is
walked with one ``stat`` per folder: folders whose modification time is
unchanged are reused without listing them again, while only changed folders
are re-read with ``os.scandir``. This keeps a large network share (for example
a UNC path with tens of thousands of files) fast on every startup.

Cache layout (``<cache>/local_index/<digest>.json``)::

    {"version": 2, "complete": true, "root": "d:\\\\collection",
     "dirs": {"32x": {"mtime": 1795500000000000000,
                      "dirs": ["sub"], "files": {"aburner.7z": [10, 1795250000000000000]}}}}

Times are stored as integer nanoseconds, the folder's child directories are
kept so an unchanged folder does not need to be listed, and the whole table is
checkpointed atomically while a build runs. A missing, unreadable or
mismatched cache is ignored and rebuilt, never fatal. Version 1 caches are
still accepted and are upgraded on the next save.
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

CACHE_VERSION = 2
CACHE_SUBDIR = "local_index"
#: SMB servers can round directory times (or an old float cache can be a few
#: dozen nanoseconds off). Treat changes smaller than this as "unchanged".
MTIME_TOLERANCE_NS = 2_000_000  # 2 ms
#: Seconds between atomic cache checkpoints while a build re-reads folders.
CHECKPOINT_SECONDS = 5.0
_log = logging.getLogger("rdownloader")
_save_lock = threading.Lock()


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


def canonical_root(folder: Path | str) -> str:
    """Stable text for *folder*: separators, trailing slashes and case folded.

    The same share therefore maps to the same cache file whether the user
    typed ``//server/share``, ``\\\\server\\share\\`` or upper-case letters.
    """
    text = str(normalize_user_path(folder))
    if os.name == "nt":
        text = text.replace("/", "\\")
        text = os.path.normpath(text)
        return text.casefold()
    return os.path.normpath(text)


def _to_ns(value: int | float | None) -> int | None:
    """Convert a cached time to integer nanoseconds (``None`` stays unknown)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(round(value * 1_000_000_000))
    return None


def _mtime_matches(cached_ns: int | None, actual_ns: int | None) -> bool:
    if cached_ns is None or actual_ns is None:
        return False
    return abs(int(cached_ns) - int(actual_ns)) <= MTIME_TOLERANCE_NS


def index_cache_path(cache_root: Path, folder: Path) -> Path:
    """Cache file for *folder*, named by a digest of its canonical path."""
    digest = hashlib.sha1(canonical_root(folder).encode("utf-8")).hexdigest()[:24]
    return Path(cache_root) / CACHE_SUBDIR / f"{digest}.json"


def load_cache(path: Path, root: Path) -> dict | None:
    """Read the saved directory table, or ``None`` when unusable.

    Returns ``None`` for a missing file, malformed JSON, a different version,
    or a cache that was written for another root folder. Version 1 caches are
    converted to the current in-memory shape (integer nanoseconds plus child
    folder names derived from the stored keys).
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        _log.info("Local index cache %s is unreadable; rebuilding.", path)
        return None
    if not isinstance(data, dict) or data.get("version") not in (1, CACHE_VERSION):
        return None
    if canonical_root(data.get("root") or "") != canonical_root(root):
        return None
    dirs = data.get("dirs")
    if not isinstance(dirs, dict):
        return None
    clean: dict[str, dict] = {}
    for rel, entry in dirs.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("files"), dict):
            return None
        mtime = _to_ns(entry.get("mtime"))
        if entry.get("mtime") is not None and mtime is None:
            return None
        raw_dirs = entry.get("dirs")
        if raw_dirs is None:
            subdirs = None  # old format: derive from the keys below
        elif (isinstance(raw_dirs, list)
              and all(isinstance(name, str) for name in raw_dirs)):
            subdirs = list(raw_dirs)
        else:
            return None
        files = {}
        for name, pair in entry["files"].items():
            if (not isinstance(pair, list) or len(pair) != 2
                    or isinstance(pair[0], bool)
                    or not isinstance(pair[0], int)
                    or isinstance(pair[1], bool)
                    or not isinstance(pair[1], (int, float))):
                return None
            file_mtime = _to_ns(pair[1])
            if file_mtime is None:
                return None
            files[name] = (pair[0], file_mtime)
        clean[rel] = {"mtime": mtime, "dirs": subdirs, "files": files}

    if any(entry["dirs"] is None for entry in clean.values()):
        children: dict[str, list[str]] = {}
        for rel in clean:
            if not rel:
                continue
            parent, _, name = rel.rpartition("/")
            children.setdefault(parent, []).append(name)
        for rel, entry in clean.items():
            if entry["dirs"] is None:
                entry["dirs"] = children.get(rel, [])
    return clean


def save_cache(path: Path, root: Path, dirs: dict[str, dict],
               *, complete: bool = True) -> bool:
    """Write the directory table atomically. Returns ``False`` on failure."""
    payload = {
        "version": CACHE_VERSION,
        "complete": bool(complete),
        "root": canonical_root(root),
        "dirs": {rel: {"mtime": entry["mtime"],
                       "dirs": list(entry.get("dirs") or ()),
                       "files": {name: [size, mtime]
                                 for name, (size, mtime) in entry["files"].items()}}
                 for rel, entry in dirs.items()},
    }
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with _save_lock:
            write_atomic(Path(path), json.dumps(payload, separators=(",", ":")))
    except (OSError, TypeError, ValueError):
        return False
    return True


def refresh_directories(root: Path, cache_path: Path | None,
                        directories) -> dict[Path, dict[str, LocalStat]]:
    """Re-list only *directories* (below *root*) and update the saved table.

    This is the quick path after a download run: the folders that received
    files are listed again with one ``os.scandir`` each, nothing else on the
    share is touched. Returns the fresh listing per folder so the in-memory
    index can take it over. The saved table is updated atomically only when it
    exists and is readable; a missing table is left for the next full build.
    """
    root = normalize_user_path(root)
    root_key = os.path.normcase(os.path.normpath(str(root)))
    dirs = load_cache(Path(cache_path), root) if cache_path is not None else None
    changed = False
    listings: dict[Path, dict[str, LocalStat]] = {}
    for directory in directories:
        folder = Path(directory)
        folder_key = os.path.normcase(os.path.normpath(str(folder)))
        if folder_key != root_key and not folder_key.startswith(root_key + os.sep):
            continue
        rel = "" if folder_key == root_key else folder_key[len(root_key) + 1:].replace(
            os.sep, "/")
        try:
            dir_mtime = os.stat(fs_path(folder)).st_mtime_ns
            with os.scandir(fs_path(folder)) as scanner:
                entries = list(scanner)
        except OSError:
            continue
        files: dict[str, tuple[int, int]] = {}
        subdirs: list[str] = []
        listing: dict[str, LocalStat] = {}
        for entry in entries:
            try:
                if entry.is_dir():
                    subdirs.append(entry.name)
                    continue
                info = entry.stat()
            except OSError:
                continue
            files[entry.name] = (info.st_size, info.st_mtime_ns)
            listing[entry.name] = LocalStat(info.st_size, info.st_mtime_ns / 1_000_000_000)
        listings[folder] = listing
        if dirs is None:
            continue
        dirs[rel] = {"mtime": dir_mtime, "dirs": subdirs, "files": files}
        changed = True
        if rel:  # a new sub-folder must be visible to the parent's cached listing
            parent, _, name = rel.rpartition("/")
            parent_entry = dirs.get(parent)
            if parent_entry is not None and name not in (parent_entry.get("dirs") or []):
                parent_entry["dirs"] = list(parent_entry.get("dirs") or []) + [name]
    if dirs is not None and changed and cache_path is not None:
        save_cache(Path(cache_path), root, dirs, complete=True)
    return listings


def _restore_cache_bytes(path: Path, content: bytes | None) -> None:
    """Put back the pre-build cache after an explicit cancel, or remove a
    checkpoint created for a cache that did not exist before."""
    path = fs_path(Path(path))
    try:
        if content is None:
            path.unlink(missing_ok=True)
            return
        temporary = path.with_name(path.name + ".tmp")
        with _save_lock:
            with open(temporary, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
    except OSError:
        pass


def build_name_index(root: Path, cache_path: Path | None = None,
                     force: bool = False, progress: ProgressCallback | None = None,
                     cancel: CancelCheck | None = None,
                     checkpoint_seconds: float = CHECKPOINT_SECONDS
                     ) -> tuple[NameIndex, BuildStats]:
    """Index *root*, reusing cached folders whose modification time is unchanged.

    Folders are visited breadth first. An unchanged folder only costs one
    ``os.stat``: its files and child folders are taken from the cache without
    calling ``os.scandir``. Changed folders are listed again and their files
    re-stat'ed. The number of folders is not known up front: each folder that
    is read adds its sub-folders to the total, so ``progress`` reports
    ``(folders_done, folders_total, files_seen)`` with a total that grows as
    the tree is discovered, and the last call has
    ``folders_done == folders_total``.

    *cancel* is checked before each folder. When it returns true the build
    raises :class:`IndexCancelled` and the previous cache file is restored.

    With *force* the cache is ignored and every folder is listed again. The
    refreshed table is written back when *cache_path* is given. While the build
    runs, a partial table is checkpointed atomically every
    *checkpoint_seconds* so an interrupted build resumes instead of starting
    over.
    """
    root = normalize_user_path(root)
    stats = BuildStats()
    cached: dict[str, dict] = {}
    cache_file = Path(cache_path) if cache_path is not None else None
    previous_bytes: bytes | None = None
    if cache_file is not None:
        if not force:
            loaded = load_cache(cache_file, root)
            if loaded is not None:
                cached = loaded
                stats.loaded_from_cache = True
            elif cache_file.exists():
                stats.cache_corrupt = True
        if cache_file.exists():
            try:
                previous_bytes = cache_file.read_bytes()
            except OSError:
                previous_bytes = None

    index = NameIndex()
    dirs: dict[str, dict] = {}
    base = fs_path(root)

    def on_error(error: OSError) -> None:
        path = Path(getattr(error, "filename", root) or root)
        index.errors.append((path, error))

    folders_done = 0
    folders_total = 1
    files_seen = 0
    dirty = False
    last_checkpoint = time.monotonic()

    def report() -> None:
        if progress is not None:
            progress(folders_done, folders_total, files_seen)

    def checkpoint() -> None:
        nonlocal last_checkpoint
        if cache_file is not None and dirs:
            save_cache(cache_file, root, dirs, complete=False)
        last_checkpoint = time.monotonic()

    # (relative folder with '/' separators, filesystem path)
    pending: deque[tuple[str, str]] = deque([("", str(base))])
    report()
    try:
        while pending:
            if cancel is not None and cancel():
                raise IndexCancelled()
            rel, dirpath = pending.popleft()
            try:
                dir_mtime: int | None = os.stat(dirpath).st_mtime_ns
            except OSError as error:
                on_error(error)
                folders_done += 1
                report()
                continue

            previous = cached.get(rel)
            if (not force and previous is not None
                    and _mtime_matches(previous["mtime"], dir_mtime)):
                # Folder metadata is unchanged: trust the cached listing and
                # do not list its entries at all.
                stats.reused += 1
                files = previous["files"]
                for name, (size, mtime_ns) in files.items():
                    mtime = (mtime_ns or 0) / 1_000_000_000
                    index.add_file(Path(dirpath) / name, LocalStat(size, mtime))
                subdir_names = list(previous["dirs"])
            else:
                try:
                    with os.scandir(dirpath) as scanner:
                        entries = list(scanner)
                except OSError as error:
                    on_error(error)
                    folders_done += 1
                    report()
                    continue

                subdirs = []
                file_entries = []
                for entry in entries:
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False
                    if is_dir:
                        subdirs.append(entry)
                    else:
                        file_entries.append(entry)

                stats.rescanned += 1
                files = {}
                for entry in file_entries:
                    try:
                        info = entry.stat()
                    except OSError as error:
                        index.errors.append((Path(dirpath) / entry.name, error))
                        continue
                    files[entry.name] = (info.st_size, info.st_mtime_ns)
                    index.add_file(Path(dirpath) / entry.name,
                                   LocalStat(info.st_size, info.st_mtime_ns / 1_000_000_000))
                subdir_names = [entry.name for entry in subdirs]
                dirty = True

            stats.directories += 1
            dirs[rel] = {"mtime": dir_mtime, "dirs": subdir_names, "files": files}
            files_seen += len(files)
            folders_done += 1

            for name in subdir_names:
                child = os.path.join(dirpath, name)
                try:
                    if os.path.islink(child):
                        continue  # os.walk does not descend into linked folders either
                except OSError:
                    pass
                pending.append((f"{rel}/{name}" if rel else name, child))
                folders_total += 1

            if (dirty and checkpoint_seconds is not None
                    and time.monotonic() - last_checkpoint >= checkpoint_seconds):
                checkpoint()
            report()

        stats.files = files_seen
        if cancel is not None and cancel():
            raise IndexCancelled()
        if cache_file is not None and dirs:
            save_cache(cache_file, root, dirs, complete=True)
        return index, stats
    except IndexCancelled:
        if cache_file is not None:
            _restore_cache_bytes(cache_file, previous_bytes)
        raise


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
        self._last_outcome: IndexOutcome | None = None

    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def last_outcome(self) -> IndexOutcome | None:
        """Outcome of the most recently finished build (any root)."""
        with self._lock:
            return self._last_outcome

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
                self._last_outcome = outcome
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
    if not isinstance(data, dict) or data.get("version") not in (1, CACHE_VERSION):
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
        if summary is None:
            return f"Index: building {percent}%\u2026"
        now = time.time() if now is None else now
        details = f"{summary.files:,} files"
        if summary.saved_at is not None:
            details += f" \u00b7 updated {format_age(now - summary.saved_at)}"
        return f"Index: {details} \u00b7 refreshing {percent}%\u2026"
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
