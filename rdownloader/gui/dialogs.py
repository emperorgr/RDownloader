"""Help, login, cache and result dialogs for the GUI."""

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
    local_path_for,
    path_in,
)
from .common import *  # noqa: F401,F403


class DialogMixin:
    def _show_shortcuts(self) -> None:
        messagebox.showinfo(APP_NAME + " \u2014 shortcuts", "\n".join([
            "Mouse",
            "  Click a file                toggle its download selection",
            "  Ctrl+Click                  toggle a file",
            "  Shift+Click                 select the range from the last clicked row",
            "  Ctrl+Shift+Click            deselect the range",
            "  Click a folder / its +/-    expand or collapse",
            "  Right-click                 context menu",
            "",
            "Keyboard",
            "  F5 / Ctrl+R                 Load (scan the URL)",
            "  Ctrl+D                      Download selected files",
            "  Ctrl+Shift+D                Download new/updated files (overwrite)",
            "  Ctrl+Shift+R                Resume remaining files after Stop",
            "  Esc                         Stop the current scan/download",
            "  Ctrl+A                      Select all",
            "  Ctrl+Shift+A                Deselect all",
            "  Ctrl+Shift+I                Invert selection",
            "  Ctrl+Shift+U                Select new, updated and resized files",
            "  Ctrl+E                      Expand all folders",
            "  Ctrl+Shift+E                Collapse all folders",
            "  Space                       Toggle the focused row",
            "  Delete                      Deselect the focused file",
            "  Ctrl+C                      Copy the focused file's URL",
            "  Ctrl+L                      Focus the URL field",
            "  Ctrl+F                      Focus the filter field",
            "  Ctrl+O                      Choose the output folder",
            "  Ctrl+Q                      Quit",
            "  F1                          Show this help",
            "  F9                          Check the RSS feed for new files",
        ]))

    def _build_more_menu(self) -> tk.Menu:
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="Settings\u2026", command=self._open_settings)
        menu.add_checkbutton(label="Follow system theme",
                             variable=self.follow_system,
                             command=self._toggle_follow_system)
        menu.add_separator()
        menu.add_command(label="Verify folder against checksums\u2026",
                         command=self._verify_collection)
        menu.add_command(label="Open cache folder", command=self._open_cache_folder)
        menu.add_command(label="Clear scan cache", command=self._clear_scan_cache)
        menu.add_command(label="Clear RSS cache", command=self._clear_feed_cache)
        menu.add_command(label="Index local folder now",
                         command=lambda: self.start_local_index())
        menu.add_command(label="Find nested duplicate folder",
                         command=self.find_nested_duplicates)
        menu.add_command(label="Export compare report\u2026",
                         command=self._export_compare_report)
        menu.add_command(label="Reset columns", command=self._reset_columns)
        menu.add_command(label="Reset daily download allowance",
                         command=self._reset_daily_allowance)
        menu.add_command(label="Refresh server allowance",
                         command=self._refresh_allowance)
        menu.add_command(label="Open log file", command=self._open_log_file)
        menu.add_command(label="Open state folder", command=self._open_state_folder)
        menu.add_separator()
        menu.add_command(label="Check for updates\u2026", command=self._check_updates)
        menu.add_separator()
        menu.add_command(label="Shortcuts\u2026", command=self._show_shortcuts,
                         accelerator="F1")
        menu.add_command(label="About " + APP_NAME, command=self._show_about)
        return menu

    def _build_help_menu(self) -> tk.Menu:
        """Compatibility alias for the old Help menu builder."""
        return self._build_more_menu()

    def _build_settings_menu(self) -> tk.Menu:
        """Compatibility alias for the old Settings menu builder."""
        return self._build_more_menu()

    def _show_about(self) -> None:
        messagebox.showinfo(
            "About " + APP_NAME,
            f"{APP_NAME} {APP_VERSION}\n\n"
            "Recursive, resumable downloader for the source site with a folder tree, "
            "parallel transfers and resume support.\n\n"
            "Built with Python 3 and Tkinter. Only runtime dependency: requests.\n\n"
            "Press F1 in the main window for the full shortcut list.\n\n"
            "Use responsibly: respect the site's terms and the copyright status "
            "of ROMs in your jurisdiction.",
        )

    def _open_output_folder(self) -> None:
        folder = Path(self.out.get().strip() or ".")
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if not hasattr(os, "startfile"):
            messagebox.showinfo(APP_NAME, f"Output folder: {folder}")
            return
        try:
            os.startfile(folder)  # type: ignore[attr-defined]
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not open {folder}:\n{error}")

    def _open_cache_folder(self) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if not hasattr(os, "startfile"):
            messagebox.showinfo(APP_NAME, f"Cache folder: {self.cache_dir}")
            return
        try:
            os.startfile(self.cache_dir)  # type: ignore[attr-defined]
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not open {self.cache_dir}:\n{error}")

    def _open_log_file(self) -> None:
        if not self.log_path.exists():
            messagebox.showinfo(APP_NAME, f"Log file not created yet:\n{self.log_path}")
            return
        if not hasattr(os, "startfile"):
            messagebox.showinfo(APP_NAME, f"Log file: {self.log_path}")
            return
        try:
            os.startfile(self.log_path)  # type: ignore[attr-defined]
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not open {self.log_path}:\n{error}")

    def pick_out(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.out.get() or ".")
        if chosen:
            self.out.delete(0, "end")
            self.out.insert(0, chosen)

    def pick_cookies(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Choose a cookies.txt export",
            initialdir=self.cookies_entry.get().strip() or self.out.get().strip() or ".",
            filetypes=[("Netscape cookies", "*.txt *.cookies"), ("All files", "*.*")],
        )
        if chosen:
            self.cookies_entry.delete(0, "end")
            self.cookies_entry.insert(0, chosen)
            self._append(f"Using cookies from {chosen}.")

    def _paste_cookie(self) -> None:
        window = tk.Toplevel(self.root)
        window.title("Paste RetroRoms cookie")
        window.geometry("760x400")
        window.transient(self.root)
        ttk.Label(
            window,
            text=("Sign in at https://www.retroroms.info in your normal browser.\n"
                  "Open DevTools \u2192 Network, reload the BDA page, select a request "
                  "to bda.retroroms.info, and copy the value of its Cookie request "
                  "header. Paste it below \u2014 never paste your password."),
            wraplength=720, padding=10, justify="left").pack(fill="x")
        text = tk.Text(window, height=8, wrap="word")
        text.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        buttons = ttk.Frame(window, padding=(10, 0, 10, 10))
        buttons.pack(fill="x")

        def apply_cookie() -> None:
            value = " ".join(text.get("1.0", "end").split()).strip()
            if value.lower().startswith("cookie:"):
                value = value.split(":", 1)[1].strip()
            if not value or "=" not in value:
                messagebox.showwarning(APP_NAME, "That does not look like a Cookie "
                                                 "header value.")
                return
            self.login_cookie = value
            if self.remember_login.get():
                path = state_dir() / "retroroms-cookies.txt"
                if write_netscape_cookies(path, value):
                    self.cookies_entry.delete(0, "end")
                    self.cookies_entry.insert(0, str(path))
                    self._save_settings()
            self._append("RetroRoms session cookie applied.")
            window.destroy()
            self._refresh_allowance()

        ttk.Button(buttons, text="Apply", command=apply_cookie).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(
            side="right", padx=(0, 8))

    def _login_retroroms(self) -> None:
        if self.login_process is not None:
            messagebox.showinfo(APP_NAME, "The sign-in window is already open.")
            return
        site = self._current_site()
        if not site.needs_auth:
            messagebox.showinfo(APP_NAME, f"{site.name} does not require a login.")
            return
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        output = Path(tempfile.gettempdir()) / f"rdownloader-login-{os.getpid()}.json"
        try:
            output.unlink()
        except FileNotFoundError:
            pass
        try:
            if getattr(sys, "frozen", False):
                command = [sys.executable, "--login-window", str(output)]
                cwd = None
            else:
                root = app_dir()
                command = [sys.executable, "-m", "rdownloader",
                           "--login-window", str(output)]
                cwd = str(root)
            env = os.environ.copy()
            if cwd:
                env["PYTHONPATH"] = cwd + os.pathsep + env.get("PYTHONPATH", "")
            self.login_process = subprocess.Popen(
                command, cwd=cwd, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            messagebox.showerror(APP_NAME, f"Could not open the sign-in window:\n{error}")
            return
        self.login_btn.configure(state="disabled")
        self._append("Opening the RetroRoms sign-in window\u2026")
        self.status_label.configure(text="Waiting for sign-in\u2026")
        threading.Thread(target=self._wait_login,
                         args=(self.login_process, output), daemon=True).start()

    def _wait_login(self, process: subprocess.Popen, output: Path) -> None:
        payload: dict = {}
        try:
            process.wait(timeout=900)
        except subprocess.TimeoutExpired:
            process.kill()
            payload = {"error": "Sign-in timed out."}
        try:
            payload = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if not payload:
                payload = {"error": "The sign-in window did not return a session."}
        try:
            output.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
        self.q.put((EV_LOGIN, payload))

    def _handle_login(self, payload: dict) -> None:
        self.login_process = None
        self.login_btn.configure(state="normal")
        site = self._current_site()
        if payload.get("error"):
            self._append(f"Sign-in failed: {payload['error']}")
            self.status_label.configure(text="Sign-in failed.")
            messagebox.showerror(APP_NAME, str(payload["error"]))
            return
        cookie = str(payload.get("cookie") or "").strip()
        if not cookie:
            self._append("Sign-in returned no cookies.")
            messagebox.showerror(APP_NAME, "Sign-in did not return a session cookie.")
            return
        self.login_cookie = cookie
        if self.remember_login.get():
            path = state_dir() / "retroroms-cookies.txt"
            if write_netscape_cookies(path, cookie):
                self.cookies_entry.delete(0, "end")
                self.cookies_entry.insert(0, str(path))
                self._save_settings()
                self._append(f"Session saved to {path} in plain text; delete the "
                             "file to remove it.")
            else:
                self._append("Could not save the session cookie file.")
        used = payload.get("used")
        limit = payload.get("limit")
        if used is not None:
            try:
                if limit is not None and int(limit) > 0:
                    self.server_limits[site.id] = int(limit)
                self.limits.set_used(site.id, int(used))
                self._append(f"{site.name} reports {int(used)}"
                             f"/{int(limit) if limit is not None else site.daily_limit} "
                             "file(s) in the last 24 h; local allowance synced.")
            except (TypeError, ValueError):
                pass
        self.status_label.configure(text=f"{site.name} session active.")
        self._append(f"{site.name} session captured; authenticated downloads are "
                     "ready for this session.")
        allowance = self._allowance_text(site)
        if allowance:
            self._append(allowance)
        self._update_account_indicator()
        if used is None:
            self.root.after(800, self._refresh_allowance)

    def _show_welcome(self) -> None:
        if getattr(self, "_welcome_shown", False):
            return
        self._welcome_shown = True
        window = tk.Toplevel(self.root)
        window.title("Welcome to " + APP_NAME)
        window.resizable(False, False)
        window.transient(self.root)
        window.grab_set()
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"Welcome to {APP_NAME}",
                  font=("", 12, "bold")).grid(row=0, column=0, columnspan=3,
                                              sticky="w", pady=(0, 12))
        ttk.Label(body, text="Output folder:").grid(row=1, column=0, sticky="w")
        output = tk.StringVar(value=self.out.get().strip() or str(DEFAULT_OUTPUT))
        ttk.Entry(body, textvariable=output, width=48).grid(
            row=1, column=1, sticky="we", padx=6)

        def browse() -> None:
            chosen = filedialog.askdirectory(initialdir=output.get() or ".")
            if chosen:
                output.set(chosen)

        ttk.Button(body, text="Browse…", command=browse).grid(row=1, column=2)
        ttk.Label(body, text="Site:").grid(row=2, column=0, sticky="w", pady=(10, 0))
        site_name = tk.StringVar(value=self._current_site().name)
        ttk.Combobox(body, values=[site.name for site in SITES],
                     state="readonly", textvariable=site_name, width=24).grid(
            row=2, column=1, sticky="w", padx=6, pady=(10, 0))
        ttk.Label(body, text="You can change these later in Settings.",
                  foreground="#6b7280").grid(row=3, column=0, columnspan=3,
                                             sticky="w", pady=(12, 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=4, column=0, columnspan=3, sticky="e", pady=(16, 0))

        def finish(save: bool) -> None:
            if save:
                self.output_var.set(output.get().strip() or str(DEFAULT_OUTPUT))
                for index, site in enumerate(SITES):
                    if site.name == site_name.get():
                        self.site_choice.current(index)
                        self._on_site_selected()
                        break
            self._welcome_pending = False
            self._save_settings()
            window.destroy()

        ttk.Button(buttons, text="Skip", command=lambda: finish(False)).pack(
            side="right", padx=(6, 0))
        ttk.Button(buttons, text="Continue", command=lambda: finish(True)).pack(
            side="right")
        body.columnconfigure(1, weight=1)

    def _clear_scan_cache(self) -> None:
        if not messagebox.askyesno(APP_NAME, "Delete all cached scans and "
                                             "listing-page validators?"):
            return
        removed = self.cache.clear() + self.page_cache.clear()
        self._append(f"Removed {removed:,} cached scan file(s).")

    def _clear_feed_cache(self) -> None:
        removed = self.feed_cache.clear()
        self._append("RSS cache cleared." if removed else "RSS cache is already empty.")

    def _reset_daily_allowance(self) -> None:
        site = self._current_site()
        limit = self._site_limit(site)
        if not limit:
            messagebox.showinfo(APP_NAME, f"{site.name} has no daily allowance.")
            return
        if not messagebox.askyesno(
                APP_NAME,
                f"Reset the local {limit}/24 h counter for {site.name}?\n\n"
                "This does not reset anything on the server."):
            return
        self.limits.clear(site.id)
        allowance = self._allowance_text(site)
        self._append(f"{site.name} local allowance reset. {allowance}")
        self.status_label.configure(text=allowance)

    def pick_compare(self) -> None:
        chosen = filedialog.askdirectory(
            initialdir=self.compare_entry.get() or self.out.get() or ".")
        if chosen:
            self.compare_entry.delete(0, "end")
            self.compare_entry.insert(0, chosen)

    def pick_checksums(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Choose a checksum manifest",
            initialdir=self.checksum_entry.get().strip() or self.out.get().strip() or ".",
            filetypes=[("Checksum manifests",
                        "*.txt *.csv *.json *.sha256 *.md5 *.sfv *.dat *.xml"),
                       ("All files", "*.*")],
        )
        if chosen:
            self.checksum_entry.delete(0, "end")
            self.checksum_entry.insert(0, chosen)
            self.load_checksums(show=True)

    def _show_compare_results(self, summary: str, changed) -> None:  # noqa: ANN001
        """Non-modal window listing everything a comparison found."""
        window = tk.Toplevel(self.root)
        window.title("Comparison results")
        window.geometry("720x360")
        window.minsize(560, 240)
        window.transient(self.root)
        ttk.Label(window, text=summary, padding=8, wraplength=680).pack(fill="x")

        buttons = ttk.Frame(window, padding=8)
        buttons.pack(side="bottom", fill="x")
        urls = [row[0] for row in changed]

        def select_changed() -> None:
            for url in urls:
                self._set_file_selected(url, True)
            window.destroy()

        ttk.Button(buttons, text="Select changed files", command=select_changed).pack(side="left")
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")

        frame = ttk.Frame(window, padding=(8, 0))
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="none", height=12)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        for row in changed[:1000]:
            text.insert("end", f"{row[1]:<13} {display_path_for(row[0], self._scan_base_url)}\n")
        if len(changed) > 1000:
            text.insert("end", f"\u2026 and {len(changed) - 1000:,} more\n")
        text.configure(state="disabled")

    def _show_verify_results(self, summary: str, bad: list[VerifyResult]) -> None:
        window = tk.Toplevel(self.root)
        window.title("Checksum verification")
        window.geometry("760x380")
        window.transient(self.root)
        ttk.Label(window, text=summary, padding=8, wraplength=720).pack(fill="x")
        frame = ttk.Frame(window, padding=(8, 0))
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="none", height=12)
        bar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=bar.set)
        text.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        lines = []
        for item in bad[:200]:
            if item.missing:
                lines.append(f"{item.relative}  (missing)")
            else:
                lines.append(f"{item.relative}  ({item.algorithm} expected "
                             f"{item.expected}, got {item.actual})")
        if len(bad) > 200:
            lines.append(f"\u2026 and {len(bad) - 200:,} more")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")
        buttons = ttk.Frame(window, padding=8)
        buttons.pack(side="bottom", fill="x")

        def copy() -> None:
            self._copy_to_clipboard("\n".join(item.relative for item in bad))

        ttk.Button(buttons, text="Copy list", command=copy).pack(side="left")
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")

    def _show_failures(self) -> None:
        if not self.failures:
            messagebox.showinfo(APP_NAME, "No failed downloads in the last run.")
            return
        grouped: dict[str, list[str]] = {}
        for url, error in self.failures.items():
            grouped.setdefault(error or "Unknown error", []).append(url)

        window = tk.Toplevel(self.root)
        window.title("Failed downloads")
        window.geometry("760x420")
        window.transient(self.root)
        ttk.Label(window, text=f"{len(self.failures):,} failed file(s) in "
                               f"{len(grouped):,} error group(s).",
                  padding=8).pack(fill="x")
        frame = ttk.Frame(window, padding=(8, 0))
        frame.pack(fill="both", expand=True)
        text = tk.Text(frame, wrap="word", height=14)
        bar = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=bar.set)
        text.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")

        lines: list[str] = []
        for error, urls in sorted(grouped.items(), key=lambda item: -len(item[1])):
            lines.append(f"{error}  ({len(urls)} file(s))")
            for url in urls[:25]:
                lines.append(f"    {url}")
            if len(urls) > 25:
                lines.append(f"    \u2026 and {len(urls) - 25:,} more")
            lines.append("")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

        buttons = ttk.Frame(window, padding=8)
        buttons.pack(side="bottom", fill="x")

        def copy_urls() -> None:
            self._copy_to_clipboard("\n".join(self.failures))

        ttk.Button(buttons, text="Copy URLs", command=copy_urls).pack(side="left")
        ttk.Button(buttons, text="Retry failed", command=self._retry_failed).pack(
            side="left", padx=(8, 0))
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")

    def _show_error(self, message: str) -> None:
        self.controller.finish()
        self._download_running = False
        self._sizing = False
        self.load_btn.configure(state="normal")
        self.status_label.configure(text="Error")
        messagebox.showerror(APP_NAME, message)
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
