"""Files that exist locally but are no longer listed by the server.

Pure helpers used by the compare step and the GUI actions:

* :func:`scope_folders` gives the local folders of the scanned remote folders
  only; :func:`find_removed` lists the local files directly inside them that no
  remote file was matched to (never a local-only folder, never a sub-folder's
  files). Matching itself happens in the compare step (mapped path first, then
  name + size); this module only receives the matched paths.
* :func:`move_removed` moves files into ``<root>\\_removed\\<same path>``
  without ever overwriting anything.
* :func:`delete_removed` deletes files permanently. Callers must confirm first.
* :func:`write_report` writes the CSV audit file for a compare.

Nothing here deletes or moves a file on its own; the GUI calls these only
after the user confirmed the action.
"""

from __future__ import annotations

import csv
import os
import stat
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .config import PART_META_SUFFIX, PART_SUFFIX
from .util import fs_path

REMOVED_FOLDER = "_removed"
SIDECAR_PREFIX = ".rdownloader_"
IGNORED_NAMES = frozenset({"retroroms-cookies.txt"})
CONFIRM_SECOND_PROMPT_ABOVE = 50      # ask a second time when more files than this
_HIDDEN_OR_SYSTEM = 0x2 | 0x4         # FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM

REPORT_FIELDS = ("status", "remote_path", "remote_size", "local_path",
                 "local_size", "remote_date", "local_date")


@dataclass(frozen=True, slots=True)
class RemovedFile:
    """One local file that no remote file matched."""

    path: Path          # full local path
    relative: str       # posix path relative to the folder the scan started in
    size: int
    mtime: float

    @property
    def local_date(self) -> date:
        return date.fromtimestamp(self.mtime)


@dataclass(frozen=True, slots=True)
class FileOutcome:
    """Result of moving or deleting one removed file."""

    source: Path
    target: Path | None
    done: bool
    message: str


def path_key(path: Path | str) -> str:
    """Comparison key for a local path (case-folded on Windows)."""
    return os.path.normcase(os.path.abspath(str(path)))


def is_candidate_name(name: str) -> bool:
    """File-name rules: sidecars, partial downloads and cookies are never reported."""
    if not name or name.startswith("."):
        return False
    if name.startswith(SIDECAR_PREFIX):
        return False
    if name.endswith(PART_SUFFIX) or name.endswith(PART_META_SUFFIX):
        return False
    return name.casefold() not in IGNORED_NAMES


def _skip_directory(name: str) -> bool:
    return name.startswith(".") or name.casefold() == REMOVED_FOLDER.casefold()


def scope_folders(base_dir: Path, folder_parts: Iterable[Sequence[str]]) -> list[Path]:
    """Local folders that belong to the scanned remote folders, and no others.

    *folder_parts* holds, for every scanned remote file, the folder parts of its
    path relative to the scan base (an empty sequence for files directly in the
    base folder). The result is *base_dir* plus each ancestor folder of those
    files, so a folder such as ``_Extra`` or a nested ``FBNeo`` folder that no
    scanned remote folder maps to is never part of the scope. Nothing is
    returned when no remote file was scanned.
    """
    base = Path(base_dir)
    found: dict[tuple[str, ...], Path] = {}
    for parts in folder_parts:
        parts = tuple(parts)
        for depth in range(len(parts) + 1):
            key = parts[:depth]
            if key not in found:
                found[key] = base.joinpath(*key)
    return [found[key] for key in sorted(found)]


def find_removed(root: Path, folders: Iterable[Path], matched: Iterable[Path],
                 accept: Callable[[str], bool] | None = None) -> list[RemovedFile]:
    """Local files directly inside each of *folders* that are not in *matched*.

    *folders* are the local folders of the scanned remote folders (see
    :func:`scope_folders`). Each folder is listed on its own and never walked
    recursively: a local sub-folder that has no remote counterpart is not
    entered, so its files are never flagged. Folders named ``_removed`` and
    hidden folders are skipped.

    *root* is the folder the user compares with; ``RemovedFile.relative`` is
    measured from it so the GUI and the move action agree on paths. *accept*
    is the scan's extension filter (``Options.ext_allowed``); files it rejects
    are not reported. *matched* is every local path any remote file was
    matched to (also by name, in any scanned folder), so those are never
    reported.
    """
    root = Path(root)
    keys = {path_key(path) for path in matched}
    found: list[RemovedFile] = []
    seen: set[str] = set()
    for folder in folders:
        folder = Path(folder)
        folder_key = path_key(folder)
        if folder_key in seen or _skip_directory(folder.name):
            continue
        seen.add(folder_key)
        folder_fs = fs_path(folder)
        if not os.path.isdir(folder_fs):
            continue
        try:
            names = sorted(os.listdir(folder_fs))
        except OSError:
            continue
        for name in names:
            if not is_candidate_name(name):
                continue
            if accept is not None and not accept(name):
                continue
            path = folder / name
            if path_key(path) in keys:
                continue
            try:
                info = os.stat(fs_path(path))
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue  # sub-folders and special files are never flagged
            if getattr(info, "st_file_attributes", 0) & _HIDDEN_OR_SYSTEM:
                continue
            try:
                relative = path.relative_to(root).as_posix()
            except ValueError:
                relative = path.name
            found.append(RemovedFile(path, relative, info.st_size, info.st_mtime))
    found.sort(key=lambda item: item.relative.casefold())
    return found


def sample_paths(files: Sequence[RemovedFile], limit: int = 8) -> str:
    """Indented sample of relative paths for the confirmation dialogs."""
    lines = [f"  {item.relative}" for item in files[:limit]]
    if len(files) > limit:
        lines.append(f"  \u2026 and {len(files) - limit:,} more")
    return "\n".join(lines)


def totals(files: Sequence[RemovedFile]) -> tuple[int, int]:
    """(file count, total bytes) for the confirmation dialogs."""
    return len(files), sum(item.size for item in files)


def needs_second_confirmation(count: int) -> bool:
    """Deleting more than this many files asks for a second, explicit confirmation."""
    return count > CONFIRM_SECOND_PROMPT_ABOVE


def move_removed(files: Sequence[RemovedFile], root: Path,
                 log: Callable[[str], None] | None = None) -> list[FileOutcome]:
    """Move each file to ``root/_removed/<relative>``. Never overwrites."""
    destination_root = Path(root) / REMOVED_FOLDER
    outcomes: list[FileOutcome] = []
    for item in files:
        target = destination_root.joinpath(*item.relative.split("/"))
        outcome = _move_one(item.path, target)
        outcomes.append(outcome)
        if log is not None:
            log(outcome.message)
    return outcomes


def _move_one(source: Path, target: Path) -> FileOutcome:
    if os.path.lexists(fs_path(target)):
        return FileOutcome(source, target, False,
                           f"Not moved (target exists): {target}")
    try:
        os.makedirs(fs_path(target.parent), exist_ok=True)
        os.rename(fs_path(source), fs_path(target))
    except OSError as error:
        return FileOutcome(source, target, False,
                           f"Not moved: {source}: {error}")
    return FileOutcome(source, target, True, f"Moved to {target}: {source}")


def delete_removed(files: Sequence[RemovedFile],
                   log: Callable[[str], None] | None = None) -> list[FileOutcome]:
    """Delete each file permanently. Callers must have confirmed the action."""
    outcomes: list[FileOutcome] = []
    for item in files:
        try:
            os.remove(fs_path(item.path))
            outcome = FileOutcome(item.path, None, True, f"Deleted: {item.path}")
        except OSError as error:
            outcome = FileOutcome(item.path, None, False,
                                  f"Not deleted: {item.path}: {error}")
        outcomes.append(outcome)
        if log is not None:
            log(outcome.message)
    return outcomes


def write_report(path: Path, rows: Iterable[Sequence[object]]) -> int:
    """Write the compare audit CSV (UTF-8 with BOM so Excel reads it). Returns row count.

    Each row is a sequence in :data:`REPORT_FIELDS` order. ``None`` becomes an
    empty cell.
    """
    count = 0
    with open(fs_path(Path(path)), "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(REPORT_FIELDS)
        for row in rows:
            writer.writerow(["" if value is None else value for value in row])
            count += 1
    return count
