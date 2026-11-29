"""Shared GUI constants and the display-row model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..util import CURRENT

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
