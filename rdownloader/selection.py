"""Remembered file selections and the status rules behind the download buttons.

Selections are stored in one JSON file in the state folder, keyed by the start
URL and the output folder, so each site/output pair keeps its own ticks.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from pathlib import Path

from .util import NEW, SIZE_DIFF, UPDATE, write_atomic

SELECTION_FILE = "selection.json"
SELECTION_VERSION = 1
MAX_SAVED_KEYS = 200

ACTION_NEW = "new"
ACTION_UPDATES = "updates"
ACTION_ALL = "all"


def selection_key(base_url: str, output: str) -> str:
    """Stable key for one start URL and output folder pair."""
    text = f"{base_url.strip()}\n{str(output).strip()}"
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:24]


class SelectionStore:
    """Reads and writes the per-site selection JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _read(self) -> dict[str, list[str]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict) or data.get("version") != SELECTION_VERSION:
            return {}
        groups = data.get("selections")
        if not isinstance(groups, dict):
            return {}
        clean: dict[str, list[str]] = {}
        for key, urls in groups.items():
            if isinstance(key, str) and isinstance(urls, list):
                clean[key] = [url for url in urls if isinstance(url, str)]
        return clean

    def get(self, key: str) -> list[str]:
        return list(self._read().get(key, []))

    def set(self, key: str, urls: Iterable[str]) -> bool:
        """Save *urls* under *key*. Returns ``False`` when the write failed."""
        groups = self._read()
        groups.pop(key, None)
        ordered = sorted(set(urls))
        if ordered:
            groups[key] = ordered
        # Keep the file small: drop the oldest-inserted groups beyond the cap.
        while len(groups) > MAX_SAVED_KEYS:
            groups.pop(next(iter(groups)))
        payload = json.dumps({"version": SELECTION_VERSION, "selections": groups},
                             indent=1, sort_keys=True)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.path, payload)
        except OSError:
            return False
        return True


def _is_update(status: str) -> bool:
    return status in (UPDATE, SIZE_DIFF)


def is_downloadable(status: str | None) -> bool:
    """True for statuses that a download action may fetch: New and Update."""
    return status in (NEW, UPDATE, SIZE_DIFF)


def restore_selection(saved: Iterable[str], present: Iterable[str],
                      status_of: Callable[[str], str | None]) -> set[str]:
    """Saved URLs to tick again: still listed and still New or Update.

    Current, removed and not-yet-compared files are dropped, so a remembered
    tick never re-downloads a file that is already up to date. A fresh scan
    with nothing saved starts with an empty selection.
    """
    available = set(present)
    return {url for url in saved
            if url in available and is_downloadable(status_of(url))}


def urls_for_action(action: str, urls: Iterable[str],
                    status_of: Callable[[str], str | None]) -> list[str]:
    """Files a download action covers, in the order given.

    * ``new``: status New only.
    * ``updates``: status Update (and legacy Size differs).
    * ``all``: New and Update together.
    """
    if action == ACTION_NEW:
        wanted = lambda status: status == NEW  # noqa: E731
    elif action == ACTION_UPDATES:
        wanted = _is_update
    elif action == ACTION_ALL:
        wanted = lambda status: status == NEW or _is_update(status)  # noqa: E731
    else:
        raise ValueError(f"unknown action: {action}")
    return [url for url in urls if wanted(status_of(url) or "")]


def urls_to_overwrite(urls: Iterable[str],
                      status_of: Callable[[str], str | None]) -> set[str]:
    """Files that already exist locally and therefore get replaced."""
    return {url for url in urls if _is_update(status_of(url) or "")}


def select_with_status(urls: Iterable[str], status_of: Callable[[str], str | None],
                       statuses: Iterable[str]) -> list[str]:
    """URLs whose comparison status is one of *statuses*."""
    wanted = set(statuses)
    return [url for url in urls if (status_of(url) or "") in wanted]
