"""Main window and application orchestration for the GUI."""

from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import unquote, urlparse

from ..archive_sig import SignatureCache, content_cache_path, is_archive_pair
from ..cache import PageCache, ScanCache, SizeCheckpoint, carry_over_sizes
from ..content_check import (CURRENT_REPACKED_LABEL, REPACKED,
                             UPDATE_CHANGED_LABEL, apply_outcomes,
                             candidates_for, check_update, run_content_check)
from ..duplicates import find_nested_folder, merge_into_parent, scan_folder
from ..checksum import ChecksumError, ChecksumIndex, VerifyResult, verify_tree
from ..feed import FeedCache, matches_item, parse_feed
from ..client import DownloadStopped, RDownloaderClient
from ..config import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_OUTPUT,
    DEFAULT_TOKEN,
    UPDATE_MANIFEST_URL,
    Options,
)
from ..update import UpdateError, UpdateInfo, download_update, fetch_manifest, is_newer
from ..diagnostics import install_exception_hook, setup_logging
from ..instance import SingleInstance
from ..limits import DailyLimits
from ..login import write_netscape_cookies
from ..naming import format_tags
from ..sites import DEFAULT_SITE, SITES, normalize_start_url, site_by_id, site_for_url
from ..paths import cache_dir as default_cache_dir, state_dir
from ..resume import clear_queue, load_queue, save_queue
from ..post_run import RunFile, refresh_run_files
from ..runlog import RunManifest
from ..state import (STATE_FILE, DoneRegistry, GuiSettings, setting_enabled,
                     valid_window_geometry)
from ..theme import (apply_density, apply_dpi_scaling, apply_font_scale,
                     apply_theme, enable_high_dpi, font_sizes, palette,
                     system_theme)
from ..local_index import (IndexOutcome, IndexRunner, IndexSummary,
                           build_name_index, format_index_status,
                           format_progress_line, index_cache_path,
                           read_cache_summary)
from ..removed import (REMOVED_FOLDER, RemovedFile, delete_removed, find_removed,
                       move_removed, needs_second_confirmation, path_key, sample_paths,
                       scope_folders, totals, write_report)
from ..progress import ProgressEstimator, estimate_total_bytes
from ..selection import (ACTION_ALL, ACTION_NEW, ACTION_UPDATES, SELECTION_FILE,
                         SelectionStore, is_downloadable, restore_selection,
                         selection_key, urls_for_action, urls_to_overwrite)
from ..localmatch import (HOW_BY_NAME, HOW_MAPPED, HOW_STRIPPED,
                          LocalResolution, resolve_local_file, summarize)
from ..util import (
    CURRENT,
    NEW,
    REMOVED,
    SIZE_DIFF,
    UPDATE,
    ListingEntry,
    LocalFileIndex,
    LocalStat,
    NameIndex,
    app_dir,
    base_folder_name,
    clean_url,
    compare_file,
    compare_stat,
    display_path_for,
    download_target,
    fs_path,
    ignored_date_change,
    format_eta,
    format_speed,
    human_bytes,
    local_path_for,
    normalize_user_path,
    path_in,
    path_key,
    scanned_folder_keys,
)
from .common import *  # noqa: F401,F403
from .dialogs import DialogMixin
from .run_controller import RunController
from .settings_window import (SettingsWindow, account_text, allowance_text,
                              filter_summary)
from .tree_model import TreeModelMixin


def _client_class():
    """Resolve the client at call time so tests can patch the package name."""
    package = sys.modules.get(__package__)
    return getattr(package, "RDownloaderClient", RDownloaderClient)


def _local_note(resolution: LocalResolution) -> str:
    """Explain in the Local column where a file match came from."""
    if resolution.ambiguous:
        return "ambiguous"
    if resolution.path is None or resolution.stat is None:
        return ""
    if resolution.how in (HOW_MAPPED, HOW_STRIPPED):
        return "same path"
    if resolution.how == HOW_BY_NAME:
        folder = resolution.path.parent.name or "(root)"
        return f"other folder: {folder}"
    return ""


class App(TreeModelMixin, DialogMixin):
    def __init__(self, root: tk.Tk, log_path: Path | None = None) -> None:
        self.root = root
        root.title(APP_NAME)
        screen_width = root.winfo_screenwidth()
        screen_height = root.winfo_screenheight()
        width = min(1020, max(900, screen_width - 40))
        height = min(1100, max(640, screen_height - 90))
        self.default_geometry = f"{width}x{height}"
        root.geometry(self.default_geometry)
        root.minsize(900, 600)
        self.log_path = (Path(log_path) if log_path is not None
                         else state_dir() / "logs" / "rdownloader.log")

        self.files: list[str] = []            # downloadable URLs
        self.total_discovered = 0             # pending + already-done rows
        self.selected: set[str] = set()       # URLs ticked for download
        self._session_ticks: set[str] = set() # URLs ticked by hand in this scan
        self._restore_pending: list[str] | None = None  # saved ticks not applied yet
        self.stop = False
        self.controller = RunController()
        self.base_path = ""

        self.q: queue.Queue = queue.Queue()
        self._iid_by_name: dict[str, str] = {}
        self._iids_by_basename: dict[str, list[str]] = {}
        self._folders: dict[str, str] = {}            # folder key -> tree iid
        self._folder_totals: dict[str, int] = {}      # folder key -> recursive file count
        self._folder_done: dict[str, int] = {}        # folder key -> finished files
        self._folder_dates: dict[str, date] = {}      # folder key -> newest remote date
        self._folder_new: dict[str, int] = {}
        self._folder_updates: dict[str, int] = {}
        self._folder_sizes: dict[str, int] = {}
        self._folder_current: dict[str, int] = {}
        self._folder_selectable: dict[str, int] = {}
        self._folder_selected: dict[str, int] = {}
        self._folder_pending: dict[str, int] = {}      # folder key -> files not verified yet
        self._folder_local: dict[str, int] = {}        # folder key -> files with a local match
        self._folder_remote_bytes: dict[str, int] = {}      # folder -> known remote bytes
        self._folder_remote_unknown: dict[str, int] = {}    # folder -> files with unknown size
        self._folder_local_bytes: dict[str, int] = {}       # folder -> matched local bytes
        self._folder_local_newest: dict[str, date] = {}     # folder -> newest matched local date
        self._folder_removed: dict[str, int] = {}           # folder -> files to delete below it
        self._folder_files: dict[str, list[str]] = {}  # folder key -> descendant file URLs
        self._file_folders: dict[str, list[str]] = {}  # file URL -> ancestor keys
        self._file_update: dict[str, str] = {}        # file URL -> comparison status
        self._file_remote_date: dict[str, date | None] = {}
        self._file_remote_size: dict[str, int | None] = {}
        self._file_local_path: dict[str, Path] = {}
        self._file_local_note: dict[str, str] = {}    # URL -> "same path" / "other folder: ..."
        self._file_pending: set[str] = set()           # URLs still being verified
        self._file_counted: set[str] = set()           # URLs already in folder/global counts
        self._dirty_folders: set[str] = set()          # folder keys whose row needs a refresh
        self._folder_refresh_at = 0.0                  # last coalesced folder refresh
        self._stats_at = 0.0                           # last stats-bar refresh
        self._filter_was_active = False                # only-changes filter was applied
        self._pending_stopped = False                  # a stopped check left pending rows
        self._file_content: dict[str, str] = {}       # URL -> detail ("repacked")
        self._repacked_paths: set[str] = set()        # local paths flipped by the content check
        self._content_checked: set[str] = set()       # URLs already content-checked inline
        self._content_running = False
        self._content_cancel = False
        self._content_progress = ProgressEstimator()
        self.remote_stats = dict(new=0, update=0, size=0, current=0)
        self._anchor: str | None = None               # Shift+click range anchor
        self._scan_base_url = ""                      # URL the current tree was scanned from
        self._comparing = False
        self._verifying = False
        self._rss_busy = False
        self._sort_column = ""
        self._sort_reverse = False
        self._tree_order: list[tuple[str, str, int]] = []
        self._resume_state: dict | None = None
        self._run_manifest: RunManifest | None = None
        self._run_registry: DoneRegistry | None = None
        self.failed_urls: set[str] = set()
        self.failures: dict[str, str] = {}
        self._run_overwrite: set[str] = set()
        self._run_targets: dict[str, Path | None] = {}
        #: Where each file of the current run was really written (set by workers).
        self._run_written: dict[str, str] = {}
        #: URLs whose target conflicts with another file; dropped from the run.
        self._target_conflicts: set[str] = set()
        #: Where each file of the current run was supposed to go (the mapping rule).
        self._run_expected: dict[str, Path | None] = {}
        #: Every remote folder of the last scan (see util.scanned_folder_keys).
        self._scanned_folder_keys: frozenset[str] = frozenset()
        self._run_urls: list[str] = []            # every file of the current run
        self._run_completed: set[str] = set()     # reported finished by the client
        self.cancelled: set[str] = set()
        self.theme_name = "light"
        self.cache_dir = default_cache_dir()
        self._migrate_legacy_caches()
        self.cache = ScanCache(self.cache_dir / "scans")
        self.page_cache = PageCache(self.cache_dir / "pages")
        self.feed_cache = FeedCache(self.cache_dir / "feed.json")
        self._speeds: dict[str, float] = {}
        self._download_running = False
        self._checksums_cache: tuple[str, ChecksumIndex] | None = None

        # Session statistics
        self.stats = dict(done=0, skipped=0, failed=0, stopped=0)
        self.bytes_done = 0
        self.file_sizes: dict[str, int] = {}
        self.speed_ema = 0.0
        self.run_total = 0
        self.run_start = 0.0
        self.run_end = 0.0

        self.settings = GuiSettings(state_dir() / STATE_FILE)
        self.queue_path = state_dir() / "queue.json"
        self.limits = DailyLimits(state_dir() / "limits.json")
        self.login_cookie = ""
        self.login_process: subprocess.Popen | None = None
        self._run_site_id = ""
        self.server_limits: dict[str, int] = {}

        self.output_var = tk.StringVar()
        self.regions_var = tk.StringVar()
        self.languages_var = tk.StringVar()
        self.appearance_var = tk.StringVar(value="light")
        self.accent_var = tk.StringVar(value="blue")
        self.font_scale_var = tk.StringVar(value="M")
        self.row_density_var = tk.StringVar(value="normal")
        self._font_base_sizes: dict[str, int] = {}
        self._name_index_cache: dict[str, NameIndex] = {}
        self._name_index_lock = threading.Lock()
        self.compare_var = tk.StringVar()             # shared by main window and Settings
        self.cache_local_index = tk.BooleanVar(value=True)
        self._cache_local_index_enabled = True        # worker-thread-safe copy
        self._index_after: str | None = None
        self._index_runner = IndexRunner()            # at most one background index
        self._index_cache_summary: IndexSummary | None = None
        self._index_progress = ProgressEstimator()    # index bar; separate from downloads
        self.detect_removed = tk.BooleanVar(value=True)   # Settings > Advanced
        self._removed_files: dict[str, RemovedFile] = {}  # tree iid -> removed local file
        self._removed_hidden_keys: set[str] = set()       # hidden for this session
        self._removed_root: Path | None = None            # where _removed\ lives
        self._compare_rows: list[tuple] = []              # rows for the CSV export
        self._file_local_size: dict[str, int | None] = {}
        self._file_local_date: dict[str, date | None] = {}   # local file mtime (matched files)
        self._column_visible: dict[str, tk.BooleanVar] = {}
        self.selection_store = SelectionStore(state_dir() / SELECTION_FILE)
        self._selection_dirty = False
        self._active_selection_key = ""               # selection key of the shown scan
        self._sizing = False                          # remote sizes still being fetched
        self._size_total = 0
        self._size_cached = 0
        self._size_combines_content = False           # sizes and archive contents together
        self._load_gen = 0                            # bumped by every new scan
        self._live_done: dict[str, int] = {}          # bytes done per active file
        self._run_total_bytes = 0
        self._progress = ProgressEstimator()          # display + ETA for the active phase

        self._build()
        self.settings_window = SettingsWindow(self)
        self._welcome_pending = not self.settings.path.exists()
        self._restore_settings()
        self.compare_var.trace_add("write", self._on_compare_text_changed)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        if self.compare_var.get().strip():
            self.root.after(1200, self._prime_local_index)
        self._poll()
        self.root.after(500, self._maybe_restore_queue)
        self.root.after(60_000, self._auto_rss_tick)
        if self._welcome_pending:
            self.root.after(400, self._show_welcome)

    def _restore_settings(self) -> None:
        values = self.settings.load_values()
        for entry, key in ((self.url, "url"), (self.out, "output"),
                           (self.regions_entry, "regions"),
                           (self.languages_entry, "languages"),
                           (self.limit_rate, "limit_rate"),
                           (self.cache_age, "cache_age"),
                           (self.proxy_entry, "proxy"),
                           (self.cookies_entry, "cookies_path")):
            value = values.get(key, "")
            if value:
                entry.delete(0, "end")
                entry.insert(0, value)
        for entry, key in ((self.max_transfer_entry, "max_transfer_time"),
                           (self.host_rate_entry, "host_request_rate")):
            value = values.get(key, "")
            if value:
                entry.delete(0, "end")
                entry.insert(0, value)
        workers = values.get("workers", "").strip()
        if workers:
            self.workers.set(workers)
        if values.get("skip", "").strip():
            self.skip.set(setting_enabled(values, "skip", default=True))
        if values.get("use_cache", "").strip():
            self.use_cache.set(setting_enabled(values, "use_cache", default=True))
        accent = values.get("accent", "").strip() or "blue"
        self.accent_var.set(accent)
        font_scale = values.get("font_scale", "").strip().upper()
        self.font_scale_var.set(font_scale if font_scale in ("S", "M", "L") else "M")
        density = values.get("row_density", "").strip().lower()
        self.row_density_var.set(density if density in ("compact", "normal")
                                 else "normal")
        if not self.out.get().strip():
            self.out.insert(0, str(DEFAULT_OUTPUT))
        saved_session = state_dir() / "retroroms-cookies.txt"
        saved_cookies = self.cookies_entry.get().strip()
        if saved_session.is_file() and not (
                saved_cookies and Path(saved_cookies).is_file()):
            self.cookies_entry.delete(0, "end")
            self.cookies_entry.insert(0, str(saved_session))
            saved_cookies = str(saved_session)
        if saved_cookies and not Path(saved_cookies).is_file():
            self.cookies_entry.delete(0, "end")
            self._append(f"Ignoring missing cookies file: {saved_cookies}")
        self.remember_login.set(setting_enabled(values, "remember_login",
                                                  default=True))
        if values.get("compare_folder", "").strip():
            self.compare_var.set(values["compare_folder"].strip())
        self.cache_local_index.set(setting_enabled(values, "cache_local_index",
                                                   default=True))
        self._cache_local_index_enabled = bool(self.cache_local_index.get())
        detected = site_for_url(clean_url(self.url.get()))
        if detected is not None:
            self._sync_site_choice(detected)
        auto_rss = values.get("auto_rss", "").strip().lower()
        self.auto_rss.set(auto_rss in ("1", "true", "yes", "on"))
        fetch_sizes = values.get("fetch_sizes", "").strip().lower()
        self.fetch_sizes.set(fetch_sizes in ("1", "true", "yes", "on"))
        self.trust_dates.set(setting_enabled(values, "trust_dates", default=False))
        self.match_by_name.set(setting_enabled(values, "match_by_name", default=True))
        self.content_check.set(setting_enabled(values, "content_check", default=True))
        self.detect_removed.set(setting_enabled(values, "detect_removed", default=True))
        saved_geometry = values.get("geometry", "").strip()
        screen_width, screen_height = (self.root.winfo_screenwidth(),
                                       self.root.winfo_screenheight())
        if valid_window_geometry(saved_geometry, screen_width, screen_height):
            match = re.fullmatch(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", saved_geometry)
            try:
                if match:
                    width, height, x, y = (int(value) for value in match.groups())
                    width = min(width, max(900, screen_width - 20))
                    height = min(height, max(600, screen_height - 60))
                    x = max(0, min(x, screen_width - width))
                    y = max(0, min(y, screen_height - height))
                    self.root.geometry(f"{width}x{height}+{x}+{y}")
                else:
                    self.root.geometry(saved_geometry)
            except tk.TclError:
                pass
        columns = values.get("tree_columns", "").strip()
        if columns:
            try:
                widths = json.loads(columns)
            except ValueError:
                widths = {}
            if isinstance(widths, dict):
                for name, width in widths.items():
                    # Saved widths are clamped to sane min/max values only; any
                    # column may be wider or narrower than its default.
                    clamped = clamp_column_width(name, width)
                    if clamped is None:
                        continue
                    try:
                        self.tree.column(name, width=clamped)
                    except tk.TclError:
                        continue
        if values.get("maximized", "") == "1" and self.root.state() != "withdrawn":
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass
        follow = values.get("follow_system", "").strip().lower()
        self.follow_system.set(follow in ("1", "true", "yes", "on"))
        theme_name = values.get("theme") or "light"
        if self.follow_system.get():
            theme_name = system_theme() or theme_name
        self._apply_theme(
            theme_name if theme_name in ("light", "dark", "high_contrast") else "light",
            save=False)
        self.appearance_var.set("system" if self.follow_system.get()
                                else self.theme_name)
        self._update_filter_summary()
        self._update_account_indicator()
        self.url.focus_set()

    def _save_settings(self, save_geometry: bool = False) -> None:
        values = {
            "url": self.url.get(), "output": self.out.get(),
            "regions": self.regions_entry.get(),
            "languages": self.languages_entry.get(),
            "limit_rate": self.limit_rate.get(),
            "cache_age": self.cache_age.get(),
            "theme": self.theme_name,
            "accent": self.accent_var.get(),
            "font_scale": self.font_scale_var.get(),
            "row_density": self.row_density_var.get(),
            "follow_system": "1" if self.follow_system.get() else "0",
            "proxy": self.proxy_entry.get(),
            "cookies_path": self.cookies_entry.get(),
            "auto_rss": "1" if self.auto_rss.get() else "0",
            "fetch_sizes": "1" if self.fetch_sizes.get() else "0",
            "trust_dates": "1" if self.trust_dates.get() else "0",
            "match_by_name": "1" if self.match_by_name.get() else "0",
            "content_check": "1" if self.content_check.get() else "0",
            "remember_login": "1" if self.remember_login.get() else "0",
            "workers": self.workers.get(),
            "skip": "1" if self.skip.get() else "0",
            "use_cache": "1" if self.use_cache.get() else "0",
            "max_transfer_time": self.max_transfer_entry.get(),
            "host_request_rate": self.host_rate_entry.get(),
            "compare_folder": self.compare_var.get().strip(),
            "cache_local_index": "1" if self.cache_local_index.get() else "0",
            "detect_removed": "1" if self.detect_removed.get() else "0",
        }
        if save_geometry:
            values["geometry"] = self.root.geometry()
            values["maximized"] = "1" if self.root.state() == "zoomed" else "0"
        try:
            columns = {name: int(float(self.tree.column(name, "width")))
                       for name in TREE_COLUMN_NAMES}
            values["tree_columns"] = json.dumps(columns)
        except (tk.TclError, ValueError):
            pass
        self.settings.save_values(values)

    def _open_settings(self, tab: str | None = None) -> None:
        self.settings_window.open(tab)

    def _sync_settings_window(self) -> None:
        self.appearance_var.set("system" if self.follow_system.get()
                                else self.theme_name)
        self._update_account_indicator()
        self._update_filter_summary()

    def _apply_settings_window(self) -> None:
        choice = self.appearance_var.get()
        if choice == "system":
            self.follow_system.set(True)
            theme_name = system_theme() or self.theme_name
        else:
            self.follow_system.set(False)
            theme_name = choice
        self._apply_theme(theme_name if theme_name in (
            "light", "dark", "high_contrast") else "light", save=False)
        if hasattr(self, "settings_window"):
            self.settings_window.refit()
        self._save_settings()
        self._update_filter_summary()
        self._update_account_indicator()
        self._refresh_stats()

    def _preview_appearance(self) -> None:
        choice = self.appearance_var.get()
        theme_name = system_theme() if choice == "system" else choice
        if theme_name in ("light", "dark", "high_contrast"):
            self._apply_theme(theme_name, save=False)
            if hasattr(self, "settings_window"):
                self.settings_window.refit()
        self._update_preview_swatch()

    def _update_preview_swatch(self) -> None:
        if not hasattr(self, "preview_swatch"):
            return
        colors = palette(self.theme_name, self.accent_var.get())
        try:
            self.preview_swatch.configure(background=colors["bg"],
                                          highlightbackground=colors["border"])
            self.preview_text.configure(background=colors["bg"],
                                        foreground=colors["fg"])
        except tk.TclError:
            pass

    @staticmethod
    def _compare_summary(counts: dict[str, int], ignored: int) -> str:
        return (f"Compare: {counts.get(NEW, 0):,} new, "
                f"{counts.get(UPDATE, 0):,} update, "
                f"{counts.get(CURRENT, 0):,} current, "
                f"{counts.get(REMOVED, 0):,} to delete "
                f"({ignored:,} ignored: same size, newer server date)")

    @staticmethod
    def _remote_file_name(url: str) -> str:
        return os.path.basename(unquote(urlparse(url).path))

    @staticmethod
    def _compare_root_error(folder: Path) -> OSError | None:
        try:
            with os.scandir(fs_path(normalize_user_path(folder))) as entries:
                next(entries, None)
        except OSError as error:
            return error
        return None

    def _report_index_errors(self, index: LocalFileIndex) -> None:
        for path, error in index.errors[:3]:
            if isinstance(error, FileNotFoundError):
                continue
            self.q.put((EV_LOG, f"Compare folder not reachable: {path}: {error}"))

    def _name_index_for(self, folder: Path, force: bool = False) -> NameIndex:
        """Name index of *folder*, from memory, then the disk cache, else a walk.

        *force* ignores both caches (the "Update local index" action). When the
        startup/compare quick refresh is already running, wait for it instead
        of starting a second concurrent build.
        """
        key = str(normalize_user_path(folder)).casefold()
        with self._name_index_lock:
            cached = None if force else self._name_index_cache.get(key)
            if cached is not None:
                return cached
        if not force and self._index_runner.running:
            while self._index_runner.running:
                time.sleep(0.05)
            outcome = self._index_runner.last_outcome
            if (outcome is not None and outcome.status == "ok"
                    and outcome.index is not None
                    and normalize_user_path(outcome.root) == normalize_user_path(folder)):
                with self._name_index_lock:
                    self._name_index_cache[key] = outcome.index
                return outcome.index
        with self._name_index_lock:
            cached = None if force else self._name_index_cache.get(key)
            if cached is not None:
                return cached
            self.q.put((EV_STATUS, "Indexing local folder\u2026"))
            cache_path = (index_cache_path(self.cache_dir, folder)
                          if self._cache_local_index_enabled else None)
            index, stats = build_name_index(folder, cache_path, force=force)
            self._name_index_cache[key] = index
            self.q.put((EV_LOG, self._index_summary(folder, index, stats)))
        for path, error in index.errors[:3]:
            self.q.put((EV_LOG, f"Compare folder not reachable: {path}: {error}"))
        return index

    @staticmethod
    def _index_summary(folder: Path, index: NameIndex, stats) -> str:  # noqa: ANN001
        how = ("from cache" if stats.loaded_from_cache and stats.rescanned == 0
               else f"{stats.rescanned:,} folder(s) re-read, {stats.reused:,} reused")
        if stats.cache_corrupt:
            how += "; cache was unreadable and was rebuilt"
        return (f"Local index of {folder}: {len(index.entries()):,} file(s) "
                f"({how}).")

    def _on_compare_text_changed(self, *_args) -> None:  # noqa: ANN002
        """Start indexing shortly after the compare folder path settles."""
        if self._index_after is not None:
            try:
                self.root.after_cancel(self._index_after)
            except tk.TclError:
                pass
        self._index_after = self.root.after(900, self._prime_local_index)

    def _prime_local_index(self, force: bool = False) -> None:
        """Automatic run: compare path settled, or startup. Never shows a dialog."""
        self._index_after = None
        self._refresh_index_label()
        self.start_local_index(full=force, quiet=True)

    def start_local_index(self, full: bool = False, quiet: bool = False) -> bool:
        """Build or refresh the compare folder's index on a background thread.

        Every entry point comes here: the main window button and its menu, the
        Settings button, the More menu, the tree menu and the automatic runs.
        Returns ``False`` when nothing was started (already running, or no
        usable compare folder). *full* ignores the cache; *quiet* hides the
        status messages for those cases.
        """
        folder_text = self.compare_var.get().strip()
        if not folder_text:
            if not quiet:
                self.status_label.configure(text="Set a compare folder first.")
            return False
        folder = normalize_user_path(folder_text)
        if not folder.is_dir():
            if not quiet:
                self.status_label.configure(text=f"Compare folder not found: {folder}")
            return False
        cache_path = (index_cache_path(self.cache_dir, folder)
                      if self._cache_local_index_enabled else None)
        started = self._index_runner.start(
            folder, cache_path, full,
            on_progress=self._index_progress_from_worker,
            on_done=self._index_done_from_worker)
        if not started:
            if not quiet:
                self.status_label.configure(
                    text="Indexing is already running; progress is on the main window.")
            return False
        self._index_progress.reset()
        self.index_btn.configure(text="Cancel index")
        self.index_bar.configure(value=0)
        self.index_bar.grid()
        self.index_label.configure(
            text=format_index_status(self._index_cache_summary, running=True))
        self.status_label.configure(text="Indexing local folder\u2026")
        return True

    def cancel_local_index(self) -> None:
        if self._index_runner.running:
            self._index_runner.cancel()
            self.status_label.configure(text="Cancelling index…")

    def _index_button_clicked(self) -> None:
        """Main window button: forced full rescan, or cancel the one running."""
        if self._index_runner.running:
            self.cancel_local_index()
        else:
            self.start_local_index(full=True)

    def _index_menu_popup(self, event) -> None:  # noqa: ANN001
        try:
            self._index_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._index_menu.grab_release()

    # Worker-thread callbacks: they only queue, the GUI thread does the rest.
    def _index_progress_from_worker(self, done: int, total: int, files: int) -> None:
        self.q.put((EV_INDEX_PROGRESS, (done, total, files, time.monotonic())))

    def _index_done_from_worker(self, outcome: IndexOutcome) -> None:
        self.q.put((EV_INDEX_DONE, outcome))

    def _on_index_progress(self, done: int, total: int, files: int, now: float) -> None:
        self._index_progress.add_sample(done, now)
        fraction = self._index_progress.fraction(done, total)
        eta = self._index_progress.eta_seconds(done, total)
        self.index_bar.configure(value=round(fraction * 100, 2))
        self.index_label.configure(
            text=format_index_status(self._index_cache_summary, running=True,
                                     fraction=fraction))
        self.status_label.configure(
            text=format_progress_line(files, done, total, eta))

    def _on_index_done(self, outcome: IndexOutcome) -> None:
        self.index_btn.configure(text="Update index")
        self.index_bar.grid_remove()
        if outcome.status == "ok" and outcome.index is not None and outcome.stats is not None:
            key = str(normalize_user_path(outcome.root)).casefold()
            self._name_index_cache[key] = outcome.index   # GUI thread; compares read it
            self._index_cache_summary = IndexSummary(outcome.stats.files, time.time())
            self.index_label.configure(
                text=format_index_status(self._index_cache_summary, now=time.time()))
            self._append(f"Local index updated: {outcome.stats.files:,} files in "
                         f"{outcome.stats.directories:,} folders "
                         f"({outcome.seconds:.1f} s)")
            self.status_label.configure(text="Local folder index ready.")
        elif outcome.status == "cancelled":
            self._append("Local index cancelled; the previous index was kept.")
            self.status_label.configure(text="Index cancelled.")
        else:
            self._append(f"Local index failed: {outcome.error}")
            self.status_label.configure(text="Local index failed; see the log.")
        self._refresh_index_label()
        # The compare folder changed while this one ran: index the new one next.
        current = self.compare_var.get().strip()
        if (outcome.status == "ok" and current
                and normalize_user_path(current) != outcome.root):
            self.root.after(0, lambda: self.start_local_index(full=False, quiet=True))

    def _refresh_index_label(self) -> None:
        """Show the saved index of the compare folder; the file read runs off the GUI thread."""
        folder_text = self.compare_var.get().strip()
        if not folder_text:
            self._set_index_label(None)
            return
        if not self._cache_local_index_enabled:
            self._index_cache_summary = None
            self.index_label.configure(text="Index: caching is off")
            return
        cache_path = index_cache_path(self.cache_dir, normalize_user_path(folder_text))

        def worker() -> None:
            self.q.put((EV_INDEX_INFO, read_cache_summary(cache_path)))

        threading.Thread(target=worker, daemon=True).start()

    def _set_index_label(self, summary) -> None:  # noqa: ANN001
        self._index_cache_summary = summary
        if self._index_runner.running:
            return  # the progress text owns the label while a build runs
        self.index_label.configure(text=format_index_status(summary, now=time.time()))

    def _cache_local_index_changed(self) -> None:
        """Keep the worker-thread-safe copy in sync with the checkbox."""
        self._cache_local_index_enabled = bool(self.cache_local_index.get())
        self._save_settings()

    # -- selection memory ------------------------------------------------------ #
    def _selection_key_now(self) -> str:
        """Key of the scan currently shown (fixed when Load starts)."""
        return self._active_selection_key

    def _mark_selection_dirty(self) -> None:
        self._selection_dirty = True

    def _downloadable_ticks(self) -> set[str]:
        """Ticked files that a download can act on: New or Update only."""
        return {url for url in self.selected
                if is_downloadable(self._file_update.get(url))}

    def _downloadable_selected(self) -> list[str]:
        """Ticked files that Download Selected fetches, in list order.

        New and Update files always count. A Current file counts only when the
        user ticked it by hand in this scan (it is then downloaded again).
        """
        return [url for url in self.files if url in self.selected
                and (is_downloadable(self._file_update.get(url))
                     or url in self._session_ticks)]

    def _persist_selection(self) -> None:
        """Save the downloadable ticks for the current site and output folder."""
        if self._restore_pending is not None:
            return  # the saved ticks of this scan are not applied yet; keep them
        if not self._selection_dirty or not self._active_selection_key:
            return
        self._selection_dirty = False
        try:
            self.selection_store.set(self._selection_key_now(), self._downloadable_ticks())
        except Exception:  # noqa: BLE001 - never break the UI over a cache file
            logging.getLogger("rdownloader").info("Could not save selection.")

    def _stage_saved_selection(self) -> None:
        """Hold the saved ticks for the scan that was just listed.

        Statuses are not known yet (sizes may still be fetching), so the ticks
        are applied by :meth:`_apply_restored_selection` once they are.
        """
        self.selected = set()
        self._session_ticks = set()
        self._restore_pending = self.selection_store.get(self._selection_key_now())

    def _apply_restored_selection(self) -> None:
        """Tick the remembered files that are still New or Update.

        Only files whose folder has finished checking are considered; the rest
        stay in ``_restore_pending`` until their folder is done. Files now
        Current (or no longer listed) are dropped and the saved selection is
        rewritten without them.
        """
        saved = self._restore_pending
        if saved is None:
            return
        pending = [url for url in saved if self._is_url_pending(url)]
        ready = [url for url in saved if not self._is_url_pending(url)]
        keep = restore_selection(ready, self.files,
                                 lambda url: self._file_update.get(url))
        for url in keep:
            self._set_file_selected(url, True)
        self._session_ticks.difference_update(keep)
        dropped = len(set(ready) - keep)
        if dropped:
            self._append(f"Remembered selection: {dropped:,} file(s) are no longer "
                         "New or Updated and were not ticked.")
        self._restore_pending = pending or None
        self._selection_dirty = True
        self._persist_selection()

    def _update_filter_summary(self) -> None:
        if hasattr(self, "filters_summary"):
            self.filters_summary.configure(
                text=filter_summary(self.regions_var.get(),
                                    self.languages_var.get()))

    def _toggle_main_filters(self) -> None:
        if not hasattr(self, "filters_body"):
            return
        if self.filters_body.winfo_manager():
            self.filters_body.pack_forget()
            self.filters_summary.pack(fill="x", after=self.filters_toggle)
            self.filters_toggle.configure(
                text="\u25b8 Filters (regions, languages)")
            self._update_filter_summary()
        else:
            self.filters_summary.pack_forget()
            self.filters_body.pack(fill="x", after=self.filters_toggle)
            self.filters_toggle.configure(
                text="\u25be Filters (regions, languages)")

    def _compare_clicked(self) -> None:
        if not self.compare_entry.get().strip():
            chosen = filedialog.askdirectory(
                title="Choose the local folder to compare with",
                initialdir=self.out.get().strip() or ".")
            if not chosen:
                return
            self.compare_entry.delete(0, "end")
            self.compare_entry.insert(0, chosen)
        self.recompare_all()

    def _update_account_indicator(self) -> None:
        site = self._current_site()
        signed = self._has_auth_session()
        limit = self._site_limit(site)
        used = self.limits.used(site.id) if limit else 0
        text = account_text(site.name, signed, used, limit)
        if hasattr(self, "account_label"):
            self.account_label.configure(text=text)
            if site.needs_auth:
                self.account_bar.pack(fill="x", padx=8, pady=(0, 2))
            else:
                self.account_bar.pack_forget()
            if hasattr(self, "account_login_btn"):
                self.account_login_btn.configure(
                    text="Sign in" if not signed else "Login…")
        if hasattr(self, "login_status_label"):
            self.login_status_label.configure(text=text)
        if hasattr(self, "accounts_allowance_label"):
            self.accounts_allowance_label.configure(
                text=allowance_text(site.name, used, limit))

    def _forget_saved_session(self) -> None:
        path = state_dir() / "retroroms-cookies.txt"
        if not messagebox.askyesno(
                APP_NAME, f"Delete the saved session file?\n\n{path}"):
            return
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not delete {path}:\n{error}")
            return
        self.login_cookie = ""
        self.cookies_entry.delete(0, "end")
        self._save_settings()
        self._append("Saved RetroRoms session deleted.")
        self._update_account_indicator()

    def _open_state_folder(self) -> None:
        folder = state_dir()
        if not hasattr(os, "startfile"):
            messagebox.showinfo(APP_NAME, f"State folder: {folder}")
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)  # type: ignore[attr-defined]
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not open {folder}:\n{error}")

    def _remember_login_changed(self) -> None:
        self._save_settings()
        if not self.remember_login.get():
            path = state_dir() / "retroroms-cookies.txt"
            self._append(f"Remember session is off; the saved file at {path} "
                         "stays until you delete it.")

    def _apply_theme(self, name: str, save: bool = True) -> None:
        allowed = ("light", "dark", "high_contrast")
        self.theme_name = name if name in allowed else "light"
        colors = apply_theme(self.root, self.theme_name, self.accent_var.get())
        if not self._font_base_sizes:
            self._font_base_sizes = font_sizes(self.root)
        apply_font_scale(self.root, self.font_scale_var.get(), self._font_base_sizes)
        apply_density(self.root, self.row_density_var.get())
        self.log.configure(background=colors["field"], foreground=colors["fg"],
                           insertbackground=colors["fg"],
                           selectbackground=colors["selection"],
                           selectforeground=colors["selection_fg"])
        self.tree.tag_configure(PENDING, background=colors["pending_bg"],
                                foreground=colors["pending_fg"])
        self.tree.tag_configure(EXCLUDED, background=colors["field"],
                                foreground=colors["excluded_fg"])
        self.tree.tag_configure("downloading", background=colors["pending_bg"],
                                foreground=colors["accent"])
        self.tree.tag_configure("done", foreground=colors["done_fg"])
        self.tree.tag_configure("skipped", foreground=colors["skipped_fg"])
        self.tree.tag_configure("failed", foreground=colors["failed_fg"])
        if hasattr(self, "theme_var"):
            self.theme_var.set(self.theme_name)
        self._update_preview_swatch()
        if save:
            self._save_settings()

    def _toggle_follow_system(self) -> None:
        if not self.follow_system.get():
            self._save_settings()
            return
        detected = system_theme()
        if detected is None:
            self._append("System theme detection is unavailable; keeping the "
                         "current theme.")
            self._save_settings()
            return
        self._apply_theme(detected)

    def _on_close(self) -> None:
        self.stop = True
        self._load_gen += 1
        self._persist_selection()
        self._save_settings(save_geometry=True)
        self.root.destroy()

    def _migrate_legacy_caches(self) -> None:
        """Move old scan_cache/feed_cache files into the visible cache folder."""
        base = app_dir()
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            old_scans = base / "scan_cache"
            new_scans = self.cache_dir / "scans"
            if old_scans.is_dir() and not new_scans.exists():
                shutil.move(str(old_scans), str(new_scans))
            old_feed = base / "feed_cache.json"
            new_feed = self.cache_dir / "feed.json"
            if old_feed.is_file() and not new_feed.exists():
                shutil.move(str(old_feed), str(new_feed))
        except OSError:
            pass

    def _build(self) -> None:
        # The whole layout sits inside a canvas so the window itself can scroll
        # when it is smaller than its contents. The file tree and the log keep
        # their own scrollbars.
        outer = ttk.Frame(self.root)
        outer.pack(fill="both", expand=True)
        # Status and log are pinned to the bottom so they stay visible even when
        # the controls above need to scroll in a smaller window.
        self.bottom = ttk.Frame(outer)
        self.bottom.pack(side="bottom", fill="x")
        self._window_scrollbar = ttk.Scrollbar(outer, orient="vertical")
        self._window_scrollbar.pack(side="right", fill="y")
        self.canvas = tk.Canvas(outer, highlightthickness=0, borderwidth=0,
                                yscrollcommand=self._window_scrollbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._window_scrollbar.configure(command=self.canvas.yview)

        self.content = ttk.Frame(self.canvas)
        self._content_window = self.canvas.create_window((0, 0), window=self.content,
                                                         anchor="nw")
        self.content.bind("<Configure>", self._sync_scrollregion)
        self.canvas.bind("<Configure>", self._sync_scrollregion)
        parent = self.content

        # Header: title on the left; Settings and More on the right.
        header = ttk.Frame(parent, padding=(8, 8, 8, 2))
        header.pack(fill="x")
        ttk.Label(header, text=APP_NAME, font=("", 11, "bold")).pack(side="left")
        self.theme_var = tk.StringVar(value=self.theme_name)
        self.follow_system = tk.BooleanVar(value=False)
        self.more_btn = ttk.Menubutton(header, text="More \u25be")
        self.more_btn.pack(side="right")
        self._more_menu = self._build_more_menu()
        self.more_btn.configure(menu=self._more_menu)
        self.settings_btn = ttk.Button(header, text="\u2699 Settings",
                                       command=self._open_settings)
        self.settings_btn.pack(side="right", padx=(0, 6))
        self._settings_menu = self._more_menu
        ttk.Separator(parent).pack(fill="x", padx=8, pady=(4, 0))

        # Source: site, URL and Load.
        top = ttk.Frame(parent, padding=(8, 4, 8, 2))
        top.pack(fill="x")
        ttk.Label(top, text="Site:").grid(row=0, column=0, sticky="w")
        self.site_choice = ttk.Combobox(top, values=[site.name for site in SITES],
                                        state="readonly", width=16)
        self.site_choice.current(SITES.index(DEFAULT_SITE))
        self.site_choice.grid(row=0, column=1, padx=(4, 12))
        self.site_choice.bind("<<ComboboxSelected>>", self._on_site_selected)
        ttk.Label(top, text="URL:").grid(row=0, column=2, sticky="w")
        self.url = ttk.Entry(top)
        self.url.grid(row=0, column=3, columnspan=3, sticky="we", padx=4)
        self.load_btn = ttk.Button(top, text="Load", command=self.load)
        self.load_btn.grid(row=0, column=6, padx=4)
        top.columnconfigure(3, weight=1)

        # Optional one-line account indicator for authenticated sites.
        self.account_bar = ttk.Frame(parent, padding=(8, 0))
        self.account_label = ttk.Label(self.account_bar, text="")
        self.account_label.pack(side="left")
        self.account_login_btn = ttk.Button(self.account_bar, text="Sign in",
                                            command=self._login_retroroms)
        self.account_login_btn.pack(side="left", padx=(10, 4))
        self.account_settings_link = tk.Label(self.account_bar, text="Account settings",
                                             fg="#2563eb", cursor="hand2")
        self.account_settings_link.pack(side="left")
        self.account_settings_link.bind(
            "<Button-1>", lambda _event: self._open_settings("Accounts"))

        # Folders: Output and the Compare folder (shared with Settings > Advanced).
        folders = ttk.Frame(parent, padding=(8, 2, 8, 2))
        folders.pack(fill="x")
        ttk.Label(folders, text="Output:").grid(row=0, column=0, sticky="w")
        self.out = ttk.Entry(folders, textvariable=self.output_var)
        self.out.grid(row=0, column=1, sticky="we", padx=4)
        ttk.Button(folders, text="Browse\u2026", command=self.pick_out).grid(
            row=0, column=2, padx=4)
        ttk.Label(folders, text="Compare:").grid(row=1, column=0, sticky="w",
                                                 pady=(4, 0))
        self.compare_entry = ttk.Entry(folders, textvariable=self.compare_var)
        self.compare_entry.grid(row=1, column=1, sticky="we", padx=4, pady=(4, 0))
        ttk.Button(folders, text="Browse\u2026", command=self.pick_compare).grid(
            row=1, column=2, padx=4, pady=(4, 0))
        self.compare_btn = ttk.Button(folders, text="Compare\u2026",
                                      command=self._compare_clicked)
        self.compare_btn.grid(row=1, column=3, padx=(4, 0), pady=(4, 0))
        # Local index: button, saved-index status, and a thin bar shown only while indexing.
        self.index_btn = ttk.Button(folders, text="Update index",
                                    command=self._index_button_clicked)
        self.index_btn.grid(row=2, column=1, sticky="w", padx=4, pady=(4, 0))
        self.index_btn.bind("<Button-3>", self._index_menu_popup)
        self.index_label = ttk.Label(folders, text="Index: not built")
        self.index_label.grid(row=2, column=2, columnspan=2, sticky="w",
                              padx=(4, 0), pady=(4, 0))
        self.index_bar = ttk.Progressbar(folders, mode="determinate", maximum=100,
                                         length=160)
        self.index_bar.grid(row=3, column=1, sticky="we", padx=4, pady=(2, 0))
        self.index_bar.grid_remove()
        self._index_menu = tk.Menu(self.root, tearoff=0)
        self._index_menu.add_command(label="Update (changed folders only)",
                                     command=lambda: self.start_local_index(full=False))
        self._index_menu.add_command(label="Full rebuild",
                                     command=lambda: self.start_local_index(full=True))
        folders.columnconfigure(1, weight=1)
        ttk.Separator(parent).pack(fill="x", padx=8, pady=(4, 0))

        # Filters: per-run switches, the name filter and the region/language strip.
        row = ttk.Frame(parent, padding=(8, 4))
        row.pack(fill="x")
        self.rec = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Include subfolders", variable=self.rec).grid(
            row=0, column=0, sticky="w")
        self.full_site = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Entire site", variable=self.full_site).grid(
            row=0, column=1, sticky="w", padx=(24, 0))
        self.use_cache = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="Use cached scan", variable=self.use_cache).grid(
            row=0, column=2, sticky="w", padx=(24, 0))
        self.only_changes = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Only changes", variable=self.only_changes,
                        command=self._toggle_change_filter).grid(
            row=0, column=3, sticky="w", padx=(24, 0))
        ttk.Label(row, text="Filter:").grid(row=0, column=4, sticky="e", padx=(24, 2))
        self.filt = ttk.Entry(row, width=16)
        self.filt.grid(row=0, column=5)

        # Collapsible region/language strip (shared with Settings > Filters).
        self.filters_toggle = ttk.Button(
            parent, text="\u25b8 Filters (regions, languages)",
            command=self._toggle_main_filters)
        self.filters_toggle.pack(fill="x", padx=8, pady=(2, 0))
        self.filters_summary = ttk.Label(parent, text="", padding=(20, 0, 8, 2))
        self.filters_summary.pack(fill="x")
        self.filters_body = ttk.Frame(parent, padding=(8, 0, 8, 4))
        ttk.Label(self.filters_body, text="Regions:").pack(side="left")
        self.main_regions_entry = ttk.Entry(self.filters_body, width=28,
                                            textvariable=self.regions_var)
        self.main_regions_entry.pack(side="left", padx=(4, 16))
        ttk.Label(self.filters_body, text="Languages:").pack(side="left")
        self.main_languages_entry = ttk.Entry(self.filters_body, width=18,
                                              textvariable=self.languages_var)
        self.main_languages_entry.pack(side="left", padx=4)
        self.regions_var.trace_add("write", lambda *_args: self._update_filter_summary())
        self.languages_var.trace_add("write", lambda *_args: self._update_filter_summary())
        ttk.Separator(parent).pack(fill="x", padx=8, pady=(2, 0))

        # Progress (always determinate) and status text.
        self.progress_frame = ttk.Frame(parent, padding=(8, 4))
        self.progress_frame.pack(fill="x")
        self.progressbar = ttk.Progressbar(self.progress_frame, mode="determinate",
                                           length=200, maximum=100)
        self.progressbar.configure(value=0)
        self.progressbar.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.status_label = ttk.Label(self.progress_frame, text="", anchor="w")
        self.status_label.pack(side="right")

        # Selection toolbar.
        buttons = ttk.Frame(parent, padding=(8, 2))
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Select All", command=self._select_all).pack(side="left", padx=4)
        ttk.Button(buttons, text="Deselect All", command=self._deselect_all).pack(side="left", padx=4)
        ttk.Button(buttons, text="Expand All", command=self._expand_all).pack(side="left", padx=(12, 4))
        ttk.Button(buttons, text="Collapse All", command=self._collapse_all).pack(side="left", padx=4)
        ttk.Button(buttons, text="Select New", command=self._select_new).pack(side="left", padx=(12, 4))
        ttk.Button(buttons, text="Select Updates", command=self._select_updates).pack(side="left", padx=4)
        self.removed_btn = ttk.Menubutton(buttons, text="Files to delete \u25be")
        self._removed_menu = tk.Menu(self.removed_btn, tearoff=0)
        self._removed_menu.add_command(
            label="Select files to delete",
            command=lambda: self._select_removed(self._visible_removed_iids()))
        self._removed_menu.add_command(
            label="Move to _removed folder\u2026",
            command=lambda: self._removed_action("move", self._visible_removed_iids()))
        self._removed_menu.add_command(
            label="Delete permanently\u2026",
            command=lambda: self._removed_action("delete", self._visible_removed_iids()))
        self.removed_btn.configure(menu=self._removed_menu)
        self.removed_btn.pack(side="left", padx=(12, 4))

        # Download actions: grouped left (download) and right (control).
        # Packed to the bottom before the tree so it keeps its height in small windows.
        actions = ttk.Frame(parent, padding=(8, 4))
        actions.pack(side="bottom", fill="x")
        ttk.Separator(parent).pack(side="bottom", fill="x", padx=8)
        self.dl_new_btn = ttk.Button(actions, text="Download New",
                                     command=lambda: self._start_action(ACTION_NEW))
        self.dl_new_btn.pack(side="left")
        self.updates_btn = ttk.Button(actions, text="Download Updates",
                                      command=lambda: self._start_action(ACTION_UPDATES))
        self.updates_btn.pack(side="left", padx=4)
        self.dl_all_btn = ttk.Button(actions, text="Download All",
                                     command=lambda: self._start_action(ACTION_ALL))
        self.dl_all_btn.pack(side="left", padx=4)
        self.start_btn = ttk.Button(actions, text="Download Selected", command=self.start)
        self.start_btn.pack(side="left", padx=(12, 4))
        self.failures_btn = ttk.Button(actions, text="Failed",
                                       command=self._show_failures, state="disabled")
        self.failures_btn.pack(side="right")
        self.retry_btn = ttk.Button(actions, text="Retry failed",
                                    command=self._retry_failed, state="disabled")
        self.retry_btn.pack(side="right", padx=4)
        self.resume_btn = ttk.Button(actions, text="Resume", command=self.resume_download,
                                     state="disabled")
        self.resume_btn.pack(side="right", padx=4)
        self.stop_btn = ttk.Button(actions, text="Stop", command=self._request_stop,
                                   state="disabled")
        self.stop_btn.pack(side="right", padx=4)

        # Discovered files, grouped into collapsible folders.
        frame = ttk.LabelFrame(parent, text="Files Found  (click to toggle, "
                                            "Shift+click for a range)", padding=4)
        frame.pack(fill="both", expand=True, padx=8, pady=(4, 0))

        self.tree = ttk.Treeview(frame, columns=TREE_COLUMNS, show="tree headings",
                                 height=8, selectmode="browse")
        self.tree.heading("#0", text="File", command=lambda: self._sort_by("name"))
        # File stretches with the window but stays manually resizable; every other
        # column is resizable too (small minimum, no fixed lock). Widths persist.
        self.tree.column("#0", width=DEFAULT_COLUMN_WIDTHS["#0"], minwidth=MIN_FILE_WIDTH,
                         anchor="w", stretch=True)
        for column in TREE_COLUMNS:
            anchor = {"sel": "center", "update": "center", "modified": "center",
                      "local_date": "center", "size": "e", "local_size": "e"}.get(column, "w")
            self.tree.heading(column, text=TREE_COLUMN_LABELS[column],
                              command=lambda c=column: self._sort_by(c))
            self.tree.column(column, width=DEFAULT_COLUMN_WIDTHS[column],
                             minwidth=MIN_COLUMN_WIDTH, anchor=anchor, stretch=False)

        self.tree.tag_configure(PENDING, background="#dbeafe", foreground="#123a75")
        self.tree.tag_configure(EXCLUDED, background="#ffffff", foreground="#9ca3af")
        self.tree.tag_configure("downloading", foreground="#003d99", background="#bfdbfe")
        self.tree.tag_configure("done", foreground="#047857")
        self.tree.tag_configure("skipped", foreground="#6b7280")
        self.tree.tag_configure("failed", foreground="#b91c1c")
        self.tree.tag_configure("removed", foreground="#9a3412", background="#ffedd5")
        self._column_visible = {
            column: tk.BooleanVar(value=column not in DEFAULT_HIDDEN_COLUMNS)
            for column in ("local_size", "modified", "local_date", "local", "tags",
                           "local_path")
        }
        self._apply_display_columns()

        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<Button-3>", self._show_tree_menu)

        # Persistent one-line status bar.
        self.status_bar = ttk.Frame(self.bottom, padding=(10, 2))
        self.status_bar.pack(fill="x")
        self.state_label = ttk.Label(self.status_bar, text="Idle", width=14)
        self.state_label.pack(side="left")
        self.remaining_label = ttk.Label(self.status_bar, text="Files: 0/0", width=16)
        self.remaining_label.pack(side="left", padx=(10, 0))
        self.speed_status_label = ttk.Label(self.status_bar, text="Speed: —", width=20)
        self.speed_status_label.pack(side="left", padx=(10, 0))
        self.eta_label = ttk.Label(self.status_bar, text="ETA: —", width=18)
        self.eta_label.pack(side="left", padx=(10, 0))
        self.allowance_status_label = ttk.Label(self.status_bar, text="")
        self.allowance_status_label.pack(side="right")

        # Row 7.5: session statistics (fixed bottom area)
        self.stats_label = ttk.Label(self.bottom, anchor="w", padding=(10, 2), font=("", 9))
        self.stats_label.pack(fill="x")

        # Row 8: aggregate speed
        self.total_speed = ttk.Label(self.bottom, anchor="w", padding=(10, 2),
                                     font=("", 10, "bold"))
        self.total_speed.pack(fill="x")

        # Row 9: log with its own scrollbar
        log_frame = ttk.Frame(self.bottom, padding=(8, 2, 8, 6))
        log_frame.pack(fill="x")
        self.log = tk.Text(log_frame, height=5, state="disabled", wrap="word")
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")
        self.log.bind("<Button-3>", self._show_log_menu)

        for widget in (self.site_choice, self.url, self.load_btn, self.out,
                       self.filt, self.main_regions_entry, self.main_languages_entry,
                       self.tree, self.log):
            widget.configure(takefocus=True)

        def pair_labels(parent: tk.Misc) -> None:
            children = parent.winfo_children()
            for index, child in enumerate(children):
                if child.winfo_class() == "TLabel":
                    for following in children[index + 1:]:
                        if following.winfo_class() in ("TEntry", "TSpinbox",
                                                       "TCombobox"):
                            child.bind("<Button-1>",
                                       lambda _event, target=following: target.focus_set())
                            break
                pair_labels(child)

        pair_labels(self.content)

        self._bind_window_scrolling()
        self._bind_shortcuts()

    def _bind_window_scrolling(self) -> None:
        """Route wheel events on the background/controls to the window scroll."""
        skip = {self.tree, self.log}
        own_scrollers = {"TEntry", "TSpinbox", "TCombobox", "TScrollbar"}

        def walk(widget: tk.Misc) -> None:
            for child in widget.winfo_children():
                if child in skip:
                    continue
                if child.winfo_class() in own_scrollers:
                    continue
                child.bind("<MouseWheel>", self._on_mousewheel, add="+")
                walk(child)

        self.canvas.bind("<MouseWheel>", self._on_mousewheel, add="+")
        walk(self.content)

    def _sync_scrollregion(self, _event: tk.Event | None = None) -> None:
        width = self.canvas.winfo_width()
        height = max(self.canvas.winfo_height(), self.content.winfo_reqheight())
        self.canvas.itemconfigure(self._content_window, width=width, height=height)
        self.canvas.configure(scrollregion=(0, 0, width, height))

    def _on_mousewheel(self, event: tk.Event) -> str | None:
        """Scroll the window; the tree and log keep their own scrollbars."""
        if self.content.winfo_reqheight() <= self.canvas.winfo_height():
            return None
        delta = int(event.delta)
        steps = int(-delta / 120) if delta else 0
        if steps == 0:
            steps = -1 if delta > 0 else 1
        self.canvas.yview_scroll(steps, "units")
        return "break"

    def _copy_to_clipboard(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)

    def _focus_is_text_input(self) -> bool:
        widget = self.root.focus_get()
        return bool(widget) and widget.winfo_class() in {
            "TEntry", "TSpinbox", "TCombobox", "Entry", "Spinbox", "Text"}

    def _bind_shortcuts(self) -> None:
        bindings = {
            "<F5>": self._shortcut_load,
            "<Control-r>": self._shortcut_load,
            "<Control-d>": self._shortcut_download,
            "<Escape>": self._shortcut_stop,
            "<Control-a>": self._shortcut_select_all,
            "<Control-Shift-A>": self._shortcut_deselect_all,
            "<Control-Shift-I>": self._shortcut_invert,
            "<Control-Shift-U>": self._shortcut_select_changed,
            "<Control-Shift-D>": self._shortcut_download_updates,
            "<Control-Shift-R>": self._shortcut_resume,
            "<Control-e>": self._shortcut_expand_all,
            "<Control-Shift-E>": self._shortcut_collapse_all,
            "<Control-l>": self._shortcut_focus_url,
            "<Control-f>": self._shortcut_focus_filter,
            "<Control-o>": self._shortcut_browse,
            "<Control-c>": self._shortcut_copy_url,
            "<Control-q>": self._shortcut_quit,
            "<F1>": self._shortcut_help,
            "<F9>": self._shortcut_rss,
        }
        for sequence, handler in bindings.items():
            self.root.bind(sequence, handler)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Delete>", self._on_tree_delete)

    def _shortcut_load(self, _event: tk.Event | None = None) -> str:
        self.load()
        return "break"

    def _shortcut_download(self, _event: tk.Event | None = None) -> str:
        self.start()
        return "break"

    def _shortcut_download_updates(self, _event: tk.Event | None = None) -> str:
        self.start_updates()
        return "break"

    def _shortcut_resume(self, _event: tk.Event | None = None) -> str:
        self.resume_download()
        return "break"

    def _shortcut_stop(self, _event: tk.Event | None = None) -> str:
        self._request_stop()
        return "break"

    def _shortcut_select_all(self, _event: tk.Event | None = None) -> str | None:
        if self._focus_is_text_input():
            return None
        self._select_all()
        return "break"

    def _shortcut_deselect_all(self, _event: tk.Event | None = None) -> str | None:
        if self._focus_is_text_input():
            return None
        self._deselect_all()
        return "break"

    def _shortcut_invert(self, _event: tk.Event | None = None) -> str:
        self._invert_selection()
        return "break"

    def _shortcut_select_changed(self, _event: tk.Event | None = None) -> str:
        self._select_changed()
        return "break"

    def _shortcut_expand_all(self, _event: tk.Event | None = None) -> str:
        self._expand_all()
        return "break"

    def _shortcut_collapse_all(self, _event: tk.Event | None = None) -> str:
        self._collapse_all()
        return "break"

    def _shortcut_focus_url(self, _event: tk.Event | None = None) -> str:
        self.url.focus_set()
        self.url.selection_range(0, "end")
        return "break"

    def _shortcut_focus_filter(self, _event: tk.Event | None = None) -> str:
        self.filt.focus_set()
        self.filt.selection_range(0, "end")
        return "break"

    def _shortcut_browse(self, _event: tk.Event | None = None) -> str:
        self.pick_out()
        return "break"

    def _shortcut_copy_url(self, _event: tk.Event | None = None) -> str | None:
        if self.root.focus_get() is not self.tree:
            return None
        iid = self.tree.focus()
        if iid and not self._is_folder(iid):
            self._copy_to_clipboard(iid)
            return "break"
        return None

    def _shortcut_quit(self, _event: tk.Event | None = None) -> str:
        self._on_close()
        return "break"

    def _shortcut_help(self, _event: tk.Event | None = None) -> str:
        self._show_shortcuts()
        return "break"

    def _shortcut_rss(self, _event: tk.Event | None = None) -> str:
        self._start_rss_check("")
        return "break"

    def _has_auth_session(self) -> bool:
        if self.login_cookie:
            return True
        path = self.cookies_entry.get().strip()
        return bool(path and Path(path).is_file())

    def _site_limit(self, site) -> int:  # noqa: ANN001
        return self.server_limits.get(site.id, site.daily_limit)

    def _allowance_text(self, site) -> str:  # noqa: ANN001
        limit = self._site_limit(site)
        if not limit:
            return ""
        used = self.limits.used(site.id)
        remaining = max(0, limit - used)
        return (f"{site.name}: {used}/{limit} download(s) in the last "
                f"24 h ({remaining} left).")

    def _on_site_selected(self, _event: tk.Event | None = None) -> None:
        index = self.site_choice.current()
        if not 0 <= index < len(SITES):
            return
        site = SITES[index]
        self.url.delete(0, "end")
        self.url.insert(0, site.public_start)
        if site.needs_auth and not self._has_auth_session():
            self._append(f"{site.name} downloads require signing in (Login\u2026) or "
                         "a cookies.txt export.")
        allowance = self._allowance_text(site)
        if allowance:
            self._append(allowance)
            self.status_label.configure(text=allowance)
        self._update_account_indicator()

    def _current_site(self):  # noqa: ANN201 - returns sites.Site
        site = site_for_url(clean_url(self.url.get()))
        if site is not None:
            return site
        index = self.site_choice.current()
        if 0 <= index < len(SITES):
            return SITES[index]
        return DEFAULT_SITE

    def _sync_site_choice(self, site) -> None:  # noqa: ANN001
        try:
            self.site_choice.current(SITES.index(site))
        except ValueError:
            pass

    def _append(self, message: str) -> None:
        logging.getLogger("rdownloader").info(message)
        self.log.configure(state="normal")
        self.log.insert("end", message + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _registry(self) -> DoneRegistry:
        return DoneRegistry(normalize_user_path(self.out.get().strip() or "."))

    @staticmethod
    def _number(entry: ttk.Entry, default: float = 0.0) -> float:
        try:
            return float(entry.get().strip() or default)
        except (TypeError, ValueError):
            return default

    def _opts(self) -> Options:
        return Options(
            output=normalize_user_path(self.out.get().strip() or "."),
            recursive=self.rec.get(),
            workers=max(1, int(self.workers.get())),
            scan_workers=8,
            filter_exts=tuple(ext.strip() for ext in self.filt.get().split(",") if ext.strip()),
            resume=True,
            check_size=self.skip.get(),
            timeout=60,
            token=DEFAULT_TOKEN,
            list_only=False,
            live_bar=False,
            quiet=True,
            progress_cb=self._on_progress,
            checksum_index=self.load_checksums(),
            bandwidth_limit=max(0.0, self._number(self.limit_rate)) * 1024,
            max_transfer_time=max(0.0, self._number(self.max_transfer_entry)),
            host_request_rate_limit=max(0.0, self._number(self.host_rate_entry)),
            scan_cache_max_age_hours=max(0.0, self._number(self.cache_age, 24.0)),
            fetch_sizes=self.fetch_sizes.get(),
            trust_dates=self.trust_dates.get(),
            match_by_name=self.match_by_name.get(),
            content_check=self.content_check.get(),
            detect_removed=self.detect_removed.get(),
            proxy=self.proxy_entry.get().strip(),
            cookies_path=self.cookies_entry.get().strip(),
            cookie_header=self.login_cookie,
            regions=tuple(part.strip() for part in
                          self.regions_entry.get().split(",") if part.strip()),
            languages=tuple(part.strip() for part in
                            self.languages_entry.get().split(",") if part.strip()),
        )

    def _reset_progress(self) -> None:
        registry = self._registry()
        if registry.reset():
            self._append("Progress reset. All files will be re-downloaded.")
        else:
            messagebox.showinfo(APP_NAME, "No progress file found.")

    def load_checksums(self, show: bool = False) -> ChecksumIndex | None:
        text = self.checksum_entry.get().strip()
        if not text:
            self._checksums_cache = None
            return None
        if self._checksums_cache and self._checksums_cache[0] == text:
            return self._checksums_cache[1]
        try:
            index = ChecksumIndex.load(normalize_user_path(text))
        except ChecksumError as error:
            self._checksums_cache = None
            if show:
                messagebox.showerror(APP_NAME,
                                     f"Could not read the checksum manifest:\n{error}")
            return None
        self._checksums_cache = (text, index)
        if show:
            self._append(f"Loaded {len(index):,} checksum(s) from {text}.")
        return index

    def _checksums_ready(self) -> bool:
        """Validate a typed manifest path before a download starts."""
        if not self.checksum_entry.get().strip():
            return True
        return self.load_checksums(show=True) is not None

    def _compare_local_path(self, url: str, base_url: str) -> Path:
        text = self.compare_entry.get().strip()
        if text:
            return path_in(normalize_user_path(text), url, base_url)
        return (normalize_user_path(self.out.get().strip() or ".")
                / local_path_for(url, base_url))

    def _tree_folder_scope(self) -> str:
        for iid in self.tree.selection():
            if self._is_folder(iid):
                return iid
        focus = self.tree.focus()
        return focus if focus and self._is_folder(focus) else ""

    def recompare_all(self) -> None:
        """Compare the selected remote folder (or whole scan) with a local folder."""
        if self._comparing:
            messagebox.showinfo(APP_NAME, "A comparison is already running.")
            return
        if not self._iid_by_name:
            messagebox.showinfo(APP_NAME, "Load a scan first.")
            return
        base = self._scan_base_url or clean_url(self.url.get())
        compare_text = self.compare_entry.get().strip()
        if compare_text:
            compare_text = str(normalize_user_path(compare_text))
        output = str(normalize_user_path(self.out.get().strip() or "."))
        target = compare_text or output
        root_error = self._compare_root_error(Path(target))
        if root_error is not None:
            message = f"Compare folder not reachable: {target}: {root_error}"
            self._append(message)
            self.status_label.configure(text=message)
            messagebox.showerror(APP_NAME, message)
            return

        folder_iid = self._tree_folder_scope() if compare_text else ""
        if folder_iid:
            urls = list(self._descendant_files(folder_iid))
            prefix = folder_iid[len(FOLDER_PREFIX):]
            scope = f"folder '{self.tree.item(folder_iid, 'text')}'"
        else:
            urls = list(self._iid_by_name.values())
            prefix = ""
            scope = "whole scan"
        if not urls:
            messagebox.showinfo(APP_NAME, "The selected folder contains no files.")
            return

        self._comparing = True
        self.compare_btn.configure(state="disabled")
        self._content_checked.clear()
        self._begin_compare(len(urls), target)
        self._mark_urls_pending(urls)
        self._append(f"Scope: {scope}, {len(urls):,} file(s).")
        threading.Thread(
            target=self._recompare_worker,
            args=(urls, base, compare_text, output, prefix,
                  {url: self._file_remote_date.get(url) for url in urls},
                  {url: self._file_remote_size.get(url) for url in urls},
                  self.trust_dates.get(), self.match_by_name.get(),
                  self.detect_removed.get(), self._filter_exts(),
                  self.content_check.get()),
            daemon=True,
        ).start()

    def _recompare_worker(self, urls: list[str], base: str, compare_text: str,
                          output: str, prefix: str,
                          dates: dict[str, date | None],
                          sizes: dict[str, int | None],
                          trust_dates: bool = False,
                          match_by_name: bool = True,
                          detect_removed: bool = False,
                          filter_exts: tuple[str, ...] = (),
                          content_check: bool = False) -> None:
        results: list[tuple[str, str, date | None, int | None, int | None, str]] = []
        total = len(urls)
        step = max(1, total // 200)
        root = Path(compare_text or output)
        index = LocalFileIndex()
        name_cache: list[NameIndex] = []
        scanned = self._scanned_folder_keys

        def name_getter() -> NameIndex:
            if not name_cache:
                name_cache.append(self._name_index_for(root))
            return name_cache[0]

        matched_by_name: list[str] = []
        matched_paths: list[Path] = []
        resolutions: list[LocalResolution] = []
        ignored = 0
        self.q.put((EV_COMPARE_PROGRESS, (0, total)))
        for index_number, url in enumerate(urls, 1):
            # Output mode maps through the site's top folder; compare mode
            # uses the resolver's default <root>/<mirrored path>.
            mapped = None if compare_text else Path(output) / local_path_for(url, base)
            resolution = resolve_local_file(
                url, base, root, sizes.get(url), index=index,
                name_index=name_getter if match_by_name else None,
                scope_prefix=prefix or None, mapped=mapped,
                legacy_root=Path(output), scanned_folders=scanned)
            resolutions.append(resolution)
            local_stat = resolution.stat
            if resolution.path is not None:
                local_path = resolution.path
            else:
                local_path = mapped or root.joinpath(
                    *display_path_for(url, base).split("/"))
            if resolution.how == HOW_BY_NAME:
                matched_by_name.append(url)
            status, local_date, local_size = compare_stat(
                dates.get(url), sizes.get(url), local_stat, trust_dates)
            if status == SIZE_DIFF:
                status = UPDATE
            if ignored_date_change(dates.get(url), sizes.get(url), local_stat,
                                   trust_dates):
                ignored += 1
            needs_content = (
                content_check and status == UPDATE and sizes.get(url) is not None
                and local_size is not None and sizes.get(url) != local_size
                and is_archive_pair(local_path, url))
            results.append((url, status, local_date, local_size,
                            sizes.get(url), str(local_path), None, False,
                            not needs_content, _local_note(resolution)))
            matched_paths.append(local_path)
            matched_paths.extend(resolution.candidates)
            if index_number == total or index_number % step == 0:
                self.q.put((EV_COMPARE_PROGRESS, (index_number, total)))
        self._report_index_errors(index)
        self.q.put((EV_LOG, summarize(resolutions).line()))

        removed_files: list[RemovedFile] = []
        display_root = root
        display_prefix = prefix if compare_text else ""
        if detect_removed:
            if not compare_text:
                # Output mode: the scan's top folder lives at output/<mapped base>.
                display_root = Path(output) / local_path_for(
                    base.rstrip("/") + "/_probe", base).parent
            # Only the local folders of the scanned remote folders are checked.
            removed_files = find_removed(
                root,
                scope_folders(Path(display_root),
                              (remote_folder_parts(url, base) for url in urls)),
                matched_paths,
                accept=lambda name: not filter_exts or name.lower().endswith(filter_exts))
        self.q.put((EV_COMPARE, {"results": results,
                                 "target": compare_text or output,
                                 "ignored": ignored,
                                 "matched_by_name": matched_by_name,
                                 "removed": removed_files,
                                 "removed_root": str(root),
                                 "display_root": str(display_root),
                                 "display_prefix": display_prefix}))

    def _set_bar(self, done: float, total: float, finished: bool = False) -> float:
        """Drive the main bar from done/total; returns the displayed fraction."""
        fraction = self._progress.fraction(done, total, finished=finished)
        try:
            self.progressbar.configure(mode="determinate", maximum=100,
                                       value=round(fraction * 100, 2))
        except tk.TclError:
            pass
        return fraction

    def _begin_compare(self, total: int, target: str) -> None:
        self._progress.reset()
        self._set_bar(0, total)
        self.status_label.configure(text=f"Comparing 0/{total:,}\u2026")
        self._append(f"Comparing {total:,} file(s) with {target} \u2026")

    def _on_compare_progress(self, done: int, total: int) -> None:
        self._set_bar(done, total)
        percent = (done / total * 100) if total else 100.0
        self.status_label.configure(
            text=f"Comparing {done:,}/{total:,} ({percent:.0f}%)\u2026")

    def _on_load_progress(self, done: int, total: int, label: str) -> None:
        self._set_bar(done, total)
        percent = (done / total * 100) if total else 100.0
        self.status_label.configure(
            text=f"{label} {done:,}/{total:,} ({percent:.0f}%)\u2026")

    def _ask_compare_folder(self, folder_iid: str) -> None:
        """Pick a local folder and compare a remote folder (with size checks)."""
        if self._comparing:
            messagebox.showinfo(APP_NAME, "A comparison is already running.")
            return
        if not self._iid_by_name:
            messagebox.showinfo(APP_NAME, "Load a scan first.")
            return
        urls = list(self._descendant_files(folder_iid))
        if not urls:
            messagebox.showinfo(APP_NAME, "That remote folder contains no files.")
            return
        chosen = filedialog.askdirectory(
            title="Choose the local folder to compare with",
            initialdir=self.compare_entry.get() or self.out.get() or ".")
        if not chosen:
            return
        chosen = str(normalize_user_path(chosen))
        error = self._compare_root_error(Path(chosen))
        if error is not None:
            message = f"Compare folder not reachable: {chosen}: {error}"
            self._append(message)
            self.status_label.configure(text=message)
            messagebox.showerror(APP_NAME, message)
            return

        prefix = folder_iid[len(FOLDER_PREFIX):] if folder_iid else ""
        base = self._scan_base_url or clean_url(self.url.get())
        dates = {url: self._file_remote_date.get(url) for url in urls}
        sizes = {url: self._file_remote_size.get(url) for url in urls}
        opts = self._opts()
        self._comparing = True
        self.compare_btn.configure(state="disabled")
        self._content_checked.clear()
        self._begin_compare(len(urls), chosen)
        self._mark_urls_pending(urls)
        threading.Thread(
            target=self._compare_folder_worker,
            args=(chosen, urls, prefix, base, dates, sizes, opts),
            daemon=True,
        ).start()

    def _compare_folder_worker(self, local_dir: str, urls: list[str], prefix: str,
                               base: str, dates: dict[str, date | None],
                               sizes: dict[str, int | None],
                               opts: Options) -> None:
        client = _client_class()(opts)
        results: list[tuple[str, str, date | None, int | None, int | None, str]] = []
        total = len(urls)
        step = max(1, total // 200)
        self.q.put((EV_COMPARE_PROGRESS, (0, total)))
        index = LocalFileIndex()
        index_lock = threading.Lock()
        name_lock = threading.Lock()
        name_cache: list[NameIndex] = []
        resolved: dict[str, LocalResolution] = {}
        scanned = self._scanned_folder_keys
        content_cache = (SignatureCache(content_cache_path(self.cache_dir, base))
                         if opts.content_check else None)

        def name_getter() -> NameIndex:
            with name_lock:
                if not name_cache:
                    name_cache.append(self._name_index_for(Path(local_dir)))
                return name_cache[0]

        def compare_one(url: str):
            remote_size = sizes.get(url)
            if remote_size is None:
                try:
                    remote_size = client.remote_size(url)
                except Exception:  # noqa: BLE001 - size is optional
                    remote_size = None
            resolution = resolve_local_file(
                url, base, Path(local_dir), remote_size, index=index,
                name_index=name_getter if opts.match_by_name else None,
                scope_prefix=prefix or None, legacy_root=Path(local_dir),
                lock=index_lock, scanned_folders=scanned)
            resolved[url] = resolution
            local_path = resolution.path or Path(local_dir).joinpath(
                *display_path_for(url, base).split("/"))
            status, local_date, local_size = compare_stat(
                dates.get(url), remote_size, resolution.stat, opts.trust_dates)
            if status == SIZE_DIFF:
                status = UPDATE
            detail = None
            content_attempted = False
            remote_date = dates.get(url)
            needs_content = (
                content_cache is not None and status == UPDATE
                and remote_size is not None and local_size is not None
                and remote_size != local_size
                and is_archive_pair(local_path, url))
            if needs_content:
                try:
                    status, detail = check_update(
                        client, content_cache, url=url, remote_size=remote_size,
                        remote_date=remote_date.isoformat() if remote_date else None,
                        local_path=Path(local_path), local_size=local_size)
                    content_attempted = True
                except Exception as error:  # noqa: BLE001 - keep the Update row
                    self.q.put((EV_LOG, f"[content] {url}: {error}"))
            done = not needs_content or content_attempted
            return (url, status, local_date, local_size, remote_size,
                    str(local_path), detail, content_attempted, done,
                    _local_note(resolution))

        ignored = 0
        compare_failed = 0
        try:
            with cf.ThreadPoolExecutor(max_workers=opts.scan_workers) as pool:
                futures = {pool.submit(compare_one, url): url for url in urls}
                for index_number, future in enumerate(cf.as_completed(futures), 1):
                    try:
                        result = future.result()
                        results.append(result)
                        if ignored_date_change(dates.get(result[0]), result[4],
                                               resolved[result[0]].stat,
                                               opts.trust_dates):
                            ignored += 1
                    except Exception as error:  # noqa: BLE001
                        compare_failed += 1
                        self.q.put((EV_LOG, f"[compare] {futures[future]} failed: {error}"))
                    if index_number == total or index_number % step == 0:
                        self.q.put((EV_COMPARE_PROGRESS, (index_number, total)))
                    if index_number % 100 == 0:
                        self.q.put((EV_LOG, f"[compare] {index_number:,}/{total:,} file(s)\u2026"))
        finally:
            if content_cache is not None:
                content_cache.flush()

        matched_by_name = [url for url, item in resolved.items()
                           if item.how == HOW_BY_NAME]
        self._report_index_errors(index)
        self.q.put((EV_LOG, summarize(resolved.values()).line()))
        removed_files: list[RemovedFile] = []
        if opts.detect_removed and not compare_failed:
            keep = [Path(row[5]) for row in results]
            for item in resolved.values():
                keep.extend(item.candidates)
            removed_files = find_removed(
                Path(local_dir),
                scope_folders(Path(local_dir), (remote_folder_parts(url, base) for url in urls)),
                keep, accept=opts.ext_allowed)
        elif opts.detect_removed:
            self.q.put((EV_LOG, "Removed-file detection skipped: some files could "
                                "not be compared."))
        self.q.put((EV_COMPARE, {"results": results, "target": local_dir,
                                 "ignored": ignored,
                                 "matched_by_name": matched_by_name,
                                 "removed": removed_files,
                                 "removed_root": local_dir,
                                 "display_root": local_dir,
                                 "display_prefix": prefix}))

    def _apply_comparison(self, payload, notify: bool = True) -> None:  # noqa: ANN001
        if isinstance(payload, list):
            payload = {"results": payload, "target": ""}
        self._comparing = False
        self.compare_btn.configure(state="normal")
        if "error" in payload:
            self.status_label.configure(text="Comparison failed.")
            self._append(f"Comparison failed: {payload['error']}")
            return

        results = payload.get("results", [])
        target = payload.get("target", "")
        ignored = int(payload.get("ignored", 0) or 0)
        matched_urls = set(payload.get("matched_by_name") or [])
        removed = list(payload.get("removed") or [])
        base = self._scan_base_url or clean_url(self.url.get())

        self._clear_removed_rows()
        self._repacked_paths.clear()
        normalized = []
        compare_rows: list[tuple] = []
        done_urls: list[str] = []
        for row in results:
            url, status, local_date, local_size, remote_size, local_path = row[:6]
            detail = row[6] if len(row) > 6 else None
            attempted = bool(row[7]) if len(row) > 7 else False
            local_note = row[9] if len(row) > 9 else None
            if attempted:
                self._content_checked.add(url)
            if status == SIZE_DIFF:
                status = UPDATE
            if detail == REPACKED:
                self._file_content[url] = detail
                self._repacked_paths.add(str(local_path))
            else:
                self._file_content.pop(url, None)
            normalized.append((url, status, local_date, local_size,
                               remote_size, local_path))
            self._file_update[url] = status
            self._file_remote_size[url] = remote_size
            self._file_local_path[url] = Path(local_path)
            self._file_local_size[url] = local_size
            self._file_local_date[url] = local_date
            if local_note is not None:
                self._set_file_local_note(url, local_note)
            if len(row) > 8:
                done = bool(row[8])
            else:
                done = True  # legacy/test rows are already final
            if done:
                done_urls.append(url)
            else:
                self._mark_url_pending(url)
            if self.tree.exists(url):
                self.tree.set(url, "local_size",
                              human_bytes(local_size) if local_size is not None else "")
                self.tree.set(url, "local_path", self._local_path_text(
                    Path(local_path), url in matched_urls))
                if remote_size is not None:
                    self.tree.set(url, "size", human_bytes(remote_size))
            remote_date = self._file_remote_date.get(url)
            compare_rows.append((
                status, display_path_for(url, base), remote_size, local_path,
                local_size, remote_date.isoformat() if remote_date else "",
                local_date.isoformat() if local_date else ""))
        results = normalized
        self._clear_urls_pending(done_urls)
        for url, *_rest in results:
            self._display_file_status(url)

        self._insert_removed_rows(removed, payload)
        for item in removed:
            compare_rows.append((REMOVED, "", "", str(item.path), item.size, "",
                                 item.local_date.isoformat()))
        self._compare_rows = compare_rows
        self._maybe_start_content_check()

        self._rebuild_folder_summaries()
        counts = {NEW: 0, UPDATE: 0, CURRENT: 0, REMOVED: len(removed)}
        for url, status, *_rest in results:
            if self._is_url_pending(url):
                continue
            counts[status] = counts.get(status, 0) + 1
        self._apply_change_filter()
        self._set_bar(1, 1, finished=True)
        compare_line = self._compare_summary(counts, ignored)
        summary = (f"Compared {len(results):,} file(s) with "
                   f"{target or 'local folder'} — {compare_line}")
        if removed:
            summary += f" | To delete: {len(removed):,} (not deleted)"
        self.status_label.configure(text=summary)
        self._append(compare_line)
        self._append_date_note(ignored)
        matched_by_name = payload.get("matched_by_name") or []
        if matched_by_name:
            self._append(f"{len(matched_by_name):,} matched by name in other "
                         "folders.")
        if removed:
            self._append(f"{len(removed):,} file(s) are on disk but not on the server. "
                         "Nothing was moved or deleted; use a Removed row's right-click "
                         "menu or the Removed files menu.")
        changed = [row for row in results if row[1] != CURRENT]
        lines = [(row[1], display_path_for(row[0], base), row[3], row[4])
                 for row in changed]
        lines += [(REMOVED, item.relative, item.size, None) for item in removed]
        for status, text, local_size, remote_size in lines[:20]:
            detail = ""
            if status == UPDATE and local_size is not None and remote_size is not None:
                detail = (f" (local {human_bytes(local_size)}, "
                          f"server {human_bytes(remote_size)})")
            elif status == REMOVED:
                detail = " (on disk, not on server)"
            self._append(f"  {status:<13} {text}{detail}")
        if len(lines) > 20:
            self._append(f"  … and {len(lines) - 20:,} more changed file(s).")
        if notify and changed:
            self._show_compare_results(summary, changed)

    # ----------------------------------------------------------------- removed
    def _local_path_text(self, path: Path, by_name: bool) -> str:
        return f"{path} (matched by name)" if by_name else str(path)

    def _filter_exts(self) -> tuple[str, ...]:
        """The scan's extension filter, lower-cased (empty = all files)."""
        return tuple(ext.strip().lower() for ext in self.filt.get().split(",")
                     if ext.strip())

    def _clear_removed_rows(self) -> None:
        for iid in list(self._removed_files):
            if self.tree.exists(iid):
                self.tree.delete(iid)
        self._removed_files.clear()

    def _insert_removed_rows(self, files: list[RemovedFile], payload: dict) -> None:
        """Show local files to delete under their folders (never selectable).

        Only files in a folder that a scanned remote folder maps to get a row.
        A file whose folder has no row in the tree is skipped, so a local-only
        folder can never appear in the list.
        """
        removed_root = payload.get("removed_root") or ""
        self._removed_root = Path(removed_root) if removed_root else None
        display_root = Path(payload.get("display_root") or removed_root or ".")
        prefix_parts = [part for part in str(payload.get("display_prefix") or "").split("/")
                        if part]
        for item in files:
            if path_key(item.path) in self._removed_hidden_keys:
                continue
            try:
                parts = prefix_parts + list(item.path.relative_to(display_root).parts)
            except ValueError:
                parts = prefix_parts + [item.path.name]
            if not parts:
                continue
            folder_parts = parts[:-1]
            parent = FOLDER_PREFIX + "/".join(folder_parts) if folder_parts else ""
            if folder_parts and not self.tree.exists(parent):
                continue  # not a scanned remote folder: never listed
            iid = REMOVED_IID_PREFIX + str(item.path)
            values = {
                "sel": "", "size": "", "local_size": human_bytes(item.size),
                "modified": "", "local_date": item.local_date.isoformat(),
                "local": "none", "tags": "", "update": TO_DELETE_TEXT,
                "status": "Not on server", "local_path": str(item.path),
            }
            self._removed_files[iid] = item
            self.tree.insert(parent, "end", iid=iid, text=parts[-1],
                             values=tuple(values[column] for column in TREE_COLUMNS),
                             tags=("removed",))

    def _removed_iids_under(self, iid: str) -> list[str]:
        """Removed rows at or below *iid* (``""`` = whole tree), in tree order."""
        if iid.startswith(REMOVED_IID_PREFIX):
            return [iid] if iid in self._removed_files else []
        found: list[str] = []

        def walk(parent: str) -> None:
            for child in self.tree.get_children(parent):
                if child.startswith(REMOVED_IID_PREFIX):
                    if child in self._removed_files:
                        found.append(child)
                elif self._is_folder(child):
                    walk(child)

        walk(iid)
        return found

    def _visible_removed_iids(self) -> list[str]:
        """Removed rows not hidden with Keep; the toolbar actions use only these."""
        return [iid for iid, item in self._removed_files.items()
                if path_key(item.path) not in self._removed_hidden_keys]

    def _forget_removed(self, iids: list[str]) -> None:
        for iid in iids:
            if self.tree.exists(iid):
                self.tree.delete(iid)
            self._removed_files.pop(iid, None)
        self._rebuild_folder_summaries()

    def _select_removed(self, iids: list[str]) -> None:
        """Highlight the files to delete in the tree (they are never ticked)."""
        shown = [iid for iid in iids if self.tree.exists(iid)]
        if not shown:
            messagebox.showinfo(APP_NAME, "There are no files to delete.")
            return
        self.tree.selection_set(shown)
        self.tree.see(shown[0])
        self._append(f"Selected {len(shown):,} file(s) to delete (not ticked for download).")

    def _show_removed_list(self, iids: list[str], title: str = "Files to delete") -> None:
        """Dialog listing the files to delete, with the same actions as the menu."""
        items = [(iid, self._removed_files[iid]) for iid in iids
                 if iid in self._removed_files
                 and path_key(self._removed_files[iid].path) not in self._removed_hidden_keys]
        if not items:
            messagebox.showinfo(APP_NAME, "There are no files to delete here.")
            return
        listed = [iid for iid, _ in items]
        files = [item for _, item in items]
        count, size = totals(files)
        window = tk.Toplevel(self.root)
        window.title(f"{APP_NAME} - {title}")
        window.transient(self.root)
        ttk.Label(window, padding=(10, 8), wraplength=620, justify="left", text=(
            f"{count:,} file(s) on disk with no match on the server "
            f"({human_bytes(size)}). Nothing is deleted or moved until you confirm.")
        ).pack(fill="x")
        frame = ttk.Frame(window, padding=(10, 0))
        frame.pack(fill="both", expand=True)
        listing = ttk.Treeview(frame, columns=("size", "date", "path"), show="headings",
                               height=12, selectmode="extended")
        listing.heading("size", text="Local size")
        listing.heading("date", text="Local date")
        listing.heading("path", text="Path")
        listing.column("size", width=100, minwidth=40, anchor="e", stretch=False)
        listing.column("date", width=100, minwidth=40, anchor="center", stretch=False)
        listing.column("path", width=460, minwidth=120, anchor="w", stretch=True)
        for iid, item in items:
            listing.insert("", "end", iid=iid, values=(
                human_bytes(item.size), item.local_date.isoformat(), item.relative))
        scroll = ttk.Scrollbar(frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        listing.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        buttons = ttk.Frame(window, padding=10)
        buttons.pack(fill="x")

        def run(action: str) -> None:
            window.destroy()
            self._removed_action(action, listed)

        def hide() -> None:
            window.destroy()
            self._removed_action("keep", listed)

        ttk.Button(buttons, text="Move to _removed folder…",
                   command=lambda: run("move")).pack(side="left", padx=4)
        ttk.Button(buttons, text="Delete permanently…",
                   command=lambda: run("delete")).pack(side="left", padx=4)
        ttk.Button(buttons, text="Hide from list",
                   command=hide).pack(side="left", padx=4)
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right", padx=4)
        window.protocol("WM_DELETE_WINDOW", window.destroy)

    def _removed_action(self, action: str, iids: list[str]) -> None:
        """Hide, move to _removed, or delete files to delete. Always confirmed."""
        items = [(iid, self._removed_files[iid]) for iid in iids
                 if iid in self._removed_files]
        if not items:
            messagebox.showinfo(APP_NAME, "There are no files to delete here.")
            return
        files = [item for _, item in items]
        count, size = totals(files)
        sample = sample_paths(files)
        if action == "keep":
            for iid, item in items:
                self._removed_hidden_keys.add(path_key(item.path))
                if self.tree.exists(iid):
                    self.tree.detach(iid)
            self._append(f"Hidden {count:,} file(s) to delete for this session "
                         "(still on disk).")
            return
        if action == "move":
            if self._removed_root is None:
                messagebox.showerror(APP_NAME, "The compare folder is unknown; compare again.")
                return
            destination = self._removed_root / REMOVED_FOLDER
            if not messagebox.askyesno(
                    APP_NAME,
                    f"Move {count:,} file(s) ({human_bytes(size)}) into:\n\n"
                    f"{destination}\n\nSample:\n{sample}\n\n"
                    "Nothing is overwritten: a file whose target already exists is "
                    "skipped.\n\nContinue?"):
                return
            outcomes = move_removed(files, self._removed_root, log=self._append)
            self._forget_removed([iid for (iid, _), outcome in zip(items, outcomes)
                                  if outcome.done])
        elif action == "delete":
            if not messagebox.askyesno(
                    APP_NAME,
                    f"Permanently delete {count:,} file(s) ({human_bytes(size)})?\n\n"
                    f"Sample:\n{sample}\n\nThis cannot be undone."):
                return
            if needs_second_confirmation(count) and not messagebox.askyesno(
                    APP_NAME,
                    f"Second confirmation: {count:,} files will be deleted for good. "
                    "Are you sure?"):
                return
            outcomes = delete_removed(files, log=self._append)
            self._forget_removed([iid for (iid, _), outcome in zip(items, outcomes)
                                  if outcome.done])
        else:
            return
        done = sum(1 for outcome in outcomes if outcome.done)
        self._append(f"{action.capitalize()}: {done:,} of {count:,} file(s) to delete done.")
        self.status_label.configure(
            text=f"Files to delete left: {len(self._removed_files):,}.")

    def _export_compare_report(self) -> None:
        if not self._compare_rows:
            messagebox.showinfo(APP_NAME, "Run a compare first; there is no report yet.")
            return
        path = filedialog.asksaveasfilename(
            title="Export compare report", defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")], initialfile="rdownloader-compare.csv")
        if not path:
            return
        try:
            count = write_report(Path(path), self._report_rows())
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not write {path}:\n{error}")
            return
        self._append(f"Compare report written: {count:,} row(s) to {path}.")

    _COLUMN_LABELS = (("local_size", "Local size"), ("modified", "Remote date"),
                      ("local_date", "Local date"), ("local", "Match"),
                      ("tags", "Tags"), ("local_path", "Local path"))

    def _show_column_menu(self, event) -> str:  # noqa: ANN001
        menu = tk.Menu(self.root, tearoff=0)
        for column, label in self._COLUMN_LABELS:
            menu.add_checkbutton(label=label, variable=self._column_visible[column],
                                 command=self._apply_display_columns)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _apply_display_columns(self) -> None:
        shown = tuple(column for column in TREE_COLUMNS
                      if column not in self._column_visible
                      or self._column_visible[column].get())
        self.tree.configure(displaycolumns=shown)

    def _reset_columns(self) -> None:
        """More > Reset columns: default widths, visibility and sort order."""
        for column in TREE_COLUMN_NAMES:
            self.tree.column(column, width=DEFAULT_COLUMN_WIDTHS[column])
        for column, variable in self._column_visible.items():
            variable.set(column not in DEFAULT_HIDDEN_COLUMNS)
        self._tags_auto_hidden = False
        self._apply_display_columns()
        self._update_tags_column(any(self.tree.set(iid, "tags")
                                     for iid in self._iid_by_name.values()))
        self._sort_column = None
        self._apply_change_filter(force=True)
        self._update_headings()
        self._save_settings()
        self._append("Columns reset to their default widths and visibility.")

    def _update_tags_column(self, has_tags: bool) -> None:
        """Hide Tags automatically when nothing in the list carries one.

        The previous visibility is remembered, so Tags comes back as soon as a
        scan contains tagged ROM names without overriding a later user choice.
        """
        variable = self._column_visible["tags"]
        if not has_tags:
            if not getattr(self, "_tags_auto_hidden", False):
                self._tags_before_auto = variable.get()
                self._tags_auto_hidden = True
            variable.set(False)
        elif getattr(self, "_tags_auto_hidden", False):
            self._tags_auto_hidden = False
            variable.set(getattr(self, "_tags_before_auto", True))
        self._apply_display_columns()

    def _append_date_note(self, ignored: int) -> None:
        """One line explaining why same-size files were not re-downloaded."""
        if ignored and not self.trust_dates.get():
            self._append(f"{ignored:,} file(s) have the same size but a newer server "
                         "date; dates are ignored by default because listings change "
                         "without the file changing. Enable 'Also treat a newer server "
                         "date as an update' in Settings > Downloads to use them.")

    def _folder_path_prefix(self, folder_iid: str) -> str:
        base_url = self._scan_base_url or self._current_site().base_url
        base_path = unquote(urlparse(base_url).path).rstrip("/")
        relative = folder_iid[len(FOLDER_PREFIX):] if folder_iid else ""
        return unquote(base_path + ("/" + relative if relative else ""))

    def _start_rss_check(self, folder_iid: str = "", game_url: str = "") -> None:
        if self._rss_busy:
            return
        site = (site_for_url(self._scan_base_url or clean_url(self.url.get()))
                or self._current_site())
        if not site.rss_url:
            self._rss_busy = False
            self._append(f"{site.name} does not provide an RSS feed.")
            self.status_label.configure(text="No RSS feed for this site.")
            return
        self._rss_busy = True
        query = ""
        exact_url = game_url
        if game_url:
            filename = unquote(urlparse(game_url).path.rsplit("/", 1)[-1])
            query = filename.rsplit(".", 1)[0]
        prefix = self._folder_path_prefix(folder_iid)
        compare_folder = self.compare_entry.get().strip()
        registry = (DoneRegistry(Path(compare_folder)) if compare_folder
                    else self._registry())
        done = registry.read()
        opts = self._opts()
        self.status_label.configure(text="Checking RSS\u2026")
        self._append("Checking RSS feed \u2026")
        threading.Thread(target=self._rss_worker,
                         args=(opts, prefix, query, exact_url, done, site.rss_url),
                         daemon=True).start()

    def _rss_worker(self, opts: Options, prefix: str, query: str, exact_url: str,
                    done: set[str], feed_url: str) -> None:
        client = _client_class()(opts)
        client.start = self._scan_base_url or feed_url
        try:
            items = parse_feed(client.fetch_feed(feed_url))
        except Exception as error:  # noqa: BLE001
            self.q.put((EV_RSS, {"error": str(error)}))
            return
        relevant = [item for item in items
                    if matches_item(item, prefix, query, exact_url)]
        new_links = self.feed_cache.mark(relevant)
        todo = [item for item in relevant
                if item.link in new_links and item.link not in done]
        self.q.put((EV_RSS, {"items": items, "relevant": relevant,
                             "new_links": new_links, "todo": todo}))

    def _handle_rss(self, payload) -> None:  # noqa: ANN001
        self._rss_busy = False
        if "error" in payload:
            self.status_label.configure(text="RSS check failed.")
            self._append(f"RSS check failed: {payload['error']}")
            return
        relevant = payload["relevant"]
        todo = payload["todo"]
        opts = self._opts()
        todo = [item for item in todo
                if opts.name_allowed(item.path.rsplit("/", 1)[-1])]
        matched = [item for item in todo if self.tree.exists(item.link)]
        missing = [item for item in todo if not self.tree.exists(item.link)]
        for item in matched:
            self._set_file_selected(item.link, True)
        summary = (f"RSS: {len(relevant):,} relevant item(s), "
                   f"{len(todo):,} new to download")
        if missing:
            summary += f", {len(missing):,} not in current scan"
        self._append(summary)
        for item in todo[:20]:
            self._append(f"  NEW  {item.title}")
        if len(todo) > 20:
            self._append(f"  \u2026 and {len(todo) - 20:,} more")
        if missing:
            self._append("  Reload without 'Use cached scan' to include items "
                         "that are not in the current scan.")
        if not todo:
            self._append("Nothing new for this selection since the last RSS check.")
        self.status_label.configure(text=summary)

    def _refresh_allowance(self) -> None:
        site = self._current_site()
        if not self._site_limit(site):
            messagebox.showinfo(APP_NAME, f"{site.name} has no daily allowance.")
            return
        if not self._has_auth_session():
            messagebox.showinfo(APP_NAME, "Sign in with Login\u2026 or choose a "
                                          "cookies.txt first.")
            return
        self.status_label.configure(text="Checking server allowance\u2026")
        opts = self._opts()
        threading.Thread(target=self._allowance_worker, args=(opts, site),
                         daemon=True).start()

    def _allowance_worker(self, opts: Options, site) -> None:  # noqa: ANN001
        client = _client_class()(opts)
        client.start = site.base_url
        try:
            usage = client.fetch_usage()
        except Exception:  # noqa: BLE001 - fall back to the local ledger
            usage = None
        self.q.put((EV_ALLOWANCE, (site.id, usage)))

    def _handle_allowance(self, payload) -> None:  # noqa: ANN001
        site_id, usage = payload
        site = site_by_id(site_id)
        if site is None:
            return
        if usage is None:
            allowance = self._allowance_text(site)
            if not self._has_auth_session():
                self._append("Not signed in to RetroRoms; use Login\u2026 to read the "
                             f"server allowance. {allowance}")
            else:
                self._append("Could not read the server allowance over HTTP; the "
                             "counter may be rendered by the page. Use Login\u2026 to "
                             f"sync it. {allowance}")
            self.status_label.configure(text=allowance)
            self._update_account_indicator()
            return
        used, limit = usage
        if limit > 0:
            self.server_limits[site.id] = limit
        self.limits.set_used(site.id, used)
        allowance = self._allowance_text(site)
        self._append(f"{site.name} server reports {used}/{limit} file(s) in the "
                     f"last 24 h. {allowance}")
        self.status_label.configure(text=allowance)
        self._update_account_indicator()

    def _auto_rss_tick(self) -> None:
        site = (site_for_url(self._scan_base_url or clean_url(self.url.get()))
                or self._current_site())
        idle = (str(self.load_btn["state"]) != "disabled"
                and not self._download_running
                and not self._verifying and not self._rss_busy)
        if self.auto_rss.get() and idle and site.rss_url:
            self._start_rss_check("")
        self.root.after(30 * 60 * 1000, self._auto_rss_tick)

    def _check_updates(self) -> None:
        manifest_url = UPDATE_MANIFEST_URL.strip()
        if not manifest_url:
            messagebox.showinfo(
                APP_NAME,
                "No update channel is configured in this build.\n\n"
                "Set RDOWNLOADER_UPDATE_URL (or the packaged default) to enable it.")
            return
        self._append("Checking for updates\u2026")
        self.status_label.configure(text="Checking for updates\u2026")
        threading.Thread(target=self._update_check_worker, args=(manifest_url,),
                         daemon=True).start()

    def _update_check_worker(self, url: str) -> None:
        try:
            info = fetch_manifest(url)
        except UpdateError as error:
            self.q.put((EV_UPDATE, {"error": str(error)}))
            return
        self.q.put((EV_UPDATE, {"info": info}))

    def _handle_update(self, payload: dict) -> None:
        if "error" in payload:
            self._append(f"Update check failed: {payload['error']}")
            self.status_label.configure(text="Update check failed.")
            messagebox.showerror(APP_NAME, str(payload["error"]))
            return
        if "downloaded" in payload:
            self._install_update(payload["downloaded"], payload["info"])
            return

        info: UpdateInfo = payload["info"]
        if not is_newer(APP_VERSION, info.version):
            self._append(f"RDownloader {APP_VERSION} is up to date.")
            self.status_label.configure(text=f"Up to date ({APP_VERSION}).")
            messagebox.showinfo(APP_NAME, f"{APP_NAME} {APP_VERSION} is up to date.")
            return
        notes = f"\n\n{info.notes}" if info.notes else ""
        if not messagebox.askyesno(
                APP_NAME,
                f"Version {info.version} is available (you have {APP_VERSION})."
                f"{notes}\n\nDownload and install it now?"):
            return
        self._append(f"Downloading update {info.version}\u2026")
        self.status_label.configure(text=f"Downloading update {info.version}\u2026")
        threading.Thread(target=self._update_download_worker, args=(info,),
                         daemon=True).start()

    def _update_download_worker(self, info: UpdateInfo) -> None:
        destination = self.cache_dir / "updates" / f"RDownloader-{info.version}.exe"
        try:
            path = download_update(info, destination)
        except (UpdateError, OSError) as error:
            self.q.put((EV_UPDATE, {"error": str(error)}))
            return
        self.q.put((EV_UPDATE, {"downloaded": path, "info": info}))

    def _install_update(self, downloaded: Path, info: UpdateInfo) -> None:
        downloaded = Path(downloaded)
        if not getattr(sys, "frozen", False):
            self._append(f"Update downloaded to {downloaded}.")
            messagebox.showinfo(APP_NAME, f"Downloaded to:\n{downloaded}\n\n"
                                          "This is a source checkout; replace the "
                                          "executable manually.")
            return
        target = Path(sys.executable)
        if not messagebox.askyesno(APP_NAME,
                                   "Close RDownloader and install the update now?"):
            return
        script = self.cache_dir / "updates" / "apply-update.ps1"
        script.parent.mkdir(parents=True, exist_ok=True)

        def quote(value) -> str:  # noqa: ANN001
            return "'" + str(value).replace("'", "''") + "'"

        script.write_text(
            "Start-Sleep -Seconds 2\n"
            "try {\n"
            f"  Move-Item -Force -LiteralPath {quote(downloaded)} "
            f"-Destination {quote(target)}\n"
            "} catch { }\n"
            f"Start-Process -FilePath {quote(target)}\n"
            "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path "
            "-ErrorAction SilentlyContinue\n",
            encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-WindowStyle", "Hidden", "-File", str(script)],
                         creationflags=flags)
        self._append(f"Installing {info.version}; restarting\u2026")
        self._on_close()

    def _verify_collection(self) -> None:
        if self._verifying:
            messagebox.showinfo(APP_NAME, "A verification is already running.")
            return
        index = self.load_checksums(show=True)
        if index is None:
            messagebox.showinfo(APP_NAME, "Choose a checksum manifest first "
                                          "(Checksums field).")
            return
        initial = self.compare_entry.get().strip() or self.out.get().strip() or "."
        folder = filedialog.askdirectory(initialdir=initial,
                                         title="Choose a folder to verify")
        if not folder:
            return
        self._verifying = True
        self.stop = False
        self.status_label.configure(text="Verifying\u2026")
        self._append(f"Verifying {folder} against {len(index):,} checksum(s)\u2026")
        threading.Thread(target=self._verify_worker, args=(Path(folder), index),
                         daemon=True).start()

    def _verify_worker(self, folder: Path, index: ChecksumIndex) -> None:
        try:
            results = verify_tree(
                folder, index, stop_check=lambda: self.stop,
                progress=lambda count: self.q.put((EV_VERIFY_PROGRESS, count)))
        except Exception as error:  # noqa: BLE001 - report, do not kill the UI
            self.q.put((EV_VERIFY, {"error": str(error), "folder": str(folder)}))
            return
        self.q.put((EV_VERIFY, {"results": results, "folder": str(folder)}))

    def _handle_verify(self, payload: dict) -> None:
        self._verifying = False
        if "error" in payload:
            self.status_label.configure(text="Verification failed.")
            self._append(f"Verification failed: {payload['error']}")
            messagebox.showerror(APP_NAME, str(payload["error"]))
            return
        results: list[VerifyResult] = payload["results"]
        folder = payload["folder"]
        bad = [item for item in results if not item.ok]
        missing = sum(1 for item in bad if item.missing)
        mismatches = len(bad) - missing
        if not results:
            summary = f"No files under {folder} matched the manifest."
        else:
            summary = (f"Verified {len(results):,} manifest entries in {folder}: "
                       f"{len(results) - len(bad):,} ok, {mismatches:,} mismatch(es), "
                       f"{missing:,} missing.")
        self.status_label.configure(text=summary)
        self._append(summary)
        if bad:
            self._show_verify_results(summary, bad)
        else:
            messagebox.showinfo(APP_NAME, summary)

    def load(self) -> None:
        site = self._current_site()
        self._sync_site_choice(site)
        if self.full_site.get():
            url = site.base_url
        else:
            url = normalize_start_url(clean_url(self.url.get()))
        if not url:
            messagebox.showwarning(APP_NAME, "Please enter a URL first.")
            return
        if self.full_site.get():
            self._append(f"Scanning the entire {site.name} site from {url} "
                         "\u2026 this can take a while.")
        if site.needs_auth and not self._has_auth_session():
            self._append(f"{site.name} downloads require signing in (Login\u2026) or "
                         "a cookies.txt export.")
        allowance = self._allowance_text(site)
        if allowance:
            self._append(allowance)
        self._persist_selection()  # the previous scan's ticks belong to its own key
        self._restore_pending = None
        self._scan_base_url = url
        self._active_selection_key = selection_key(url, self.out.get().strip())
        compare_text = self.compare_entry.get().strip()
        compare_dir = (normalize_user_path(compare_text) if compare_text else None)
        if compare_dir is not None:
            error = self._compare_root_error(compare_dir)
            if error is not None:
                self._append(f"Compare folder not reachable: {compare_dir}: {error}")
        use_cache = self.use_cache.get()
        extra_starts = site.full_site_roots if self.full_site.get() else ()
        self.stop = False
        self._load_gen += 1
        self._sizing = False
        self.controller.begin_scan()
        self.load_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self._progress.reset()
        self._set_bar(0, 1)
        self.status_label.configure(text="Loading\u2026")
        self._append("Loading " + url + " \u2026")
        opts = self._opts()
        cookies_path = self.cookies_entry.get().strip()
        if cookies_path and not Path(cookies_path).is_file():
            self._append(f"Cookies file not found: {cookies_path}")
        self._has_auth = self._has_auth_session()
        compare_folder = compare_text
        registry = (DoneRegistry(Path(compare_folder)) if compare_folder
                    else self._registry())
        self.base_path = urlparse(url).path.rstrip("/")
        generation = self._load_gen
        threading.Thread(target=self._load_worker,
                         args=(url, use_cache, compare_dir, opts, registry,
                               extra_starts, generation),
                         daemon=True).start()

    def _load_worker(self, url: str, use_cache: bool,
                     compare_dir: Path | None, opts: Options,
                     registry: DoneRegistry, extra_starts=(),
                     generation: int = 0) -> None:
        """Scan, compare what can be compared now, then size files in the background.

        The complete file list is posted before any size is requested, so the
        tree is usable immediately. Sizes arrive in batches (EV_SIZE_BATCH) and
        each batch updates the rows it covers.
        """
        def superseded() -> bool:
            return self.stop or generation != self._load_gen

        client = _client_class()(opts)
        client.opts.log_cb = lambda message: self.q.put((EV_LOG, message))
        client.start = url
        try:
            snapshot = (self.cache.load(url, max_age_hours=opts.scan_cache_max_age_hours)
                        if use_cache else None)
            scanned_at: datetime | None = None
            scan_complete = not self.stop
            if snapshot is not None:
                files = list(snapshot.entries)
                scanned_at = snapshot.scanned_at
                scan_complete = snapshot.complete
                note = "" if snapshot.complete else " (partial scan)"
                self.q.put((EV_LOG, f"Loaded {len(files):,} file(s) from cached scan "
                                    f"({snapshot.scanned_at:%Y-%m-%d %H:%M}){note}."))
                try:
                    age_hours = (datetime.now() - snapshot.scanned_at).total_seconds() / 3600
                except TypeError:  # timestamp with a time zone from an older cache
                    age_hours = 0.0
                if age_hours >= 24:
                    self.q.put((EV_LOG, f"Cached scan is {age_hours / 24:.1f} day(s) old; "
                                        "uncheck 'Use cached scan' to refresh it."))
            else:
                if use_cache:
                    age = self.cache.age_hours(url)
                    limit = opts.scan_cache_max_age_hours
                    if age is not None and limit > 0 and age > limit:
                        self.q.put((EV_LOG, f"Cached scan is {age:.1f} h old "
                                            f"(limit {limit:g} h); scanning again \u2026"))
                    else:
                        self.q.put((EV_LOG, "No cached scan for this URL; scanning \u2026"))
                files = client.crawl(
                    url, stop_check=superseded, scan_workers=opts.scan_workers,
                    extra_starts=extra_starts, page_cache=self.page_cache,
                    fetch_sizes=False,
                    on_progress=lambda done, pending: self.q.put(
                        (EV_SCAN_PROGRESS, (done, pending))))
                # Unchanged files keep the sizes of the previous scan (same URL and
                # listing date); only new or re-dated files are sized again.
                previous = self.cache.load(url)  # any age: its sizes may still apply
                if previous is not None:
                    files = carry_over_sizes(files, list(previous.entries))
                    carried = sum(1 for entry in files if entry.size is not None)
                    if carried:
                        self.q.put((EV_LOG, f"Kept sizes for {carried:,} unchanged "
                                            "file(s) from the previous scan."))
                scanned_at = datetime.now()
                scan_complete = not self.stop
                if files:
                    self.cache.save(url, files, complete=scan_complete,
                                    scanned_at=scanned_at)
                    suffix = "" if scan_complete else " (partial)"
                    self.q.put((EV_LOG, f"Cached scan of {len(files):,} file(s){suffix}."))

            site = client.site()
            if self._site_limit(site) and self._has_auth:
                try:
                    usage = client.fetch_usage()
                except Exception:  # noqa: BLE001
                    usage = None
                if usage is not None:
                    self.q.put((EV_ALLOWANCE, (site.id, usage)))
                else:
                    self.q.put((EV_LOG, "Could not read the server allowance; "
                                        "use Login\u2026 to sync it if the page "
                                        "renders the counter dynamically."))

            if not files and not self.stop:
                files = [ListingEntry(url, os.path.basename(urlparse(url).path) or "download")]
            # Every remote folder of this scan: a local file in another one's
            # folder is never matched by name to this scan's files.
            scanned = scanned_folder_keys((entry.url for entry in files), url)
            self._scanned_folder_keys = scanned

            # Phase A: resolve every file with the shared resolver. Sizes are
            # used when already known; unknown sizes are fetched in phase B.
            index = LocalFileIndex()
            index_lock = threading.Lock()
            name_lock = threading.Lock()
            name_cache: list[NameIndex] = []
            compare_root = normalize_user_path(compare_dir or client.opts.output)
            local_info: dict[str, tuple[Path, LocalStat | None]] = {}
            resolutions: dict[str, LocalResolution] = {}
            matched_by_name: list[str] = []

            def name_getter() -> NameIndex:
                with name_lock:
                    if not name_cache:
                        name_cache.append(self._name_index_for(compare_root))
                    return name_cache[0]

            def resolve_entry(entry: ListingEntry, size: int | None) -> LocalResolution:
                mapped = None if compare_dir else client.target_path(entry.url)
                return resolve_local_file(
                    entry.url, url, compare_root, size, index=index,
                    name_index=name_getter if opts.match_by_name else None,
                    mapped=mapped, legacy_root=client.opts.output,
                    lock=index_lock, scanned_folders=scanned)

            def expected_path(entry: ListingEntry) -> Path:
                if compare_dir:
                    return compare_root.joinpath(
                        *display_path_for(entry.url, url).split("/"))
                return client.target_path(entry.url)

            for entry in files:
                resolution = resolve_entry(entry, entry.size)
                resolutions[entry.url] = resolution
                if resolution.how == HOW_BY_NAME:
                    matched_by_name.append(entry.url)
                local_info[entry.url] = (resolution.path or expected_path(entry),
                                         resolution.stat)

            # Files whose status cannot be known until their size is fetched.
            sizing: list[ListingEntry] = []
            for entry in files:
                if entry.size is not None:
                    continue
                resolution = resolutions[entry.url]
                if (opts.fetch_sizes or resolution.found or resolution.candidates):
                    sizing.append(entry)
            sizing_urls = {entry.url for entry in sizing}
            cached_known = sum(1 for entry in files if entry.size is not None)

            done_urls = registry.read()
            rows: list[DisplayFile] = []
            pending = 0
            skipped = 0
            filtered = 0
            total = len(files)
            self.q.put((EV_LOAD_PROGRESS, (0, total, "Comparing local files")))
            for position, entry in enumerate(files, 1):
                if position == total or position % 200 == 0:
                    self.q.put((EV_LOAD_PROGRESS,
                                (position, total, "Comparing local files")))
                if not opts.name_allowed(entry.name):
                    filtered += 1
                    continue
                local_path, local_stat = local_info[entry.url]
                # The ledger only records intent; if the file has been moved or
                # deleted since, it must be downloaded again.
                done = entry.url in done_urls and local_stat is not None
                label = "Skipped (done)" if done else "Pending"
                if done:
                    skipped += 1
                else:
                    pending += 1
                if entry.url in sizing_urls:
                    update = CHECKING
                    local_date = (date.fromtimestamp(local_stat.mtime)
                                  if local_stat is not None else None)
                    local_size = local_stat.size if local_stat is not None else None
                else:
                    update, local_date, local_size = compare_stat(
                        entry.date, entry.size, local_stat, opts.trust_dates)
                    if update == SIZE_DIFF:
                        update = UPDATE
                rows.append(DisplayFile(entry.url, label, entry.date, local_date,
                                        update, entry.size, local_size, local_path,
                                        format_tags(entry.name),
                                        _local_note(resolutions[entry.url])))

            self._report_index_errors(index)
            if filtered:
                self.q.put((EV_LOG, f"Filtered out {filtered:,} file(s) by "
                                    "region/language rules."))
            if skipped:
                self.q.put((EV_LOG, f"Skipping {skipped:,} already-downloaded file(s)."))
            if matched_by_name:
                self.q.put((EV_LOG, f"{len(matched_by_name):,} matched by name "
                                    "in other folders."))

            self.files = [row.url for row in rows if row.label == "Pending"]
            content_active = bool(opts.content_check) and any(
                local_info[entry.url][1] is not None
                and is_archive_pair(local_info[entry.url][0], entry.url)
                for entry in sizing)
            if sizing and not superseded():
                self.q.put((EV_SIZING_START,
                            (generation, len(sizing), cached_known, content_active)))
            self.q.put((EV_FILES, rows))
            if self.stop and not sizing:
                self.q.put((EV_DONE, "Stopped by user \u2014 scan aborted, "
                                     "showing files found so far."))
                return
            if not sizing:
                if cached_known:
                    self.q.put((EV_LOG, f"Sizes: using cached sizes for "
                                        f"{cached_known:,} file(s); none to fetch."))
                self.q.put((EV_LOG, summarize(resolutions.values()).line()))
                counts = {NEW: 0, UPDATE: 0, CURRENT: 0}
                for row in rows:
                    counts[row.update] = counts.get(row.update, 0) + 1
                self.q.put((EV_LOG, self._compare_summary(counts, 0)))
                if opts.content_check and not superseded():
                    self.q.put((EV_CONTENT_START, generation))
                return

            self._size_files(client, sizing, files, local_info, resolve_entry,
                             resolutions, matched_by_name, opts, superseded,
                             generation, url, compare_root,
                             scanned_at=scanned_at, scan_complete=scan_complete)
        except Exception as error:  # noqa: BLE001
            self.q.put((EV_ERROR, str(error)))

    def _size_files(self, client, sizing: list[ListingEntry],  # noqa: ANN001
                    files: list[ListingEntry], local_info, resolve,
                    resolutions: dict[str, LocalResolution],
                    matched_by_name: list[str], opts: Options, superseded,
                    generation: int, url: str, compare_root: Path,
                    scanned_at: datetime | None = None,
                    scan_complete: bool = True) -> None:
        """Fetch remote sizes in batches and report each batch to the GUI thread.

        Sizes are written into the scan cache as they arrive (and once more at the
        end, also after Stop), so the next load only fetches what is still missing.
        """
        by_url = {entry.url: entry for entry in sizing}
        sizes: dict[str, int | None] = {}
        ignored = 0
        matches_before = len(matched_by_name)  # listing-phase matches are already logged
        content_cache = (SignatureCache(content_cache_path(self.cache_dir, url))
                         if opts.content_check else None)

        def compare_one(entry: ListingEntry, size: int | None) -> tuple:
            nonlocal ignored
            previous = resolutions[entry.url]
            resolution = resolve(entry, size)
            if resolution.found:
                resolutions[entry.url] = resolution
                local_info[entry.url] = (resolution.path, resolution.stat)
                if (resolution.how == HOW_BY_NAME
                        and previous.how != HOW_BY_NAME):
                    matched_by_name.append(entry.url)
            local_path, local_stat = local_info[entry.url]
            status, local_date, local_size = compare_stat(
                entry.date, size, local_stat, opts.trust_dates)
            if status == SIZE_DIFF:
                status = UPDATE
            if ignored_date_change(entry.date, size, local_stat, opts.trust_dates):
                ignored += 1
            detail = None
            content_attempted = False
            needs_content = (
                content_cache is not None and status == UPDATE
                and size is not None and local_size is not None
                and size != local_size
                and is_archive_pair(local_path, entry.url))
            if needs_content and not superseded():
                try:
                    status, detail = check_update(
                        client, content_cache, url=entry.url, remote_size=size,
                        remote_date=entry.date.isoformat() if entry.date else None,
                        local_path=Path(local_path), local_size=local_size)
                    content_attempted = True
                except Exception as error:  # noqa: BLE001 - keep the Update row
                    self.q.put((EV_LOG, f"[content] {entry.url}: {error}"))
            done = not superseded() and (not needs_content or content_attempted)
            return (entry.url, status, local_date, local_size, size,
                    str(local_path), detail, content_attempted, done,
                    _local_note(resolution))

        what = ("sizes and archive contents" if content_cache is not None
                else "sizes")
        self.q.put((EV_LOG, f"Fetching {what} for {len(sizing):,} file(s) in the "
                            "background \u2026"))
        checkpoint = SizeCheckpoint(
            self.cache, url, files, scanned_at=scanned_at, complete=scan_complete,
            allow=lambda: generation == self._load_gen)
        try:
            for batch in client.fill_sizes_batches(sizing, stop_check=superseded,
                                                   workers=opts.scan_workers,
                                                   batch_size=100):
                results = []
                for entry_url, size in batch.items():
                    sizes[entry_url] = size
                    results.append(compare_one(by_url[entry_url], size))
                checkpoint.add(batch)
                self.q.put((EV_SIZE_BATCH, (generation, results)))
                self.q.put((EV_SIZE_PROGRESS,
                            (generation, len(sizes), len(sizing))))
            checkpoint.flush()

            # Files never reached (Stop pressed or a newer scan started) keep their
            # date-only status so they are not left as "Checking".
            leftovers = []
            for entry in sizing:
                if entry.url not in sizes:
                    leftovers.append(compare_one(entry, None))
            if leftovers:
                self.q.put((EV_SIZE_BATCH, (generation, leftovers)))
        finally:
            if content_cache is not None:
                content_cache.flush()

        known = [entry for entry in sizing if sizes.get(entry.url) is not None]
        stopped = self.stop or generation != self._load_gen
        self.q.put((EV_SIZES_DONE, {
            "generation": generation,
            "ignored": ignored,
            "matched_by_name": matched_by_name[matches_before:],
            "summary": summarize(resolutions.values()).line(),
            "known": len(known),
            "total": len(sizing),
            "stopped": stopped,
        }))

    def _request_stop(self) -> None:
        if self._content_running:
            # Only the content check stops; the archive in progress finishes first.
            self._content_cancel = True
            self.status_label.configure(text="Stopping the content check\u2026")
            if not (str(self.load_btn["state"]) == "disabled" or self._sizing
                    or self._download_running or self._verifying):
                return
        scanning = str(self.load_btn["state"]) == "disabled" or self._sizing
        downloading = self._download_running
        verifying = self._verifying
        if not (scanning or downloading or verifying):
            self.controller.finish()
            self.stop = False
            self.status_label.configure(text="Nothing to stop.")
            return
        self.controller.request_stop()
        self.stop = True
        self.status_label.configure(
            text="Stopping\u2026 active transfers will abort within a second.")

    def _scope_urls(self) -> list[str]:
        """Pending files, limited to the focused folder when one is selected."""
        urls = list(self.files)
        folder_iid = self._tree_folder_scope()
        if not folder_iid:
            return urls
        wanted = set(self._descendant_files(folder_iid))
        return [url for url in urls if url in wanted]

    def _action_urls(self, action: str, scope: list[str] | None = None) -> list[str]:
        """Files a Download New/Updates/All button covers in the current scope."""
        urls = self._scope_urls() if scope is None else scope
        urls = [url for url in urls if not self._is_url_pending(url)]
        return urls_for_action(action, urls, lambda url: self._file_update.get(url))

    def _updated_urls(self) -> list[str]:
        """New and updated files in scope (the Download All set)."""
        return self._action_urls(ACTION_ALL)

    def _downloads_blocked(self) -> bool:
        """True (with a message) when a download or size check must finish first."""
        if self._sizing:
            messagebox.showinfo(APP_NAME, "File sizes are still being fetched. "
                                          "Wait for them to finish or press Stop.")
            return True
        return False

    def _resolved_download_targets(
            self, urls: list[str],
            overrides: dict[str, Path | None] | None = None,
    ) -> dict[str, Path | None]:
        """Final local path for every download, applying the one output rule.

        New files go to ``<Output>/<path relative to the URL base>``; an
        Update (or hand-ticked Current) keeps the path where it was matched.
        Any plan that would re-create the URL base folder inside Output is
        corrected here, and the correction is logged once per run.
        """
        overrides = overrides or {}
        base_url = self._scan_base_url or clean_url(self.url.get())
        output_text = self.out.get().strip()
        output = normalize_user_path(output_text) if output_text else None
        base_name = base_folder_name(base_url)
        foreign = self._scanned_folder_keys
        resolved: dict[str, Path | None] = {}
        corrected = 0
        matched_fixed = 0
        for url in urls:
            status = self._file_update.get(url)
            matched = self._file_local_path.get(url)
            override = overrides.get(url)
            prefer_matched = (status in (UPDATE, SIZE_DIFF, CURRENT)
                              and matched is not None)
            if prefer_matched:
                target = Path(matched)
                if override is not None and Path(override) != Path(matched):
                    matched_fixed += 1
            elif status == NEW and output is not None:
                target = output / local_path_for(url, base_url)
            elif override is not None:
                target = Path(override)
            elif output is not None:
                target = output / local_path_for(url, base_url)
            elif matched is not None:
                target = Path(matched)
            else:
                target = None
            if target is None:
                resolved[url] = None
                continue
            if output is not None:
                fixed, warning = download_target(
                    output, url, base_url, target_override=target,
                    foreign_folders=foreign)
                if warning is not None:
                    if "another scanned remote folder" in warning:
                        self._append(f"[path] {Path(url).name}: {warning}")
                    else:
                        corrected += 1
                target = fixed
            resolved[url] = target

        # One local file must never be written by two remote files of a run, and
        # never overwritten when it is the matched file of another remote file.
        owners: dict[str, str] = {}
        for other, path in self._file_local_path.items():
            if self._file_update.get(other) in (UPDATE, SIZE_DIFF, CURRENT):
                owners.setdefault(path_key(path), other)
        claimed: dict[str, str] = {}
        conflict_urls: set[str] = set()

        def expected_key(item: str) -> str:
            return path_key(self._expected_download_path(item, base_url, output) or "")

        for url in urls:
            target = resolved.get(url)
            if target is None:
                continue
            key = path_key(target)
            owner = owners.get(key)
            if owner is not None and owner != url:
                resolved[url] = None
                conflict_urls.add(url)
                self._append(f"[path] {Path(url).name}: skipped; '{target}' is the "
                             "matched local file of another remote file")
                continue
            first = claimed.get(key)
            if first is None:
                claimed[key] = url
                continue
            if expected_key(url) == key and expected_key(first) != key:
                loser, claimed[key] = first, url
            else:
                loser = url
            resolved[loser] = None
            conflict_urls.add(loser)
            self._append(f"[path] {Path(loser).name}: skipped; '{target}' is also the "
                         "target of another remote file in this run")
        # Conflicting URLs are dropped from the run by _start_download; a None
        # target here would otherwise fall back to the mapped path.
        self._target_conflicts = conflict_urls
        conflicts = len(conflict_urls)

        if corrected or matched_fixed or conflicts:
            notes = []
            if corrected:
                notes.append(f"{corrected:,} target(s) placed under Output/<relative "
                             f"path> instead of a nested '{base_name}' folder")
            if matched_fixed:
                notes.append(f"{matched_fixed:,} update target(s) use the matched "
                             "local file")
            if conflicts:
                notes.append(f"{conflicts:,} target conflict(s) skipped")
            self._append("[path] " + "; ".join(notes) + ".")
        return resolved

    def _expected_download_path(self, url: str, base_url: str,
                                output: Path | None) -> Path | None:
        """Where *url* belongs under the mapping rule.

        An existing file (Update, or a Current row) belongs where it was
        matched; anything else belongs at ``<output>/<path relative to base>``.
        """
        status = self._file_update.get(url)
        matched = self._file_local_path.get(url)
        if status in (UPDATE, SIZE_DIFF, CURRENT) and matched is not None:
            return Path(matched)
        if output is None:
            return None
        return output / local_path_for(url, base_url)

    def find_nested_duplicates(self) -> None:
        """Look only inside ``<Output>/<URL base folder>`` and optionally merge it."""
        output_text = self.out.get().strip()
        base_url = self._scan_base_url or clean_url(self.url.get())
        base_name = base_folder_name(base_url)
        if not output_text:
            messagebox.showwarning(APP_NAME, "Choose an output folder first.")
            return
        if not base_name:
            messagebox.showinfo(
                APP_NAME, "The current URL has no base folder name to look for.")
            return
        output = normalize_user_path(output_text)
        target = output / base_name
        self._append(f"Looking for the nested duplicate folder '{target}' "
                     "(read-only until you confirm) \u2026")
        self.status_label.configure(text=f"Looking for '{target}' \u2026")

        def worker() -> None:
            try:
                source = find_nested_folder(output, base_name)
                self.q.put((EV_DUPLICATES,
                            scan_folder(source) if source is not None else None))
            except Exception as error:  # noqa: BLE001 - reported, never fatal
                self.q.put((EV_LOG, f"[duplicates] scan failed: {error}"))
                self.q.put((EV_DUPLICATES, None))

        threading.Thread(target=worker, name="duplicate-scan", daemon=True).start()

    def _handle_duplicates(self, result) -> None:  # noqa: ANN001
        if result is None:
            self._append("[duplicates] No nested folder named like the URL base "
                         "was found under Output.")
            self.status_label.configure(text="No nested duplicate folder found.")
            return
        summary = (f"[duplicates] {result.folder}: {result.files:,} file(s), "
                   f"{human_bytes(result.size)}")
        self._append(summary)
        for name in sorted(result.per_folder, key=str.casefold)[:8]:
            count, size = result.per_folder[name]
            self._append(f"[duplicates]   {name}: {count:,} file(s), "
                         f"{human_bytes(size)}")
        self.status_label.configure(text=summary)
        if not result.files:
            return
        parent = result.folder.parent
        if not messagebox.askyesno(
                APP_NAME,
                f"Found '{result.folder}' with {result.files:,} file(s) "
                f"({human_bytes(result.size)}) inside Output.\n\n"
                f"Move them into '{parent}' at the same relative paths?\n"
                "Existing files are kept and nothing is deleted.",
                parent=self.root):
            return

        def move_worker() -> None:
            moved = merge_into_parent(result.folder, parent)
            message = (f"[duplicates] Moved {moved.moved:,} file(s) "
                       f"({human_bytes(moved.moved_bytes)}); kept "
                       f"{moved.skipped:,} existing destination file(s)")
            if moved.errors:
                message += f"; {len(moved.errors):,} error(s)"
            self.q.put((EV_LOG, message))
            self.q.put((EV_STATUS, "Duplicate folder merge finished."))

        threading.Thread(target=move_worker, name="duplicate-move",
                         daemon=True).start()

    def start(self) -> None:
        output = self.out.get().strip()
        if not output:
            messagebox.showwarning(APP_NAME, "Please choose an output folder first (Browse\u2026).")
            return
        if self._downloads_blocked():
            return
        if not self._checksums_ready():
            return
        urls = self._downloadable_selected()
        if self.only_changes.get():
            urls = [url for url in urls
                    if self._file_update.get(url) != CURRENT]
        if not urls:
            messagebox.showinfo(APP_NAME, "No files selected. Click rows to select them.")
            return
        overwrite = urls_to_overwrite(urls, lambda url: self._file_update.get(url))
        self._start_download(urls, overwrite, None,
                             self._opts(), self._scan_base_url or clean_url(self.url.get()),
                             self._registry())

    def start_new(self) -> None:
        self._start_action(ACTION_NEW)

    def start_updates(self) -> None:
        self._start_action(ACTION_UPDATES)

    def start_all(self) -> None:
        self._start_action(ACTION_ALL)

    def _start_action(self, action: str) -> None:
        """Download New, Download Updates or Download All in the current scope."""
        compare_text = self.compare_entry.get().strip()
        if not compare_text and not self.out.get().strip():
            messagebox.showwarning(APP_NAME, "Choose an output folder (or a compare "
                                             "folder) first.")
            return
        if self._download_running:
            messagebox.showinfo(APP_NAME, "A download is already running.")
            return
        if self._downloads_blocked():
            return
        if not self._checksums_ready():
            return
        urls = self._action_urls(action)
        label = {ACTION_NEW: "new", ACTION_UPDATES: "updated",
                 ACTION_ALL: "new and updated"}[action]
        if not urls:
            messagebox.showinfo(APP_NAME, f"No {label} files in this scope. "
                                          "Run a comparison first, or change the folder.")
            return
        for url in urls:
            self._set_file_selected(url, True)
        overwrite = urls_to_overwrite(urls, lambda url: self._file_update.get(url))
        targets = {url: self._file_local_path.get(url) for url in urls}
        destination = f"the compared folder '{compare_text}'" if compare_text else "Output"
        scope = self._tree_folder_scope()
        scope_text = f" in folder '{self.tree.item(scope, 'text')}'" if scope else ""
        self._append(f"Downloading {len(urls):,} {label} file(s){scope_text} into "
                     f"{destination}; {len(overwrite):,} will overwrite existing files.")
        registry = (DoneRegistry(Path(compare_text)) if compare_text
                    else self._registry())
        self._start_download(urls, overwrite, targets,
                             self._opts(), self._scan_base_url or clean_url(self.url.get()),
                             registry)

    def _update_download_buttons(self, busy: bool) -> None:
        """Live counts in the download button labels; disabled when idle at zero."""
        scope = self._scope_urls()
        counts = {action: len(self._action_urls(action, scope))
                  for action in (ACTION_NEW, ACTION_UPDATES, ACTION_ALL)}
        selected = len(self._downloadable_selected())
        specs = (
            (self.dl_new_btn, "Download New", counts[ACTION_NEW]),
            (self.updates_btn, "Download Updates", counts[ACTION_UPDATES]),
            (self.dl_all_btn, "Download All", counts[ACTION_ALL]),
            (self.start_btn, "Download Selected", selected),
        )
        for button, text, count in specs:
            button.configure(text=f"{text} ({count:,})" if count else text,
                             state="normal" if count and not busy else "disabled")

    def resume_download(self) -> None:
        """Continue files that were not downloaded before Stop was pressed."""
        if self._resume_state is None:
            messagebox.showinfo(APP_NAME, "Nothing to resume.")
            return
        if self._download_running:
            messagebox.showinfo(APP_NAME, "A download is already running.")
            return
        if self._downloads_blocked():
            return
        state = self._resume_state
        urls = list(state.get("urls") or [])
        if not urls:
            messagebox.showinfo(APP_NAME, "Nothing to resume.")
            return
        if not self._checksums_ready():
            return
        targets = state.get("targets") or {}
        overwrite = set(state.get("overwrite") or set())
        compare_text = self.compare_entry.get().strip()
        registry = (DoneRegistry(Path(compare_text)) if compare_text
                    else self._registry())
        self._append(f"Resuming {len(urls):,} remaining file(s)\u2026")
        self._start_download(urls, overwrite, {url: targets.get(url) for url in urls},
                             self._opts(),
                             self._scan_base_url or clean_url(self.url.get()),
                             registry)

    def _save_queue_state(self, state: dict,
                          registry: DoneRegistry | None = None) -> None:
        registry = registry or self._run_registry
        save_queue(
            self.queue_path,
            urls=state.get("urls") or [],
            overwrite=state.get("overwrite") or (),
            targets=state.get("targets") or {},
            base_url=self._scan_base_url or clean_url(self.url.get()),
            output=self.out.get().strip(),
            checksum_manifest=self.checksum_entry.get().strip(),
            limit_rate=self.limit_rate.get().strip(),
            registry_dir=str(registry.path.parent) if registry else "",
        )

    def _maybe_restore_queue(self) -> None:
        data = load_queue(self.queue_path)
        if data is None:
            return
        count = len(data["urls"])
        created = data.get("created") or "an earlier session"
        output = data.get("output") or self.out.get().strip()
        if not messagebox.askyesno(
                APP_NAME,
                f"Resume {count:,} unfinished download(s) from {created}?\n\n"
                f"Output: {output or '(not set)'}"):
            clear_queue(self.queue_path)
            return
        if output:
            self.out.delete(0, "end")
            self.out.insert(0, output)
        if data.get("base_url"):
            self.url.delete(0, "end")
            self.url.insert(0, data["base_url"])
        if data.get("checksum_manifest"):
            self.checksum_entry.delete(0, "end")
            self.checksum_entry.insert(0, data["checksum_manifest"])
            self._checksums_cache = None
        if data.get("limit_rate"):
            self.limit_rate.delete(0, "end")
            self.limit_rate.insert(0, data["limit_rate"])
        targets = {url: (Path(target) if target else None)
                   for url, target in data["targets"].items()}
        registry = DoneRegistry(Path(data.get("registry_dir") or output or "."))
        self._append(f"Resuming {count:,} unfinished file(s) from {created}.")
        self._start_download(data["urls"], set(data["overwrite"]), targets,
                             self._opts(),
                             data.get("base_url") or clean_url(self.url.get()),
                             registry)

    def _retry_failed(self) -> None:
        if self._download_running:
            messagebox.showinfo(APP_NAME, "A download is already running.")
            return
        urls = sorted(self.failed_urls)
        if not urls:
            messagebox.showinfo(APP_NAME, "No failed files to retry.")
            return
        if not self._checksums_ready():
            return
        overwrite = set(self._run_overwrite) & set(urls)
        targets = {url: self._run_targets.get(url) for url in urls}
        self._append(f"Retrying {len(urls):,} failed file(s)\u2026")
        self._start_download(urls, overwrite, targets, self._opts(),
                             self._scan_base_url or clean_url(self.url.get()),
                             self._run_registry or self._registry())

    def _cancel_file(self, url: str) -> None:
        if not self._download_running or url in self.cancelled:
            return
        self.cancelled.add(url)
        if self.tree.exists(url):
            self.tree.set(url, "status", "Cancelling\u2026")
        self._append(f"Cancelling {os.path.basename(unquote(urlparse(url).path))}\u2026")

    def _start_download(self, urls: list[str], overwrite: set[str],
                        targets: dict[str, Path | None] | None,
                        opts: Options, base_url: str,
                        registry: DoneRegistry) -> None:
        site = site_for_url(base_url) or self._current_site()
        self._run_site_id = ""
        limit = self._site_limit(site)
        if limit:
            remaining = self.limits.remaining(site.id, limit)
            if remaining <= 0:
                messagebox.showwarning(
                    APP_NAME,
                    f"{site.name} allows {limit} files per 24 hours and "
                    "the tracker has no allowance left.\n\nTry again later.")
                return
            if len(urls) > remaining:
                if not messagebox.askyesno(
                        APP_NAME,
                        f"{site.name} allows {limit} files per 24 hours; "
                        f"{remaining} remain. Download only the first {remaining} "
                        "selected file(s)?"):
                    return
                urls = urls[:remaining]
                overwrite = {url for url in overwrite if url in set(urls)}
                if targets:
                    targets = {url: targets.get(url) for url in urls}
                self._append(f"Limited this run to {remaining} file(s) by the 24 h "
                             "allowance.")
            self._run_site_id = site.id
            allowance = self._allowance_text(site)
            if allowance:
                self._append(allowance)
        targets = self._resolved_download_targets(urls, targets)
        held = self._target_conflicts
        if held:
            urls = [url for url in urls if url not in held]
            overwrite = {url for url in overwrite if url not in held}
            targets = {url: value for url, value in (targets or {}).items()
                       if url not in held}
            if not urls:
                self._append("Nothing to download: every selected file conflicts "
                             "with another file's target (see [path] lines).")
                return
        self.stop = False
        self.controller.begin_download()
        self._resume_state = None
        self.resume_btn.configure(state="disabled")
        self.retry_btn.configure(state="disabled")
        self.failed_urls.clear()
        self.failures.clear()
        self.cancelled.clear()
        self.failures_btn.configure(state="disabled", text="Failed")
        self._run_overwrite = set(overwrite)
        self._run_targets = dict(targets or {})
        self._run_urls = list(urls)
        self._run_completed = set()
        self._run_written = {}
        self._run_expected = {
            url: self._expected_download_path(url, base_url, Path(opts.output))
            for url in urls}
        self._run_manifest = RunManifest(Path(opts.output), base_url)
        self._run_registry = registry
        self._save_queue_state({"urls": urls, "overwrite": overwrite,
                                "targets": targets or {}}, registry)
        self._reset_run_stats()
        self.run_total = len(urls)
        self.run_start = time.monotonic()
        self._progress.reset()
        self._set_bar(0, 1)
        self._run_total_bytes = estimate_total_bytes(
            [self._file_remote_size.get(url) for url in urls])
        self._download_running = True
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        threading.Thread(target=self._download_worker_safe,
                         args=(urls, overwrite, targets or {}, opts, base_url, registry),
                         daemon=True).start()

    def _download_worker_safe(self, urls: list[str], overwrite: set[str],
                              targets: dict[str, Path | None], opts: Options,
                              base_url: str, registry: DoneRegistry) -> None:
        try:
            self._download_worker(urls, overwrite, targets, opts, base_url, registry)
        except Exception as error:  # noqa: BLE001 - never leave the UI stuck
            self.q.put((EV_LOG, f"[download] worker failed: {error}"))
            self.q.put((EV_DONE, f"Download failed: {error}"))

    def _reset_run_stats(self) -> None:
        self.stats = dict(done=0, skipped=0, failed=0, stopped=0)
        self.bytes_done = 0
        self.file_sizes.clear()
        self.speed_ema = 0.0
        self.run_total = 0
        self.run_start = 0.0
        self.run_end = 0.0
        self._speeds.clear()
        self._live_done.clear()

    def _download_worker(self, urls: list[str], overwrite: set[str],
                         targets: dict[str, Path | None], opts: Options,
                         base_url: str, registry: DoneRegistry) -> None:
        workers = opts.workers
        counter_lock = threading.Lock()
        ok = 0
        remaining = list(urls)
        started: set[str] = set()
        completed: set[str] = set()
        # One client for the whole run: its HTTP session is thread-local, so
        # connections are reused across files instead of one session per file.
        client = _client_class()(opts)
        client.start = base_url
        foreign = self._scanned_folder_keys

        def download_one(url: str, failed: list[tuple[str, str]], final_round: bool) -> None:
            nonlocal ok
            name = os.path.basename(unquote(urlparse(url).path))
            if self.stop:
                self.q.put((EV_STOPPED, (url, name)))
                return

            with counter_lock:
                started.add(url)
            self.q.put((EV_START, url))
            try:
                result = client.download_file(
                    url, stop_check=lambda u=url: self.stop or u in self.cancelled,
                    overwrite=url in overwrite,
                    target_override=targets.get(url),
                    known_size=self._file_remote_size.get(url),
                    foreign_folders=foreign)
            except DownloadStopped:
                self.q.put((EV_STOPPED, (url, name)))
            except Exception as error:  # noqa: BLE001
                if final_round:
                    failed.append((url, name))
                    self.q.put((EV_FAILED, (url, name, str(error))))
                else:
                    self.q.put((EV_RETRYING, (url, name, str(error))))
            else:
                self._run_written[url] = str(result.path)
                with counter_lock:
                    ok += 1
                    completed.add(url)
                self.q.put((EV_COMPLETE, (url, name, result.status, result.size)))
                registry.add(url)

        for round_number in range(1, MAX_RETRY_ROUNDS + 1):
            if self.stop or not remaining:
                break
            if round_number > 1:
                self.q.put((EV_LOG, f"Retry round {round_number}/{MAX_RETRY_ROUNDS}: "
                                    f"{len(remaining)} file(s) to retry\u2026"))
                time.sleep(2)

            failed: list[tuple[str, str]] = []
            final_round = round_number == MAX_RETRY_ROUNDS
            if workers == 1:
                for url in remaining:
                    if self.stop:
                        break
                    download_one(url, failed, final_round)
            else:
                with cf.ThreadPoolExecutor(max_workers=workers) as executor:
                    futures = [executor.submit(download_one, url, failed, final_round)
                               for url in remaining]
                    cf.wait(futures)

            if not failed:
                remaining = []
                break
            remaining = [url for url, _ in failed]

        pending = [url for url in urls if url not in completed]
        if pending:
            failed_urls = set(remaining)
            restart = {url for url in pending
                       if url in overwrite and (url not in started or url in failed_urls)}
            self.q.put((EV_RESUME, {"urls": pending,
                                    "overwrite": restart,
                                    "targets": dict(targets)}))

        failed_total = 0 if self.stop else len(remaining)
        verb = "Stopped by user" if self.stop else "Finished"
        self.q.put((EV_DONE, f"{verb}: {ok} ok, {failed_total} failed."))

    def _on_progress(self, name: str, done: int, total: int | None, speed: float) -> None:
        self.q.put((EV_LIVE, (name, done, total, speed)))

    def _poll(self) -> None:
        """Drain queued worker events for at most ~30 ms, then yield to Tk.

        A content/size check can queue thousands of progress and batch events.
        Draining the whole backlog in one callback freezes the window, so each
        tick is time-boxed and the remaining events are handled on a short
        follow-up timer.
        """
        deadline = time.monotonic() + 0.03
        while True:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle_event(kind, payload)
            except Exception as error:  # noqa: BLE001 - keep the UI alive
                try:
                    self._append(f"[poll error] {error}")
                except Exception:  # noqa: BLE001
                    pass
            if time.monotonic() >= deadline:
                break
        self._persist_selection()
        self._flush_folder_updates()
        now = time.monotonic()
        if now - self._stats_at >= 0.25:
            self._stats_at = now
            self._refresh_stats()
        delay = 15 if not self.q.empty() else 120
        self.root.after(delay, self._poll)

    def _handle_event(self, kind: str, payload) -> None:  # noqa: ANN001
        if kind == EV_LOG:
            self._append(payload)
        elif kind == EV_FILES:
            self._stage_saved_selection()
            self._show_files(payload)
            self._apply_restored_selection()  # only finished folders are ticked
        elif kind == EV_SCAN_PROGRESS:
            self._on_scan_progress(*payload)
        elif kind == EV_SIZING_START:
            generation, total, cached, *rest = payload
            if generation == self._load_gen:
                self._begin_sizing(total, cached, bool(rest[0]) if rest else False)
        elif kind == EV_SIZE_PROGRESS:
            generation, done, total = payload
            if generation == self._load_gen:
                self._on_size_progress(done, total)
        elif kind == EV_SIZE_BATCH:
            generation, results = payload
            if generation == self._load_gen:
                self._apply_size_results(results)
        elif kind == EV_SIZES_DONE:
            if payload.get("generation") == self._load_gen:
                self._finish_sizing(payload)
        elif kind == EV_CONTENT_START:
            if payload == self._load_gen:
                self._maybe_start_content_check()
        elif kind == EV_CONTENT_BATCH:
            generation, outcomes = payload
            if generation == self._load_gen:
                self._apply_content_batch(outcomes)
        elif kind == EV_CONTENT_PROGRESS:
            generation, done, total, repacked = payload
            if generation == self._load_gen:
                self._on_content_progress(done, total, repacked)
        elif kind == EV_CONTENT_DONE:
            self._finish_content_check(payload)
        elif kind == EV_DUPLICATES:
            self._handle_duplicates(payload)
        elif kind == EV_START:
            if self.tree.exists(payload):
                self.tree.item(payload, tags=("downloading",))
                self.tree.set(payload, "status", "Downloading\u2026")
        elif kind == EV_LIVE:
            self._update_live(*payload)
        elif kind == EV_COMPLETE:
            self._mark_complete(*payload)
        elif kind == EV_FAILED:
            self._mark_failed(*payload)
        elif kind == EV_RETRYING:
            self._mark_retrying(*payload)
        elif kind == EV_STOPPED:
            self._mark_stopped(*payload)
        elif kind == EV_ERROR:
            self._show_error(payload)
        elif kind == EV_DONE:
            self._finish_run(payload)
        elif kind == EV_POST_RUN:
            result, has_compare = payload
            self._apply_post_run(result)
            self.status_label.configure(text=(
                f"Refreshed {len(result.rows):,} downloaded file(s) from disk."))
            if has_compare:
                self._refresh_index_label()
        elif kind == EV_STATUS:
            self.status_label.configure(text=str(payload))
        elif kind == EV_INDEX_PROGRESS:
            self._on_index_progress(*payload)
        elif kind == EV_INDEX_DONE:
            self._on_index_done(payload)
        elif kind == EV_INDEX_INFO:
            self._set_index_label(payload)
        elif kind == EV_COMPARE:
            self._apply_comparison(payload)
        elif kind == EV_COMPARE_PROGRESS:
            self._on_compare_progress(*payload)
        elif kind == EV_RESUME:
            self._resume_state = payload
            self._save_queue_state(payload)
            self.resume_btn.configure(state="normal")
            self._append(f"{len(payload['urls']):,} file(s) were not downloaded; "
                         "press Resume to continue them.")
        elif kind == EV_LOAD_PROGRESS:
            self._on_load_progress(*payload)
        elif kind == EV_RSS:
            self._handle_rss(payload)
        elif kind == EV_UPDATE:
            self._handle_update(payload)
        elif kind == EV_VERIFY:
            self._handle_verify(payload)
        elif kind == EV_VERIFY_PROGRESS:
            self.status_label.configure(text=f"Verifying\u2026 {payload:,} file(s) hashed")
        elif kind == EV_LOGIN:
            self._handle_login(payload)
        elif kind == EV_ALLOWANCE:
            self._handle_allowance(payload)

    # -- scan and size progress (GUI thread) -------------------------------- #
    def _on_scan_progress(self, done: int, pending: int) -> None:
        total = done + pending
        self._progress.add_sample(done, time.monotonic())
        self._set_bar(done, total)
        self.status_label.configure(
            text=f"Scanning\u2026 {done:,} folder(s) read, {pending:,} queued")
        self._set_eta(self._progress.eta_seconds(done, total))

    def _set_eta(self, seconds: float | None) -> None:
        self.eta_label.configure(
            text=f"ETA: ~{format_eta(seconds)}" if seconds is not None else "ETA: \u2014")

    def _begin_sizing(self, total: int, cached: int = 0,
                      content: bool = False) -> None:
        self._sizing = True
        self._file_content.clear()
        self._repacked_paths.clear()
        self._size_total = total
        self._size_cached = cached
        self._size_combines_content = content
        self._progress.reset()
        self._set_bar(0, total)
        self.status_label.configure(text=self._sizing_text(0, total))
        self.stop_btn.configure(state="normal")
        cached_note = f" ({cached:,} already known from the cache)" if cached else ""
        what = ("sizes and archive contents" if content else "sizes")
        self._append(f"Fetching {what} for {total:,} file(s){cached_note} in the "
                     "background; the list stays usable.")

    def _sizing_text(self, done: int, total: int) -> str:
        if self._size_combines_content:
            text = f"Checking sizes & contents: {done:,}/{total:,}"
            if self._size_cached:
                text += f" ({self._size_cached:,} sizes from cache)"
            return text
        if self._size_cached:
            return (f"Sizes: using cached sizes for {self._size_cached:,} files, "
                    f"fetching {done:,}/{total:,}")
        return f"Fetching sizes: {done:,}/{total:,}"

    def _on_size_progress(self, done: int, total: int) -> None:
        self._progress.add_sample(done, time.monotonic())
        self._set_bar(done, total)
        self.status_label.configure(text=self._sizing_text(done, total))
        self._set_eta(self._progress.eta_seconds(done, total))

    def _apply_size_results(self, results) -> None:  # noqa: ANN001
        done_urls: list[str] = []
        for row in results:
            url, status, _local_date, local_size, remote_size, local_path = row[:6]
            detail = row[6] if len(row) > 6 else None
            local_note = row[9] if len(row) > 9 else None
            if len(row) > 7 and row[7]:
                self._content_checked.add(url)
            if status == SIZE_DIFF:
                status = UPDATE
            old_status = self._file_update.get(url)
            if detail == REPACKED:
                self._file_content[url] = detail
                self._repacked_paths.add(str(local_path))
            self._file_update[url] = status
            if old_status is not None:
                self._adjust_final_file(url, old_status, status)
            self._file_remote_size[url] = remote_size
            self._file_local_path[url] = Path(local_path)
            self._file_local_size[url] = local_size
            self._file_local_date[url] = _local_date
            if local_note is not None:
                self._set_file_local_note(url, local_note)
            if self.tree.exists(url):
                self.tree.set(url, "size",
                              human_bytes(remote_size) if remote_size is not None
                              else "?")
            if len(row) > 8:
                if row[8]:
                    done_urls.append(url)
            elif status != CHECKING:
                done_urls.append(url)
        self._clear_urls_pending(done_urls)
        for row in results:
            self._display_file_status(row[0])
        self._flush_folder_updates()

    def _finish_sizing(self, payload: dict) -> None:
        self._sizing = False
        self._set_eta(None)
        stopped = bool(payload.get("stopped"))
        if stopped:
            self._mark_pending_stopped()
        self._rebuild_folder_summaries()
        counts = {NEW: 0, UPDATE: 0, CURRENT: 0}
        for url in self._iid_by_name.values():
            if self._is_url_pending(url):
                continue
            status = self._file_update.get(url, CURRENT)
            if status == SIZE_DIFF:
                status = UPDATE
            counts[status] = counts.get(status, 0) + 1
        self._apply_restored_selection()
        self._apply_change_filter()
        known, total = payload.get("known", 0), payload.get("total", 0)
        if not stopped:
            self._set_bar(1, 1, finished=True)
        if not self.controller.busy and not self._download_running:
            self.stop_btn.configure(state="disabled")
        suffix = " (stopped)" if stopped else ""
        done_label = ("Sizes & contents checked" if self._size_combines_content
                      else "Sizes fetched")
        self.status_label.configure(
            text=f"{done_label}: {known:,}/{total:,}{suffix}")
        ignored = int(payload.get("ignored", 0) or 0)
        self._append(self._compare_summary(counts, ignored))
        if payload.get("summary"):
            self._append(payload["summary"])
        self._append_date_note(ignored)
        matched = payload.get("matched_by_name") or []
        if matched:
            self._append(f"{len(matched):,} matched by name in other folders.")
        self._refresh_stats()
        if not stopped:
            self._maybe_start_content_check()

    def _maybe_start_content_check(self) -> None:
        """Compare Update .7z / .zip rows by content; never blocks the list."""
        if not self.content_check.get() or self._content_running or self._sizing:
            return
        statuses = {url: self._file_update.get(url, CURRENT)
                    for url in self._iid_by_name.values()}
        dates = {url: (day.isoformat() if day else None)
                 for url, day in self._file_remote_date.items()}
        candidates = candidates_for(statuses, self._file_local_path,
                                    self._file_remote_size, dates)
        candidates = [item for item in candidates
                      if item.url not in self._content_checked]
        if not candidates:
            return
        base = self._scan_base_url or clean_url(self.url.get())
        cache_path = content_cache_path(self.cache_dir, base)
        opts = self._opts()
        generation = self._load_gen
        total = len(candidates)
        self._content_running = True
        self._content_cancel = False
        self._content_progress = ProgressEstimator()
        self._set_bar(0, total)
        self.stop_btn.configure(state="normal")
        self.status_label.configure(text=self._content_text(0, total, 0))
        self._append(f"Checking the contents of {total:,} archive(s) whose size "
                     "differs; the list stays usable.")

        def worker() -> None:
            client = RDownloaderClient(opts)
            client.start = base
            cache = SignatureCache(cache_path)  # load the large JSON off the GUI thread
            try:
                totals = run_content_check(
                    client, cache, candidates,
                    on_outcomes=lambda batch: self.q.put(
                        (EV_CONTENT_BATCH, (generation, batch))),
                    on_progress=lambda done, count, repacked: self.q.put(
                        (EV_CONTENT_PROGRESS, (generation, done, count, repacked))),
                    stop_check=lambda: self._content_cancel or generation != self._load_gen)
                stopped = self._content_cancel or generation != self._load_gen
                payload = (generation, totals, None, stopped)
            except Exception as error:  # noqa: BLE001 - reported in the log
                payload = (generation, None, str(error), False)
            finally:
                client.close()
            self.q.put((EV_CONTENT_DONE, payload))

        threading.Thread(target=worker, name="content-check", daemon=True).start()

    @staticmethod
    def _content_text(done: int, total: int, repacked: int) -> str:
        return (f"Checking contents: {done:,}/{total:,} \u00b7 "
                f"{repacked:,} repacked")

    def _apply_content_batch(self, outcomes) -> None:  # noqa: ANN001
        outcomes = list(outcomes)
        flipped = apply_outcomes(self._file_update, self._file_content, outcomes)
        for url in flipped:
            self._adjust_final_file(url, UPDATE, CURRENT)
            local = self._file_local_path.get(url)
            if local is not None:
                self._repacked_paths.add(str(local))
        self._clear_urls_pending([url for url, _outcome in outcomes])
        for url, _outcome in outcomes:
            self._display_file_status(url)
        self._flush_folder_updates()

    def _on_content_progress(self, done: int, total: int, repacked: int) -> None:
        self._content_progress.add_sample(done, time.monotonic())
        self._set_bar(done, total)
        self.status_label.configure(text=self._content_text(done, total, repacked))
        self._set_eta(self._content_progress.eta_seconds(done, total))

    def _finish_content_check(self, payload) -> None:  # noqa: ANN001
        generation, totals, error, stopped = payload
        self._content_running = False
        self._content_cancel = False
        self._set_eta(None)
        if not (self._sizing or self._download_running or self.controller.busy):
            self.stop_btn.configure(state="disabled")
        if generation != self._load_gen:
            return
        if error is not None:
            self._mark_pending_stopped()
            self._rebuild_folder_summaries()
            self._apply_change_filter()
            self._refresh_stats()
            self._append(f"Content check failed: {error}")
            self.status_label.configure(text="Content check failed (see log)")
            return
        if stopped:
            self._mark_pending_stopped()
        suffix = " (stopped early)" if stopped else ""
        self._append(totals.line() + suffix)
        for url in totals.samples:
            name = unquote(urlparse(url).path).rsplit("/", 1)[-1]
            self._append(f"  {UPDATE_CHANGED_LABEL}: {name}")
        self.status_label.configure(
            text=f"Content check: {totals.identical:,} repacked of "
                 f"{totals.compared:,} compared{suffix}")
        self._rebuild_folder_summaries()
        self._apply_change_filter()
        self._refresh_stats()

    def _report_rows(self) -> list[tuple]:
        """Compare rows for the CSV, with flipped archives labelled as repacked."""
        rows: list[tuple] = []
        for row in self._compare_rows:
            status = row[0]
            if (status in (UPDATE, CURRENT) and len(row) > 3
                    and str(row[3]) in self._repacked_paths):
                rows.append((CURRENT_REPACKED_LABEL,) + tuple(row[1:]))
            else:
                rows.append(tuple(row))
        return rows

    def _finish_run(self, message: str) -> None:
        self.controller.finish()
        self._download_running = False
        if not self.stop:
            self._set_bar(1, 1, finished=True)
        self._set_eta(None)
        self.load_btn.configure(state="normal")
        self.status_label.configure(text=message)
        self.run_end = time.monotonic()
        self._speeds.clear()
        self.total_speed.configure(text=message)
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.retry_btn.configure(state="normal" if self.failed_urls else "disabled")
        self.failures_btn.configure(
            state="normal" if self.failures else "disabled",
            text=f"Failed ({len(self.failures)})" if self.failures else "Failed")
        if self._run_site_id:
            site = site_by_id(self._run_site_id)
            if site is not None:
                allowance = self._allowance_text(site)
                if allowance:
                    self._append(allowance)
        if self._run_manifest is not None:
            manifest_path = self._run_manifest.finish()
            self._run_manifest = None
            if manifest_path is not None:
                self._append(f"Run manifest: {manifest_path}")
        if self._resume_state is None:
            clear_queue(self.queue_path)
        self._start_post_run_refresh()

    def _start_post_run_refresh(self) -> None:
        """Re-read every file of the finished run from disk, off the GUI thread.

        The rows are decided from the files as they are now, not from what the
        worker reported. The compare folder's saved index is updated only for
        the folders that received files.
        """
        urls = list(self._run_urls)
        self._run_urls = []
        if not urls:
            return
        compare_text = self.compare_var.get().strip()
        compare_root = normalize_user_path(compare_text) if compare_text else None
        cache_path = None
        if (compare_root is not None and self._cache_local_index_enabled
                and not self._index_runner.running):
            cache_path = index_cache_path(self.cache_dir, compare_root)
        files: list[RunFile] = []
        for url in urls:
            # The place the worker really wrote wins over the planned target.
            written = self._run_written.get(url)
            target = written or self._run_targets.get(url) or self._file_local_path.get(url)
            previous = self._file_update.get(url, NEW)
            expected = self._run_expected.get(url)
            files.append(RunFile(
                url=url,
                target=Path(target) if target is not None else None,
                remote_size=self._file_remote_size.get(url),
                remote_date=self._file_remote_date.get(url),
                previous_status=NEW if previous == NEW else UPDATE,
                reported_ok=url in self._run_completed,
                expected=Path(expected) if expected is not None else None))
        self.status_label.configure(text="Re-reading the downloaded files\u2026")

        def worker() -> None:
            try:
                result = refresh_run_files(files, compare_root=compare_root,
                                           cache_path=cache_path)
            except Exception as error:  # noqa: BLE001 - the run result must still show
                self.q.put((EV_LOG, f"[refresh] could not re-read the files: {error}"))
                return
            if result.listings and compare_root is not None:
                key = str(normalize_user_path(compare_root)).casefold()
                with self._name_index_lock:
                    index = self._name_index_cache.get(key)
                    if index is not None:
                        index.replace_directories(result.listings)
            self.q.put((EV_POST_RUN, (result, compare_root is not None)))

        threading.Thread(target=worker, daemon=True).start()

    def _sync_failure_buttons(self) -> None:
        self.retry_btn.configure(state="normal" if self.failed_urls else "disabled")
        self.failures_btn.configure(
            state="normal" if self.failures else "disabled",
            text=f"Failed ({len(self.failures)})" if self.failures else "Failed")

    def _update_speed_label(self) -> None:
        total_bps = sum(self._speeds.values())
        self.total_speed.configure(
            text=f"Total: {total_bps / 1048576:.2f} MB/s   |   Active: {len(self._speeds)} file(s)")

    def _refresh_stats(self) -> None:
        """Update the statistics bar: counts, volume, speed and ETA."""
        stats = self.stats
        finished = stats["done"] + stats["skipped"] + stats["failed"] + stats["stopped"]
        remaining = max(0, self.run_total - finished) if self.run_total else len(self.selected)

        parts = [f"Scanned: {self.total_discovered}", f"Selected: {len(self.selected)}"]
        if self.total_discovered:
            if self._has_pending_rows():
                parts += [f"New: \u2014", f"Updates: \u2014",
                          f"Sizes: \u2014", f"Current: \u2014"]
            else:
                parts += [f"New: {self.remote_stats['new']:,}",
                          f"Updates: {self.remote_stats['update']:,}",
                          f"Sizes: {self.remote_stats['size']:,}",
                          f"Current: {self.remote_stats['current']:,}"]
            if self._removed_files:
                parts.append(f"To delete: {len(self._removed_files):,}")
        if self.run_total:
            parts += [f"Done: {stats['done']}", f"Skipped: {stats['skipped']}"]
            if stats["failed"]:
                parts.append(f"Failed: {stats['failed']}")
            if stats["stopped"]:
                parts.append(f"Stopped: {stats['stopped']}")
            parts.append(f"Remaining: {remaining}")

        # Estimate total volume from known sizes; unknown files use the average.
        known = sum(self.file_sizes.values())
        active = len(self._speeds)
        unknown_files = max(0, remaining - active) if self.run_total else 0
        average_size = known / len(self.file_sizes) if self.file_sizes else 0
        estimated_total = known + unknown_files * average_size
        remaining_bytes = max(0, int(estimated_total) - self.bytes_done)

        volume = f"Volume: {human_bytes(self.bytes_done)}"
        if estimated_total > self.bytes_done:
            volume += f"/{human_bytes(int(estimated_total))}"
        parts.append(volume)

        speed = self.speed_ema
        if not speed and self.run_start:
            elapsed = (self.run_end or time.monotonic()) - self.run_start
            if elapsed > 1:
                speed = self.bytes_done / elapsed
        if speed > 0:
            parts.append(f"Speed: {format_speed(speed)}")
            if remaining_bytes > 0 and not self.run_end:
                parts.append(f"ETA: ~{format_eta(remaining_bytes / speed)}")

        self.stats_label.configure(text="   |   ".join(parts))

        total = self.run_total or self.total_discovered
        state = self.controller.state.value.capitalize()
        self.state_label.configure(text=f"State: {state}")
        self.remaining_label.configure(text=f"Files: {remaining}/{total}" if total
                                       else "Files: 0/0")
        self.speed_status_label.configure(
            text=f"Speed: {format_speed(speed)}" if speed > 0 else "Speed: —")
        if self.controller.state.value == "downloading":
            if speed > 0 and remaining_bytes > 0 and not self.run_end:
                self.eta_label.configure(text=f"ETA: ~{format_eta(remaining_bytes / speed)}")
            else:
                self.eta_label.configure(text="ETA: —")
        elif not (self._sizing or self.controller.busy):
            self.eta_label.configure(text="ETA: —")
        site = self._current_site()
        limit = self._site_limit(site) if site is not None else 0
        if limit:
            self.allowance_status_label.configure(
                text=allowance_text(site.name, self.limits.used(site.id), limit))
        else:
            self.allowance_status_label.configure(text="")
        busy = (self._download_running or self._sizing or self._comparing
                or self.controller.busy)
        self._update_download_buttons(busy)
        if self.controller.state.value == "downloading" and self.run_total:
            if self._run_total_bytes:
                done_units = self.bytes_done + sum(self._live_done.values())
                total_units = self._run_total_bytes
            else:  # no sizes known: fall back to counting finished files
                done_units = finished
                total_units = self.run_total
            self._set_bar(done_units, total_units)
            self._progress.add_sample(done_units, time.monotonic())
            self._set_eta(self._progress.eta_seconds(done_units, total_units))


def run_gui() -> int:
    enable_high_dpi()
    try:
        root = tk.Tk()
    except Exception as error:  # noqa: BLE001
        print(f"GUI unavailable (needs Python with Tk): {error}")
        return 1
    apply_dpi_scaling(root)

    instance = SingleInstance()
    if not instance.acquire():
        messagebox.showinfo(APP_NAME, "RDownloader is already running.")
        root.destroy()
        return 1

    log_path = setup_logging(state_dir() / "logs")
    logging.getLogger("rdownloader").info("RDownloader %s starting", APP_VERSION)
    App(root, log_path)
    install_exception_hook(root)
    try:
        root.mainloop()
    finally:
        instance.release()
    return 0




