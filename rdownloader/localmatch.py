"""One resolver for mapping a remote file onto a local file.

Every compare path (whole scan, folder-scoped compare, post-scan compare,
Removed-file detection and the GUI summaries) goes through
:func:`resolve_local_file`, so the same input always yields the same status.

Resolution order:

1. ``mapped`` - the file at its mirrored relative path under the compare root
   (the folder name is part of the path, e.g. ``<root>/coleco/name.7z``).
2. ``mapped-stripped`` - only for a folder-scoped compare: the path with the
   scope folder removed (``<root>/name.7z``), for the case where the compare
   root *is* the remote folder itself.
3. ``by-name`` - a file with the same name anywhere under the compare root.
   Only *eligible* candidates count: a local file whose folder belongs to a
   scanned remote folder other than the remote file's own folder (for example
   ``nes\\x.7z`` for a remote ``spectrum/x.7z``) is never a candidate, because
   it is the counterpart of another remote file. Among the eligible ones,
   candidates are chosen in this order: same size (when the remote size is
   known); same parent folder name as the remote file; the only candidate.
   Several candidates that cannot be told apart are ``ambiguous``.

A same-name file whose size differs is an ``Update`` candidate, never ``New``.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from .client import legacy_layout_path
from .util import (LocalFileIndex, LocalStat, NameIndex, NameMatch,
                   display_path_for, folder_key_parts, is_foreign_folder,
                   remote_folder_key)

HOW_MAPPED = "mapped"
HOW_STRIPPED = "mapped-stripped"
HOW_BY_NAME = "by-name"


@dataclass(frozen=True, slots=True)
class LocalResolution:
    path: Path | None
    stat: LocalStat | None
    how: str | None
    ambiguous: bool = False
    # Same-name files that could not be told apart; they must never be
    # reported as Removed, so callers keep them in the matched set.
    candidates: tuple[Path, ...] = ()

    @property
    def found(self) -> bool:
        return self.stat is not None


_NOT_FOUND = LocalResolution(None, None, None)


def _name_of(remote_url: str) -> str:
    return os.path.basename(unquote(urlparse(remote_url).path))


def _parent_name(parts: list[str]) -> str | None:
    return parts[-2].casefold() if len(parts) >= 2 else None


def _pick(pool: list[NameMatch], parent: str | None) -> NameMatch | None | str:
    """Return the single candidate, a folder-name winner, or ``"ambiguous"``."""
    if len(pool) == 1:
        return pool[0]
    if parent is not None:
        same_folder = [item for item in pool
                       if item.path.parent.name.casefold() == parent]
        if len(same_folder) == 1:
            return same_folder[0]
    return "ambiguous"


def resolve_local_file(remote_url: str, base_url: str, compare_root: Path,
                       remote_size: int | None, *,
                       index: LocalFileIndex,
                       name_index: (NameIndex | Callable[[], NameIndex]
                                    | None) = None,
                       scope_prefix: str | None = None,
                       mapped: Path | None = None,
                       legacy_root: Path | None = None,
                       lock: threading.Lock | None = None,
                       scanned_folders: frozenset[str] | None = None,
                       ) -> LocalResolution:
    """Find the local file for *remote_url* under *compare_root*.

    *mapped* overrides the mirrored path (output-folder mode maps through the
    site's top folder). *scope_prefix* is the remote folder name the compare
    was scoped to (``"coleco"``). *legacy_root* enables the old
    ``<output>/<strip_root>/`` layout lookup. *lock* serialises access to a
    shared *index* when called from worker threads. *scanned_folders* is
    :func:`util.scanned_folder_keys` for the whole scan; name matches inside a
    folder of another scanned remote folder are refused.
    """
    parts = display_path_for(remote_url, base_url).split("/")
    root = Path(compare_root)
    guard = lock if lock is not None else _NullLock()
    own_folder = remote_folder_key(remote_url, base_url)

    def stat_of(path: Path) -> LocalStat | None:
        with guard:
            found = index.stat(path)
            if found is None and legacy_root is not None:
                legacy = legacy_layout_path(remote_url, path, legacy_root)
                if legacy is not None:
                    found = index.stat(legacy)
            return found

    # (a) mirrored path, folder name included.
    primary = mapped if mapped is not None else root.joinpath(*parts)
    stat = stat_of(primary)
    if stat is not None:
        return LocalResolution(primary, stat, HOW_MAPPED)

    # (b) folder-scoped compare whose root is the scope folder itself.
    if scope_prefix:
        relative = "/".join(parts)
        prefix = scope_prefix.rstrip("/")
        if prefix and relative.startswith(prefix + "/"):
            stripped_parts = relative[len(prefix) + 1:].split("/")
            stripped = root.joinpath(*stripped_parts)
            stat = stat_of(stripped)
            if stat is not None:
                return LocalResolution(stripped, stat, HOW_STRIPPED)

    # (c) same name anywhere under the compare root.
    if name_index is None:
        return _NOT_FOUND
    if not isinstance(name_index, NameIndex):
        name_index = name_index()  # lazy: built only when a name lookup is needed
    name = _name_of(remote_url)
    with guard:
        candidates = name_index.candidates(name)
    # A file in another scanned remote folder is that folder's counterpart,
    # never a stand-in for this one (cross-platform folders such as nes/spectrum).
    candidates = [item for item in candidates
                  if not is_foreign_folder(
                      folder_key_parts(item.path.parent, root), own_folder,
                      scanned_folders)]
    if not candidates:
        return _NOT_FOUND
    parent = _parent_name(parts)

    if remote_size is not None:
        same_size = [item for item in candidates if item.stat.size == remote_size]
        if same_size:
            chosen = _pick(same_size, parent)
            if isinstance(chosen, NameMatch):
                return LocalResolution(chosen.path, chosen.stat, HOW_BY_NAME)
            return _ambiguous(same_size)

    chosen = _pick(candidates, parent)
    if isinstance(chosen, NameMatch):
        return LocalResolution(chosen.path, chosen.stat, HOW_BY_NAME)
    return _ambiguous(candidates)


def _ambiguous(pool: list[NameMatch]) -> LocalResolution:
    return LocalResolution(None, None, None, ambiguous=True,
                           candidates=tuple(item.path for item in pool))


class _NullLock:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> None:
        return None


@dataclass(frozen=True, slots=True)
class MatchSummary:
    mapped: int
    by_name: int
    ambiguous: int
    not_found: int

    def line(self) -> str:
        return (f"Matched: {self.mapped:,} at mapped path, "
                f"{self.by_name:,} by name in other folders, "
                f"{self.ambiguous:,} ambiguous, {self.not_found:,} not found")


def summarize(resolutions: Iterable[LocalResolution]) -> MatchSummary:
    mapped = by_name = ambiguous = not_found = 0
    for item in resolutions:
        if item.how in (HOW_MAPPED, HOW_STRIPPED):
            mapped += 1
        elif item.how == HOW_BY_NAME:
            by_name += 1
        elif item.ambiguous:
            ambiguous += 1
        else:
            not_found += 1
    return MatchSummary(mapped, by_name, ambiguous, not_found)
