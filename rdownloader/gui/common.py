"""Shared GUI constants and the display-row model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..util import CURRENT, NEW, REMOVED, SIZE_DIFF, UPDATE

EV_LOG = "log"
EV_FILES = "files"
EV_START = "start"
EV_LIVE = "live"
EV_COMPLETE = "complete"
EV_FAILED = "failed"
EV_RETRYING = "retrying"
EV_STOPPED = "stopped"
EV_ERROR = "error"
EV_DONE = "done"
EV_POST_RUN = "post_run"
EV_STATUS = "status"
EV_INDEX_PROGRESS = "index_progress"
EV_INDEX_DONE = "index_done"
EV_INDEX_INFO = "index_info"
EV_COMPARE = "compared"
EV_COMPARE_PROGRESS = "compare_progress"
EV_RESUME = "resume_available"
EV_LOAD_PROGRESS = "load_progress"
EV_RSS = "rss"
EV_UPDATE = "update"
EV_VERIFY = "verify"
EV_VERIFY_PROGRESS = "verify_progress"
EV_LOGIN = "login"
EV_ALLOWANCE = "allowance"
EV_SCAN_PROGRESS = "scan_progress"
EV_SIZING_START = "sizing_start"
EV_SIZE_PROGRESS = "size_progress"
EV_SIZE_BATCH = "size_batch"
EV_SIZES_DONE = "sizes_done"
EV_CONTENT_START = "content_start"
EV_CONTENT_BATCH = "content_batch"
EV_CONTENT_PROGRESS = "content_progress"
EV_CONTENT_DONE = "content_done"
EV_DUPLICATES = "duplicates"

MAX_RETRY_ROUNDS = 3
PENDING = "pending"
EXCLUDED = "excluded"
FOLDER = "folder"
FOLDER_PREFIX = "folder:"
REMOVED_IID_PREFIX = "removed:"  # tree rows for local files the server no longer lists
CHECKED = "\u2611"      # ballot box with check
UNCHECKED = "\u2610"    # empty ballot box
PARTIAL = "\u25ea"      # partially selected folder
CHECKING = "Checking"   # remote size still being fetched; status not final
SIZE_WAITING = "\u2026"  # Size column text while a size is being fetched
PENDING_TEXT = "Pending\u2026"          # folder/file status hidden until the folder finishes
PENDING_STOPPED = "Pending (stopped)"   # a stopped check leaves the folder unfinished

# Update column wording. The internal statuses (Current, New, Update, Removed)
# still drive filters, the Status column, tooltips, the log and the CSV report.
UPDATE_NONE = "None"          # no change detected for this file or folder
TO_DELETE_TEXT = "To delete"  # local file with no remote counterpart


def file_update_text(status: str) -> str:
    """Update-column text for one file row (New / Update / To delete / None)."""
    if status == NEW:
        return "New"
    if status in (UPDATE, SIZE_DIFF):
        return "Update"
    if status == REMOVED:
        return TO_DELETE_TEXT
    return UPDATE_NONE


def folder_update_text(updates: int, new: int, to_delete: int, total: int) -> str:
    """Update-column text for a folder row, e.g. ``12 upd, 3 new, 5 to delete``.

    *updates* counts Update and Size-differs files, *total* the remote files
    below the folder. Returns ``None`` when nothing changed and ``""`` for a
    folder without any remote file.
    """
    parts = []
    if updates:
        parts.append(f"{updates:,} upd")
    if new:
        parts.append(f"{new:,} new")
    if to_delete:
        parts.append(f"{to_delete:,} to delete")
    if parts:
        return ", ".join(parts)
    return UPDATE_NONE if total else ""


def update_sort_rank(text: str) -> int:
    """Sort rank of an Update-column text: updates, new, to delete, none, then rest."""
    if text == "Update" or " upd" in text:
        return 1
    if text == "New" or " new" in text:
        return 0
    if text == TO_DELETE_TEXT or "to delete" in text:
        return 2
    if text == UPDATE_NONE:
        return 3
    if text.startswith("Pending"):
        return 5
    return 4


@dataclass(frozen=True, slots=True)
class DisplayFile:
    """One scanned file, ready to be shown in the tree."""

    url: str
    label: str              # Pending | Skipped (done)
    remote_date: date | None = None
    local_date: date | None = None
    update: str = CURRENT   # New | Update | Size differs | Current
    remote_size: int | None = None
    local_size: int | None = None
    local_path: Path | None = None
    tags: str = ""          # region/language summary for the Tags column
    local_note: str = ""    # how the local file was matched ("same path", ...)


# Treeview columns in display order. "size"/"modified"/"local_date" keep the
# Remote/Local naming used across the app; "local" is the match source.
TREE_COLUMNS = ("sel", "size", "local_size", "modified", "local_date", "local",
                "tags", "update", "status", "local_path")
TREE_COLUMN_LABELS = {
    "sel": "Sel", "size": "Remote size", "local_size": "Local size",
    "modified": "Remote date", "local_date": "Local date", "local": "Match",
    "tags": "Tags", "update": "Update", "status": "Status", "local_path": "Local path",
}
# Every column (File is "#0") can be dragged wider or narrower; only the minimum
# and maximum below are enforced, so nothing is locked at a fixed width.
FILE_COLUMN = "#0"
TREE_COLUMN_NAMES = (FILE_COLUMN,) + TREE_COLUMNS
DEFAULT_COLUMN_WIDTHS = {
    "#0": 320, "sel": 44, "size": 100, "local_size": 100, "modified": 100,
    "local_date": 100, "local": 130, "tags": 130, "update": 210, "status": 180,
    "local_path": 280,
}
DEFAULT_HIDDEN_COLUMNS = frozenset({"local_path"})   # Tags auto-hides separately
MIN_COLUMN_WIDTH = 40
MIN_FILE_WIDTH = 60
MAX_COLUMN_WIDTH = 1200


def clamp_column_width(name: str, width: object) -> int | None:
    """Restored width for one column, or ``None`` when the saved value is unusable."""
    if name not in TREE_COLUMN_NAMES:
        return None
    try:
        value = int(float(width))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    floor = MIN_FILE_WIDTH if name == FILE_COLUMN else MIN_COLUMN_WIDTH
    return max(floor, min(MAX_COLUMN_WIDTH, value))


def folder_size_text(known_bytes: int, unknown: int, total: int, human) -> str:  # noqa: ANN001
    """Remote folder size: exact when every file size is known, ``~`` while some are not.

    *human* is the shared size formatter (``util.human_bytes``).
    """
    if not total:
        return ""
    if unknown >= total:
        return "—"  # no size known yet
    text = human(known_bytes)
    return f"~{text}" if unknown else text


def remote_folder_parts(file_url: str, base_url: str) -> tuple[str, ...]:
    """Folder parts of a remote file relative to the scan base (no file name).

    These parts decide which local folder a remote folder maps to; the scope of
    the "files to delete" check is built from them (see removed.scope_folders).
    """
    from ..util import display_path_for  # local import keeps common light

    return tuple(display_path_for(file_url, base_url).split("/")[:-1])
