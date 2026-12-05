"""Read-only helper for a nested duplicate of the URL base folder.

Only the suspected folder (for example ``<Output>/FBNeo``) is inspected; the
rest of the share is never scanned. Moving is opt-in, never overwrites, and
never deletes a file.
"""

from __future__ import annotations

import os
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .util import fs_path


@dataclass(slots=True)
class DuplicateScan:
    folder: Path
    files: int = 0
    size: int = 0
    per_folder: dict[str, tuple[int, int]] = field(default_factory=dict)


@dataclass(slots=True)
class DuplicateMove:
    moved: int = 0
    skipped: int = 0
    moved_bytes: int = 0
    errors: list[tuple[Path, str]] = field(default_factory=list)


def find_nested_folder(output: Path, base_name: str) -> Path | None:
    """``<output>/<base_name>`` when it is a directory, else ``None``."""
    name = (base_name or "").strip()
    if not name:
        return None
    candidate = Path(output) / name
    return candidate if fs_path(candidate).is_dir() else None


def scan_folder(folder: Path) -> DuplicateScan:
    """Count files/bytes below *folder*, grouped by its immediate subfolder."""
    result = DuplicateScan(Path(folder))
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for dirpath, _dirnames, filenames in os.walk(fs_path(folder)):
        directory = Path(dirpath)
        try:
            relative = directory.relative_to(folder)
        except ValueError:
            relative = Path()
        top = relative.parts[0] if relative.parts else "."
        for name in filenames:
            try:
                info = (directory / name).stat()
            except OSError:
                continue
            result.files += 1
            result.size += info.st_size
            totals[top][0] += 1
            totals[top][1] += info.st_size
    result.per_folder = {key: (value[0], value[1]) for key, value in totals.items()}
    return result


def merge_into_parent(source: Path, output: Path) -> DuplicateMove:
    """Move files from *source* to the same relative path under *output*.

    Existing destination files are left alone (and so is the source file);
    nothing is deleted. Empty source folders are left in place.
    """
    source = Path(source)
    output = Path(output)
    result = DuplicateMove()
    for dirpath, _dirnames, filenames in os.walk(fs_path(source)):
        directory = Path(dirpath)
        try:
            relative = directory.relative_to(source)
        except ValueError:
            relative = Path()
        for name in filenames:
            original = directory / name
            destination = output / relative / name
            if fs_path(destination).exists():
                result.skipped += 1
                continue
            try:
                size = fs_path(original).stat().st_size
                fs_path(destination.parent).mkdir(parents=True, exist_ok=True)
                shutil.move(str(fs_path(original)), str(fs_path(destination)))
            except OSError as error:
                result.errors.append((original, str(error)))
                continue
            result.moved += 1
            result.moved_bytes += size
    return result


__all__ = ["DuplicateMove", "DuplicateScan", "find_nested_folder",
           "merge_into_parent", "scan_folder"]
