"""Treeview rows, sorting, selection and folder grouping."""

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

from ..cache import PageCache, ScanCache
from ..archive_sig import is_archive_pair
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
from ..runlog import RunManifest
from ..state import STATE_FILE, DoneRegistry, GuiSettings, valid_window_geometry
from ..theme import apply_dpi_scaling, apply_theme, enable_high_dpi
from ..util import (
    CURRENT,
    NEW,
    REMOVED,
    SIZE_DIFF,
    UPDATE,
    ListingEntry,
    LocalFileIndex,
    app_dir,
    clean_url,
    compare_file,
    compare_stat,
    display_path_for,
    format_eta,
    format_speed,
    human_bytes,
    parse_size,
    local_path_for,
    normalize_user_path,
    path_in,
)
from .common import *  # noqa: F401,F403


class TreeModelMixin:
    def _set_file_selected(self, iid: str, selected: bool) -> None:
        if iid.startswith(REMOVED_IID_PREFIX):
            return  # removed rows are never selected, so never downloaded
        if not self.tree.exists(iid) or self._is_folder(iid):
            return
        if self._is_url_pending(iid):
            return  # status is not final until the whole folder finishes
        if self._row_tag(iid) in ("done", "skipped", "downloading", "failed"):
            return
        changed = (iid in self.selected) != selected
        if selected:
            self.selected.add(iid)
            self._session_ticks.add(iid)  # ticked by hand: counts even if Current
            self.tree.item(iid, tags=(PENDING,))
            self.tree.set(iid, "status", "Pending")
        else:
            self.selected.discard(iid)
            self.tree.item(iid, tags=(EXCLUDED,))
            self.tree.set(iid, "status", "Not selected")
        self.tree.set(iid, "sel", CHECKED if selected else UNCHECKED)
        if changed:
            self._mark_selection_dirty()
            delta = 1 if selected else -1
            for key in self._file_folders.get(iid, ()):
                self._folder_selected[key] = max(0, self._folder_selected.get(key, 0) + delta)
                self._refresh_folder_check(key)

    def _refresh_folder_check(self, key: str) -> None:
        iid = self._folders.get(key)
        if iid is None:
            return
        selectable = self._folder_selectable.get(key, 0)
        selected = self._folder_selected.get(key, 0)
        if selectable and selected >= selectable:
            glyph = CHECKED
        elif selected:
            glyph = PARTIAL
        else:
            glyph = UNCHECKED
        self.tree.set(iid, "sel", glyph)

    def _retire_file(self, url: str) -> None:
        """Drop a finished file from the selectable/selected counters."""
        if url not in self.selected:
            return
        self.selected.discard(url)
        self.tree.set(url, "sel", UNCHECKED)
        for key in self._file_folders.get(url, ()):
            self._folder_selectable[key] = max(0, self._folder_selectable.get(key, 0) - 1)
            self._folder_selected[key] = max(0, self._folder_selected.get(key, 0) - 1)
            self._refresh_folder_check(key)

    def _toggle_file(self, iid: str) -> None:
        self._set_file_selected(iid, iid not in self.selected)

    def _descendant_files(self, iid: str):
        for child in self.tree.get_children(iid):
            if child.startswith(REMOVED_IID_PREFIX):
                continue
            if self._is_folder(child):
                yield from self._descendant_files(child)
            else:
                yield child

    def _set_folder_selected(self, iid: str, selected: bool) -> None:
        for url in list(self._descendant_files(iid)):
            self._set_file_selected(url, selected)

    def _show_tree_menu(self, event: tk.Event) -> str:
        iid = self.tree.identify_row(event.y)
        if not iid and self.tree.identify_region(event.x, event.y) == "heading":
            return self._show_column_menu(event)
        if iid:
            self.tree.focus(iid)
            self.tree.selection_set(iid)
            if self._is_folder(iid):
                # Highlight the folder and tick everything beneath it.
                self._set_folder_selected(iid, True)
        menu = self._build_tree_menu(iid)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _build_tree_menu(self, iid: str) -> tk.Menu:
        """Build the right-click menu for the row under the cursor."""
        menu = tk.Menu(self.root, tearoff=0)

        if iid and self._is_folder(iid):
            is_open = bool(self.tree.item(iid, "open"))
            menu.add_command(label="Collapse folder" if is_open else "Expand folder",
                             command=lambda: self._toggle_folder(iid))
            menu.add_command(label="Select folder contents",
                             command=lambda: self._set_folder_selected(iid, True))
            menu.add_command(label="Deselect folder contents",
                             command=lambda: self._set_folder_selected(iid, False))
            menu.add_command(label="Compare this folder with local folder\u2026",
                             command=lambda: self._compare_folder_menu(iid))
            menu.add_command(label="Check RSS for new files here",
                             command=lambda: self._start_rss_check(iid))
            menu.add_separator()
        elif iid and not iid.startswith(REMOVED_IID_PREFIX):
            if iid in self.selected:
                menu.add_command(label="Deselect this file",
                                 command=lambda: self._set_file_selected(iid, False))
            else:
                can_select = self._row_tag(iid) not in ("done", "skipped",
                                                        "downloading", "failed")
                menu.add_command(label="Select this file",
                                 command=lambda: self._set_file_selected(iid, True),
                                 state="normal" if can_select else "disabled")
            menu.add_command(label="Copy URL", command=lambda: self._copy_to_clipboard(iid),
                             accelerator="Ctrl+C")
            if self._row_tag(iid) == "downloading":
                menu.add_command(label="Cancel download",
                                 command=lambda: self._cancel_file(iid))
            menu.add_command(label="Check RSS for this game",
                             command=lambda: self._start_rss_check("", iid))
            menu.add_separator()

        if iid and self._is_folder(iid):
            removed_here = self._removed_iids_under(iid)
            menu.add_command(label="Review files to delete in this folder\u2026",
                             command=lambda: self._show_removed_list(
                                 removed_here, "Files to delete in this folder"),
                             state="normal" if removed_here else "disabled")
            menu.add_separator()

        if not iid:
            menu.add_command(label="Compare all with local folder\u2026",
                             command=lambda: self._ask_compare_folder(""))
            menu.add_command(label="Update local index",
                             command=self.start_local_index)
            menu.add_command(label="Check RSS for whole site",
                             command=lambda: self._start_rss_check(""))
            menu.add_separator()

        menu.add_command(label="Select All", command=self._select_all,
                         state="normal" if self.files else "disabled", accelerator="Ctrl+A")
        menu.add_command(label="Deselect All", command=self._deselect_all,
                         accelerator="Ctrl+Shift+A")
        menu.add_command(label="Select new + updates", command=self._select_changed,
                         accelerator="Ctrl+Shift+U")
        menu.add_separator()
        menu.add_command(label="Expand All", command=self._expand_all, accelerator="Ctrl+E")
        menu.add_command(label="Collapse All", command=self._collapse_all,
                         accelerator="Ctrl+Shift+E")
        menu.add_separator()
        can_download = bool(self.selected) and not self._download_running
        menu.add_command(label="Download Selected", command=self.start,
                         state="normal" if can_download else "disabled", accelerator="Ctrl+D")
        menu.add_command(label="Download All (new + updates)", command=self.start_all,
                         state="disabled" if self._download_running else "normal",
                         accelerator="Ctrl+Shift+D")
        menu.add_command(label="Resume stopped download", command=self.resume_download,
                         state="normal" if (self._resume_state and
                                            not self._download_running)
                         else "disabled", accelerator="Ctrl+Shift+R")
        menu.add_command(label="Retry failed downloads", command=self._retry_failed,
                         state="normal" if (self.failed_urls and
                                            not self._download_running)
                         else "disabled")
        return menu

    def _show_log_menu(self, event: tk.Event) -> str:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Copy", command=self._copy_log_selection)
        menu.add_command(label="Copy all", command=lambda: self._copy_to_clipboard(
            self.log.get("1.0", "end-1c")))
        menu.add_command(label="Select All", command=self._select_log_text)
        menu.add_separator()
        menu.add_command(label="Clear log", command=self._clear_log)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _copy_log_selection(self) -> None:
        try:
            text = self.log.get("sel.first", "sel.last")
        except tk.TclError:
            text = self.log.get("1.0", "end-1c")
        self._copy_to_clipboard(text)

    def _select_log_text(self) -> None:
        self.log.tag_add("sel", "1.0", "end-1c")

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    @staticmethod
    def _size_sort_value(text: str) -> float:
        # Same parser/base as the labels that human_bytes() writes; a folder's
        # approximate "~" prefix is ignored, "—" (unknown) sorts first.
        text = (text or "").lstrip("~").strip()
        if not text or text in ("\u2014", "?", SIZE_WAITING):
            return -1.0
        value = parse_size(text)
        return -1.0 if value is None else float(value)

    def _sort_key(self, iid: str, column: str):
        if column == "name":
            return self.tree.item(iid, "text").lower()
        if column in ("size", "local_size"):
            return self._size_sort_value(self.tree.set(iid, column))
        if column in ("modified", "local", "local_date"):
            return self.tree.set(iid, column) or ""
        if column == "update":
            return update_sort_rank(self.tree.set(iid, "update"))
        return self.tree.set(iid, column).lower()

    def _apply_sort(self) -> None:
        if not self._sort_column:
            return
        reverse = self._sort_reverse
        commands: list[str] = []

        def flush() -> None:
            if commands:
                self.tree.tk.eval("\n".join(commands))
                commands.clear()

        def sort_level(parent: str) -> None:
            children = list(self.tree.get_children(parent))
            folders = [child for child in children if self._is_folder(child)]
            files = [child for child in children if not self._is_folder(child)]
            key = lambda child: self._sort_key(child, self._sort_column)  # noqa: E731
            folders.sort(key=key, reverse=reverse)
            files.sort(key=key, reverse=reverse)
            ordered = folders + files
            for index, child in enumerate(ordered):
                commands.append(self._move_command(child, parent, index))
                if len(commands) >= 1000:
                    flush()
            flush()
            for child in ordered:
                if self._is_folder(child):
                    sort_level(child)

        sort_level("")

    def _update_headings(self) -> None:
        labels = {"name": "File", "sel": "Sel", "size": "Remote size",
                  "local_size": "Local size", "modified": "Remote date",
                  "local_date": "Local date", "local": "Match", "tags": "Tags",
                  "update": "Update", "status": "Status"}
        for column, label in labels.items():
            suffix = ""
            if column == self._sort_column:
                suffix = " \u25bc" if self._sort_reverse else " \u25b2"
            self.tree.heading("#0" if column == "name" else column, text=label + suffix)

    def _sort_by(self, column: str) -> None:
        if column == self._sort_column:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_column = column
            self._sort_reverse = False
        self._apply_change_filter()
        self._update_headings()

    def _capture_tree_order(self) -> None:
        order: list[tuple[str, str, int]] = []

        def walk(parent: str) -> None:
            for index, iid in enumerate(self.tree.get_children(parent)):
                order.append((iid, parent, index))
                if self._is_folder(iid):
                    walk(iid)

        walk("")
        self._tree_order = order

    def _normalize_tree(self) -> None:
        commands: list[str] = []
        for iid, parent, index in self._tree_order:
            if self.tree.exists(iid):
                commands.append(self._move_command(iid, parent, index))
                if len(commands) >= 1000:
                    self.tree.tk.eval("\n".join(commands))
                    commands.clear()
        if commands:
            self.tree.tk.eval("\n".join(commands))

    def _apply_change_filter(self, force: bool = False) -> None:
        """Re-apply the sort/only-changes layout when it can change the tree.

        With no sort and no only-changes filter this is a no-op, so the
        high-volume content/size batches do not move every row on each event.
        """
        active = bool(self.only_changes.get())
        if not (force or active or self._sort_column or self._filter_was_active):
            return
        self._normalize_tree()
        if self._sort_column:
            self._apply_sort()
        self._capture_tree_order()
        self._filter_was_active = active
        if not active:
            return

        hidden: set[str] = set()
        for url in self._iid_by_name.values():
            # Pending files carry no final status yet, so they are hidden too;
            # their folder row stays visible with "Pending...".
            if (self._is_url_pending(url)
                    or self._file_update.get(url, CURRENT) == CURRENT):
                if self.tree.exists(url):
                    self.tree.detach(url)
                hidden.add(url)

        folder_files: dict[str, set[str]] = {}
        for url, keys in self._file_folders.items():
            for key in keys:
                folder_files.setdefault(key, set()).add(url)
        for key, iid in self._folders.items():
            if self._folder_pending.get(key, 0) > 0:
                continue  # keep a pending folder visible even when empty
            files = folder_files.get(key)
            if files and files <= hidden and self.tree.exists(iid):
                self.tree.detach(iid)

    def _toggle_change_filter(self) -> None:
        self._apply_change_filter()
        self._append("Showing only new/updated files."
                     if self.only_changes.get() else "Showing all files.")

    def _row_tag(self, iid: str) -> str:
        tags = self.tree.item(iid, "tags")
        return tags[0] if tags else ""

    @staticmethod
    def _is_folder(iid: str) -> bool:
        return iid.startswith(FOLDER_PREFIX)

    def _toggle_folder(self, iid: str) -> None:
        try:
            self.tree.item(iid, open=not bool(self.tree.item(iid, "open")))
        except tk.TclError:
            pass

    def _expand_all(self) -> None:
        for iid in self._folders.values():
            self.tree.item(iid, open=True)

    def _collapse_all(self) -> None:
        for iid in self._folders.values():
            self.tree.item(iid, open=False)

    def _select_all(self) -> None:
        urls = [url for url in self.files if not self._is_url_pending(url)]
        if self.only_changes.get():
            urls = [url for url in urls
                    if self._file_update.get(url) != CURRENT]
        for url in urls:
            self._set_file_selected(url, True)

    def _select_statuses(self, statuses: tuple[str, ...]) -> None:
        for url in self.files:
            if (not self._is_url_pending(url)
                    and self._file_update.get(url) in statuses):
                self._set_file_selected(url, True)

    def _select_new(self) -> None:
        """Tick every file whose comparison status is New."""
        self._select_statuses((NEW,))

    def _select_updates(self) -> None:
        """Tick every file whose comparison status is Update (or Size differs)."""
        self._select_statuses((UPDATE, SIZE_DIFF))

    def _compare_folder_menu(self, folder_iid: str) -> None:
        """Compare one remote folder with the main window's compare folder.

        Prompts for a local folder first when the compare field is empty.
        """
        if not self.compare_var.get().strip():
            chosen = filedialog.askdirectory(
                title="Choose the local folder to compare with",
                initialdir=self.out.get().strip() or ".")
            if not chosen:
                return
            self.compare_var.set(str(normalize_user_path(chosen)))
        self.tree.selection_set(folder_iid)
        self.tree.focus(folder_iid)
        self.recompare_all()

    def _select_changed(self) -> None:
        """Tick every finished file marked New, Update or Size differs."""
        for url, state in self._file_update.items():
            if state in (NEW, UPDATE, SIZE_DIFF) and not self._is_url_pending(url):
                self._set_file_selected(url, True)

    def _deselect_all(self) -> None:
        for url in self._iid_by_name.values():
            self._set_file_selected(url, False)

    def _on_tree_click(self, event: tk.Event) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        shift = bool(event.state & 0x0001)
        control = bool(event.state & 0x0004)
        column = self.tree.identify_column(event.x)

        # Clicking the tick box column always toggles selection (never expands).
        if column == "#1":
            if self._is_folder(iid):
                selectable = self._folder_selectable.get(iid, 0)
                selected = self._folder_selected.get(iid, 0)
                self._set_folder_selected(iid, not (selectable and selected >= selectable))
            elif shift and self._anchor:
                self._select_file_range(self._anchor, iid,
                                        select=not control)
            else:
                self._toggle_file(iid)
            self._anchor = iid
            return

        if self._is_folder(iid):
            # Clicks on the +/- indicator are already handled by the treeview itself.
            if "indicator" in (self.tree.identify_element(event.x, event.y) or ""):
                self._anchor = iid
                return
            if shift and self._anchor:
                self._select_file_range(self._anchor, iid, select=not control)
                return
            self._toggle_folder(iid)
            self._anchor = iid
            return

        if shift and self._anchor:
            self._select_file_range(self._anchor, iid, select=not control)
            return

        if self._row_tag(iid) in ("done", "skipped", "downloading", "failed"):
            self._anchor = iid
            return
        self._toggle_file(iid)
        self._anchor = iid

    def _file_order(self) -> list[str]:
        """All file rows in tree order, independent of collapsed folders."""
        order: list[str] = []

        def walk(parent: str) -> None:
            for child in self.tree.get_children(parent):
                if self._is_folder(child):
                    walk(child)
                else:
                    order.append(child)

        walk("")
        return order

    def _select_file_range(self, anchor: str, target: str, select: bool = True) -> None:
        """Apply *select* to every file between two rows (folder rows = subtree)."""
        if not anchor or not target or anchor == target:
            return
        order = self._file_order()
        positions = {url: index for index, url in enumerate(order)}

        def bounds(iid: str) -> list[int]:
            if self._is_folder(iid):
                return [positions[url] for url in self._descendant_files(iid)
                        if url in positions]
            return [positions[iid]] if iid in positions else []

        anchor_bounds = bounds(anchor)
        target_bounds = bounds(target)
        if not anchor_bounds or not target_bounds:
            return
        low = min(min(anchor_bounds), min(target_bounds))
        high = max(max(anchor_bounds), max(target_bounds))
        for url in order[low:high + 1]:
            self._set_file_selected(url, select)

    def _invert_selection(self) -> None:
        for url in list(self._iid_by_name.values()):
            if self.tree.exists(url):
                self._set_file_selected(url, url not in self.selected)

    # -- pending-until-folder-done ------------------------------------------ #
    def _pending_label(self) -> str:
        return PENDING_STOPPED if self._pending_stopped else PENDING_TEXT

    def _is_url_pending(self, url: str) -> bool:
        """True while the file's own folder (or a parent) is still checking."""
        if url in self._file_pending:
            return True
        return any(self._folder_pending.get(key, 0) > 0
                   for key in self._file_folders.get(url, ()))

    def _has_pending_rows(self) -> bool:
        return bool(self._file_pending or self._folder_pending)

    def _mark_url_pending(self, url: str) -> None:
        if url in self._file_pending:
            return
        self._file_pending.add(url)
        for key in self._file_folders.get(url, ()):
            self._folder_pending[key] = self._folder_pending.get(key, 0) + 1

    def _mark_urls_pending(self, urls) -> None:  # noqa: ANN001
        for url in urls:
            self._mark_url_pending(url)
        self._pending_stopped = False
        for url in urls:
            self._display_file_status(url)
        for key in {key for url in urls for key in self._file_folders.get(url, ())}:
            self._display_folder_status(key)
        self._apply_change_filter()

    def _account_final_file(self, url: str) -> None:
        """Add one now-final file to its folder counts and the global stats."""
        if url in self._file_counted or self._is_url_pending(url):
            return
        self._file_counted.add(url)
        status = self._file_update.get(url, CURRENT)
        if status == SIZE_DIFF:
            status = UPDATE
        remote_date = self._file_remote_date.get(url)
        for key in self._file_folders.get(url, ()):
            if status == NEW:
                self._folder_new[key] = self._folder_new.get(key, 0) + 1
            elif status == UPDATE:
                self._folder_updates[key] = self._folder_updates.get(key, 0) + 1
            else:
                self._folder_current[key] = self._folder_current.get(key, 0) + 1
            if remote_date is not None:
                newest = self._folder_dates.get(key)
                if newest is None or remote_date > newest:
                    self._folder_dates[key] = remote_date
            self._dirty_folders.add(key)
        stats = self.remote_stats
        if status == NEW:
            stats["new"] += 1
        elif status == UPDATE:
            stats["update"] += 1
        else:
            stats["current"] += 1

    def _adjust_final_file(self, url: str, old_status: str,
                           new_status: str) -> None:
        """Move a counted file from one status bucket to another."""
        if url not in self._file_counted:
            return
        if old_status == SIZE_DIFF:
            old_status = UPDATE
        if new_status == SIZE_DIFF:
            new_status = UPDATE
        if old_status == new_status:
            return
        old_map = {NEW: self._folder_new, UPDATE: self._folder_updates,
                   CURRENT: self._folder_current}
        old_bucket = old_map.get(old_status, self._folder_current)
        new_bucket = old_map.get(new_status, self._folder_current)
        for key in self._file_folders.get(url, ()):
            old_bucket[key] = max(0, old_bucket.get(key, 0) - 1)
            new_bucket[key] = new_bucket.get(key, 0) + 1
            self._dirty_folders.add(key)
        stats = self.remote_stats
        for name, status in (("new", NEW), ("update", UPDATE), ("current", CURRENT)):
            if status == old_status:
                stats[name] = max(0, stats.get(name, 0) - 1)
            if status == new_status:
                stats[name] = stats.get(name, 0) + 1

    def _flush_folder_updates(self, force: bool = False) -> bool:
        """Coalesce folder-row, filter and stats refreshes to ~4 per second."""
        now = time.monotonic()
        if not force and now - self._folder_refresh_at < 0.25:
            return False
        self._folder_refresh_at = now
        for key in tuple(self._dirty_folders):
            self._display_folder_status(key)
        self._dirty_folders.clear()
        self._apply_change_filter()
        self._refresh_stats()
        self._stats_at = now
        return True

    def _clear_urls_pending(self, urls) -> None:  # noqa: ANN001
        cleared: list[str] = []
        finished: set[str] = set()
        for url in dict.fromkeys(urls):
            if url not in self._file_pending:
                continue
            self._file_pending.discard(url)
            cleared.append(url)
            for key in self._file_folders.get(url, ()):
                remaining = self._folder_pending.get(key, 0) - 1
                if remaining <= 0:
                    self._folder_pending.pop(key, None)
                    finished.add(key)
                else:
                    self._folder_pending[key] = remaining
        if not cleared:
            return
        for url in cleared:
            self._account_final_file(url)
        for key in finished:
            for url in self._files_under_key(key):
                self._account_final_file(url)
        for url in cleared:
            self._display_file_status(url)
        for key in finished:
            self._display_folder_status(key)
            for url in self._files_under_key(key):
                self._display_file_status(url)
        self._apply_restored_selection()
        self._flush_folder_updates()

    def _mark_pending_stopped(self) -> None:
        """Leave unfinished rows visibly pending after Stop."""
        if not self._file_pending and not self._folder_pending:
            return
        self._pending_stopped = True
        # Remembered ticks for files that were never verified are not applied;
        # dropping them lets the finished ticks be saved normally.
        self._restore_pending = None
        for url in self._file_pending:
            self._display_file_status(url)
        for key in self._folder_pending:
            self._display_folder_status(key)
        self._apply_change_filter()

    def _files_under_key(self, key: str):
        yield from self._folder_files.get(key, ())

    def _display_file_status(self, url: str) -> None:
        if not self.tree.exists(url):
            return
        if self._is_url_pending(url):
            text = self._pending_label()
        else:
            status = self._file_update.get(url, CURRENT)
            # "None" = no change detected (repacked archives with identical
            # content included); the internal status stays for filters and logs.
            text = file_update_text(status)
        self.tree.set(url, "update", text)
        self.tree.set(url, "local", self._file_local_note.get(url, ""))
        local_size = self._file_local_size.get(url)
        self.tree.set(url, "local_size",
                      human_bytes(local_size) if local_size is not None else "")
        local_date = self._file_local_date.get(url)
        self.tree.set(url, "local_date", local_date.isoformat() if local_date else "")

    def _set_file_local_note(self, url: str, note: str) -> None:
        old = self._file_local_note.get(url, "")
        old_counted = bool(old and old != "ambiguous")
        new_counted = bool(note and note != "ambiguous")
        if note:
            self._file_local_note[url] = note
        else:
            self._file_local_note.pop(url, None)
        if old_counted != new_counted:
            delta = 1 if new_counted else -1
            for key in self._file_folders.get(url, ()):
                self._folder_local[key] = max(
                    0, self._folder_local.get(key, 0) + delta)
                self._dirty_folders.add(key)
        if self.tree.exists(url):
            self.tree.set(url, "local", self._file_local_note.get(url, ""))

    def _display_folder_status(self, key: str) -> None:
        iid = self._folders.get(key)
        if iid is None or not self.tree.exists(iid):
            return
        if self._folder_pending.get(key, 0) > 0:
            self.tree.set(iid, "update", self._pending_label())
            self._refresh_folder_row(key, iid)
        else:
            self.tree.set(iid, "update", self._folder_update_text(key))
            self._refresh_folder_row(key, iid)
        self.tree.set(iid, "modified", self._folder_date_text(key))
        self.tree.set(iid, "local", self._folder_local_text(key))
        self.tree.set(iid, "size", folder_size_text(
            self._folder_remote_bytes.get(key, 0), self._folder_remote_unknown.get(key, 0),
            self._folder_totals.get(key, 0), human_bytes))
        local_bytes = self._folder_local_bytes.get(key)
        self.tree.set(iid, "local_size", human_bytes(local_bytes) if local_bytes else "")
        newest_local = self._folder_local_newest.get(key)
        self.tree.set(iid, "local_date", newest_local.isoformat() if newest_local else "")

    def _folder_local_text(self, key: str) -> str:
        total = self._folder_totals.get(key, 0)
        if not total:
            return ""
        return f"{self._folder_local.get(key, 0):,}/{total:,}"

    def _show_files(self, display: list[DisplayFile]) -> None:
        self.tree.delete(*self.tree.get_children())
        self._iid_by_name.clear()
        self._iids_by_basename.clear()
        self._folders.clear()
        self._removed_files.clear()
        self._folder_totals.clear()
        self._folder_done.clear()
        self._folder_dates.clear()
        self._folder_new.clear()
        self._folder_updates.clear()
        self._folder_sizes.clear()
        self._folder_current.clear()
        self._folder_selectable.clear()
        self._folder_selected.clear()
        self._folder_pending.clear()
        self._folder_local.clear()
        self._folder_files.clear()
        self._file_folders.clear()
        self._file_update.clear()
        self._file_remote_date.clear()
        self._file_remote_size.clear()
        self._file_local_path.clear()
        self._file_local_size.clear()
        self._file_local_date.clear()
        self._file_local_note.clear()
        self._file_pending.clear()
        self._file_counted.clear()
        self._dirty_folders.clear()
        self._folder_refresh_at = 0.0
        self._stats_at = 0.0
        self._filter_was_active = False
        self._pending_stopped = False
        self._file_content.clear()
        self._repacked_paths.clear()
        self._content_checked.clear()
        self._anchor = None
        self.remote_stats = dict(new=0, update=0, size=0, current=0)
        insert_commands: list[str] = []

        def queue_insert(parent: str, iid: str, text: str,
                         values: tuple[str, ...], tags: tuple[str, ...]) -> None:
            insert_commands.append(
                self._insert_command(parent, iid, text, values, tags))
            if len(insert_commands) >= 500:
                self.tree.tk.eval("\n".join(insert_commands))
                insert_commands.clear()

        for row in display:
            url, label = row.url, row.label
            update = UPDATE if row.update == SIZE_DIFF else row.update
            relative = display_path_for(url, self.base_path)
            parts = relative.split("/")
            parent = ""
            keys: list[str] = []
            prefix: list[str] = []
            for part in parts[:-1]:
                prefix.append(part)
                key = FOLDER_PREFIX + "/".join(prefix)
                keys.append(key)
                node = self._folders.get(key)
                if node is None:
                    queue_insert(parent, key, part, ("",) * len(TREE_COLUMNS), (FOLDER,))
                    self._folders[key] = key
                    node = key
                parent = node

            selectable = label == "Pending"
            is_selected = selectable and url in self.selected
            tag = (PENDING if is_selected else EXCLUDED) if selectable else "skipped"
            status_text = (("Pending" if is_selected else "Not selected")
                           if selectable else label)
            modified = row.remote_date.isoformat() if row.remote_date else ""
            local_date_text = row.local_date.isoformat() if row.local_date else ""
            local = row.local_note
            if row.remote_size is not None:
                size_text = human_bytes(row.remote_size)
            else:
                size_text = SIZE_WAITING if self._sizing else "?"
            local_size_text = human_bytes(row.local_size) if row.local_size is not None else ""
            local_path_text = str(row.local_path) if row.local_path is not None else ""
            queue_insert(parent, url, parts[-1],
                         (CHECKED if is_selected else UNCHECKED, size_text,
                          local_size_text, modified, local_date_text, local,
                          row.tags, update, status_text, local_path_text),
                         (tag,))
            self._iid_by_name[relative] = url
            self._iids_by_basename.setdefault(parts[-1], []).append(url)
            self._file_folders[url] = keys
            for key in keys:
                self._folder_files.setdefault(key, []).append(url)
            self._file_update[url] = update
            self._file_remote_date[url] = row.remote_date
            self._file_remote_size[url] = row.remote_size
            self._file_local_size[url] = row.local_size
            self._file_local_date[url] = row.local_date
            if row.local_path is not None:
                self._file_local_path[url] = row.local_path
            self._set_file_local_note(url, row.local_note)
            needs_content = (
                update == UPDATE and row.remote_size is not None
                and row.local_size is not None and row.remote_size != row.local_size
                and row.local_path is not None
                and is_archive_pair(row.local_path, url)
                and bool(self.content_check.get()))
            if update == CHECKING or needs_content:
                self._mark_url_pending(url)

            if update == NEW:
                self.remote_stats["new"] += 1
            elif update == UPDATE:
                self.remote_stats["update"] += 1
            elif update == SIZE_DIFF:
                self.remote_stats["size"] += 1
            elif update != CHECKING:
                self.remote_stats["current"] += 1

            for key in keys:
                self._folder_totals[key] = self._folder_totals.get(key, 0) + 1
                if selectable:
                    self._folder_selectable[key] = self._folder_selectable.get(key, 0) + 1
                    if is_selected:
                        self._folder_selected[key] = self._folder_selected.get(key, 0) + 1
                else:
                    self._folder_done[key] = self._folder_done.get(key, 0) + 1
                if update == NEW:
                    self._folder_new[key] = self._folder_new.get(key, 0) + 1
                elif update == UPDATE:
                    self._folder_updates[key] = self._folder_updates.get(key, 0) + 1
                elif update == SIZE_DIFF:
                    self._folder_sizes[key] = self._folder_sizes.get(key, 0) + 1
                else:
                    self._folder_current[key] = self._folder_current.get(key, 0) + 1
                if row.remote_date is not None:
                    newest = self._folder_dates.get(key)
                    if newest is None or row.remote_date > newest:
                        self._folder_dates[key] = row.remote_date

        if insert_commands:
            self.tree.tk.eval("\n".join(insert_commands))
            insert_commands.clear()

        self._rebuild_folder_summaries()
        for key, iid in self._folders.items():
            self.tree.set(iid, "modified", self._folder_date_text(key))
            self._display_folder_status(key)
            self._refresh_folder_check(key)
        for url in self._iid_by_name.values():
            self._display_file_status(url)

        self.total_discovered = len(display)
        self._update_status(self.total_discovered)
        self._reset_run_stats()
        self._save_settings()
        if not self._sizing:
            self._set_bar(1, 1, finished=True)
            if not self._download_running:
                self.stop_btn.configure(state="disabled")
        self.load_btn.configure(state="normal")
        self.controller.finish()
        self._tree_order = []
        self._apply_change_filter()
        self._update_tags_column(any(row.tags for row in display))
        self._update_headings()
        self._resume_state = None
        self.resume_btn.configure(state="disabled")
        self._refresh_stats()

    @staticmethod
    def _tcl_quote(value: str) -> str:
        """Quote one Tcl word without relying on tkinter's private helpers."""
        text = str(value)
        if text and re.fullmatch(r"[A-Za-z0-9_./:\\-]+", text):
            return text
        escaped = (text.replace("\\", "\\\\").replace('"', '\\"')
                   .replace("$", "\\$").replace("[", "\\[").replace("]", "\\]"))
        return '"' + escaped + '"'

    def _insert_command(self, parent: str, iid: str, text: str,
                        values: tuple[str, ...], tags: tuple[str, ...]) -> str:
        """One Treeview insert command, executed in batches with ``tk.eval``."""
        value_list = " ".join(self._tcl_quote(value) for value in values)
        tag_list = " ".join(self._tcl_quote(tag) for tag in tags)
        return (f"{self.tree._w} insert {self._tcl_quote(parent)} end "
                f"-id {self._tcl_quote(iid)} -text {self._tcl_quote(text)} "
                f"-values [list {value_list}] -tags [list {tag_list}]")

    def _move_command(self, iid: str, parent: str, index: int) -> str:
        return (f"{self.tree._w} move {self._tcl_quote(iid)} "
                f"{self._tcl_quote(parent)} {int(index)}")

    def _folder_date_text(self, key: str) -> str:
        newest = self._folder_dates.get(key)
        return newest.isoformat() if newest else ""

    def _folder_update_text(self, key: str) -> str:
        """``12 upd, 3 new, 5 to delete`` / ``None`` (see common.folder_update_text)."""
        updates = self._folder_updates.get(key, 0) + self._folder_sizes.get(key, 0)
        return folder_update_text(updates, self._folder_new.get(key, 0),
                                  getattr(self, "_folder_removed", {}).get(key, 0),
                                  self._folder_totals.get(key, 0))

    def _refresh_folder_row(self, key: str, iid: str) -> None:
        total = self._folder_totals.get(key, 0)
        done = self._folder_done.get(key, 0)
        status = f"{done:,}/{total:,} done" if done else f"{total:,} file(s)"
        self.tree.set(iid, "status", status)

    def _count_finished(self, url: str) -> None:
        """Advance completion counters for every folder above *url*."""
        for key in self._file_folders.get(url, ()):
            self._folder_done[key] = self._folder_done.get(key, 0) + 1
            iid = self._folders.get(key)
            if iid is not None:
                self._refresh_folder_row(key, iid)

    def _update_live(self, name: str, done: int, total: int | None, speed: float) -> None:
        iid = self._find_iid(name)
        if iid:
            size_text = human_bytes(done) if total is None else f"{human_bytes(done)}/{human_bytes(total)}"
            speed_text = format_speed(speed)
            self.tree.set(iid, "size", size_text)
            self.tree.set(iid, "status",
                          f"Downloading\u2026 {speed_text}" if speed_text else "Downloading\u2026")
        self._speeds[name] = speed
        self._live_done[name] = done
        if total:
            self.file_sizes[name] = max(self.file_sizes.get(name, 0), total)
        total_bps = sum(self._speeds.values())
        self.speed_ema = (total_bps if not self.speed_ema
                          else 0.85 * self.speed_ema + 0.15 * total_bps)
        self._update_speed_label()

    def _mark_complete(self, url: str, name: str, status: str, size: int) -> None:
        self._retire_file(url)
        self.failed_urls.discard(url)
        self.failures.pop(url, None)
        self.cancelled.discard(url)
        if self._run_manifest is not None:
            target = self._file_local_path.get(url)
            self._run_manifest.add(url, status, str(target) if target else "", size)
        if status in ("downloaded", "resumed", "complete", "skipped"):
            self._run_completed.add(url)
        if self.tree.exists(url):
            tag = "done" if status in ("downloaded", "resumed", "complete") else "skipped"
            self.tree.item(url, tags=(tag,))
            label = (f"\u2713 {status.capitalize()}" if tag == "done"
                     else "Skipped (already here)")
            self.tree.set(url, "status", label)
            # Replace the live "done/total" text with the exact remote size.
            remote = self._file_remote_size.get(url)
            self.tree.set(url, "size", human_bytes(remote if remote is not None else size))
        if status in ("downloaded", "resumed"):
            self.stats["done"] += 1
            if self._run_site_id:
                self.limits.record(self._run_site_id)
        else:
            self.stats["skipped"] += 1
        self.bytes_done += size
        self.file_sizes[name] = max(self.file_sizes.get(name, 0), size)
        self._count_finished(url)
        self._speeds.pop(name, None)
        self._live_done.pop(name, None)
        self._update_speed_label()

    def _mark_failed(self, url: str, name: str, error: str) -> None:
        self._retire_file(url)
        self.failed_urls.add(url)
        self.failures[url] = error
        self.cancelled.discard(url)
        if self._run_manifest is not None:
            target = self._file_local_path.get(url)
            self._run_manifest.add(url, "failed", str(target) if target else "",
                                   0, error)
        if self.tree.exists(url):
            self.tree.item(url, tags=("failed",))
            self.tree.set(url, "status", "\u2717 FAILED")
        self.stats["failed"] += 1
        self._count_finished(url)
        self._speeds.pop(name, None)
        self._live_done.pop(name, None)
        self._update_speed_label()

    def _mark_retrying(self, url: str, name: str, error: str) -> None:
        if self.tree.exists(url):
            self.tree.item(url, tags=(PENDING,))
            self.tree.set(url, "status", "\u21bb Retrying\u2026")
        self._speeds.pop(name, None)
        self._live_done.pop(name, None)
        self._update_speed_label()

    def _mark_stopped(self, url: str, name: str) -> None:
        self._retire_file(url)
        was_cancelled = url in self.cancelled
        self.cancelled.discard(url)
        if self._run_manifest is not None:
            self._run_manifest.add(url, "cancelled" if was_cancelled else "stopped")
        if self.tree.exists(url):
            self.tree.item(url, tags=("skipped",))
            self.tree.set(url, "status", "\u23f9 Cancelled" if was_cancelled
                          else "\u23f9 Stopped")
        self.stats["stopped"] += 1
        self._count_finished(url)
        self._speeds.pop(name, None)
        self._live_done.pop(name, None)
        self._update_speed_label()

    def _apply_post_run(self, result) -> None:  # noqa: ANN001
        """Show the files as they are on disk after a run (GUI thread).

        Every row of the run takes the status the refresh decided. A file that
        was reported finished but is not the expected size becomes a failed,
        retryable row. Rows that are now Current drop out of the list when
        "Only changes" is on. Counts are rebuilt once for the whole batch.
        """
        incomplete = 0
        for url, row in result.rows.items():
            if url not in self._file_update and not self.tree.exists(url):
                continue
            self._file_update[url] = row.status
            self._file_local_size[url] = row.local_size
            self._file_local_date[url] = row.local_date
            if row.local_path is not None:
                self._file_local_path[url] = Path(row.local_path)
            remote = self._file_remote_size.get(url)
            if self.tree.exists(url):
                self.tree.set(url, "size", human_bytes(remote) if remote is not None else "")
            if row.incomplete:
                incomplete += 1
                self.failed_urls.add(url)
                self.failures[url] = row.reason or "incomplete download"
                if self.tree.exists(url):
                    self.tree.item(url, tags=("failed",))
                    self.tree.set(url, "status", "✗ Incomplete")
            elif row.status == CURRENT:
                self.failed_urls.discard(url)
                self.failures.pop(url, None)
                self._set_file_selected(url, False)
        self._rebuild_folder_summaries()
        for url in result.rows:
            if url in self._file_update:
                self._display_file_status(url)
        self._apply_change_filter(force=True)
        self._refresh_stats()
        self._sync_failure_buttons()
        if incomplete:
            self._append(f"{incomplete:,} file(s) are not complete on disk; "
                         "they are listed as Incomplete and can be retried.")

    def _find_iid(self, display_name: str) -> str | None:
        iid = self._iid_by_name.get(display_name)
        if iid and self.tree.exists(iid):
            return iid
        # Progress callbacks carry the bare file name; different folders may share it.
        for candidate in self._iids_by_basename.get(os.path.basename(display_name), ()):
            if self.tree.exists(candidate):
                return candidate
        return None

    def _update_status(self, total_files: int) -> None:
        if self._sizing:
            return  # the size progress owns the status text until it finishes
        if total_files > 0:
            self.status_label.configure(text=f"{total_files:,} file(s) loaded")
        else:
            self.status_label.configure(text="")

    def _rebuild_folder_summaries(self) -> None:
        """Recalculate folder dates/update counts from the finished file rows.

        A folder that still has pending files contributes nothing to the
        counts; it shows ``Pending...`` until every file below it is verified.
        """
        self._folder_dates.clear()
        self._folder_new.clear()
        self._folder_updates.clear()
        self._folder_sizes.clear()
        self._folder_current.clear()
        self._folder_local.clear()
        stats = dict(new=0, update=0, size=0, current=0)

        for url in self._iid_by_name.values():
            update = self._file_update.get(url, CURRENT)
            if update == SIZE_DIFF:
                update = UPDATE
            pending = self._is_url_pending(url)
            if not pending:
                if update == NEW:
                    stats["new"] += 1
                elif update == UPDATE:
                    stats["update"] += 1
                elif update == SIZE_DIFF:
                    stats["size"] += 1
                else:
                    stats["current"] += 1
            if self._file_local_note.get(url) and self._file_local_note.get(url) != "ambiguous":
                for key in self._file_folders.get(url, ()):
                    self._folder_local[key] = self._folder_local.get(key, 0) + 1
            remote_date = self._file_remote_date.get(url)
            for key in self._file_folders.get(url, ()):
                if pending:
                    continue
                if update == NEW:
                    self._folder_new[key] = self._folder_new.get(key, 0) + 1
                elif update == UPDATE:
                    self._folder_updates[key] = self._folder_updates.get(key, 0) + 1
                elif update == SIZE_DIFF:
                    self._folder_sizes[key] = self._folder_sizes.get(key, 0) + 1
                else:
                    self._folder_current[key] = self._folder_current.get(key, 0) + 1
                if remote_date is not None:
                    newest = self._folder_dates.get(key)
                    if newest is None or remote_date > newest:
                        self._folder_dates[key] = remote_date

        self.remote_stats = stats
        self._compute_folder_aggregates()
        self._folder_removed = {}
        for removed_iid in self._removed_files:
            if not self.tree.exists(removed_iid):
                continue
            node = self.tree.parent(removed_iid)
            while node:
                if node.startswith(FOLDER_PREFIX):
                    self._folder_removed[node] = self._folder_removed.get(node, 0) + 1
                node = self.tree.parent(node)
        for key in self._folders:
            self._display_folder_status(key)
        self._file_counted = {url for url in self._iid_by_name.values()
                              if not self._is_url_pending(url)}
        self._dirty_folders.clear()

    def _compute_folder_aggregates(self) -> None:
        """Remote/local folder sizes and local dates from the file rows below each folder.

        Remote size: sum of the known remote sizes; folders with unknown sizes
        show ``~`` (see common.folder_size_text). Local size: sum of the matched
        local files. Local date: newest matched local file (a folder's own mtime
        is not read on the UI thread).
        """
        self._folder_remote_bytes = {}
        self._folder_remote_unknown = {}
        self._folder_local_bytes = {}
        self._folder_local_newest = {}
        for url in self._iid_by_name.values():
            remote_size = self._file_remote_size.get(url)
            local_size = self._file_local_size.get(url)
            local_date = self._file_local_date.get(url)
            for key in self._file_folders.get(url, ()):
                if remote_size is None:
                    self._folder_remote_unknown[key] = self._folder_remote_unknown.get(key, 0) + 1
                else:
                    self._folder_remote_bytes[key] = (
                        self._folder_remote_bytes.get(key, 0) + remote_size)
                if local_size is not None:
                    self._folder_local_bytes[key] = (
                        self._folder_local_bytes.get(key, 0) + local_size)
                if local_date is not None:
                    newest = self._folder_local_newest.get(key)
                    if newest is None or local_date > newest:
                        self._folder_local_newest[key] = local_date

    def _on_tree_space(self, _event: tk.Event | None = None) -> str:
        iid = self.tree.focus()
        if not iid:
            return "break"
        if self._is_folder(iid):
            selectable = self._folder_selectable.get(iid, 0)
            selected = self._folder_selected.get(iid, 0)
            self._set_folder_selected(iid, not (selectable and selected >= selectable))
        else:
            self._toggle_file(iid)
        self._anchor = iid
        return "break"

    def _on_tree_delete(self, _event: tk.Event | None = None) -> str:
        iid = self.tree.focus()
        if not iid:
            return "break"
        if self._is_folder(iid):
            self._set_folder_selected(iid, False)
        else:
            self._set_file_selected(iid, False)
        return "break"

