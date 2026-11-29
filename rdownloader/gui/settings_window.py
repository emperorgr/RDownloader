"""Settings window for the Tkinter GUI."""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from ..theme import ACCENTS

ACCENT_PRESETS = tuple(ACCENTS)
DOT = "\u00b7"
ELLIPSIS = "\u2026"


def filter_summary(regions: str, languages: str) -> str:
    """One-line summary used by the collapsed main-page Filters strip."""
    region_text = regions.strip() or "all"
    language_text = languages.strip() or "all"
    region_text = f" {DOT} ".join(part.strip() for part in region_text.split(",")
                                  if part.strip()) or "all"
    language_text = f" {DOT} ".join(part.strip() for part in language_text.split(",")
                                    if part.strip()) or "all"
    return f"Regions: {region_text} {DOT} Languages: {language_text}"


def allowance_text(site_name: str, used: int, limit: int) -> str:
    if limit <= 0:
        return ""
    return f"{site_name}: {used}/{limit} files in last 24 h"


def account_text(site_name: str, signed_in: bool, used: int, limit: int) -> str:
    if not signed_in:
        return f"{site_name}: not signed in"
    text = f"{site_name}: signed in"
    if limit > 0:
        text += f" {DOT} {used}/{limit} today"
    return text


class SettingsWindow:
    """One hidden-by-default Toplevel containing every preference control."""

    def __init__(self, app) -> None:  # noqa: ANN001 - main App instance
        self.app = app
        self.tabs: dict[str, ttk.Frame] = {}
        self.window = tk.Toplevel(app.root)
        self.window.title("Settings")
        self.window.resizable(True, True)
        self.window.transient(app.root)
        self.window.withdraw()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._fit()

    def open(self, tab: str | None = None) -> None:
        self._fit()
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()
        if tab and tab in self.tabs:
            self.notebook.select(self.tabs[tab])
        self.app._sync_settings_window()

    def close(self) -> None:
        self.window.withdraw()

    def apply(self) -> None:
        self.app._apply_settings_window()

    def ok(self) -> None:
        self.apply()
        self.close()

    def refit(self) -> None:
        self._fit()

    def _tab_pad_x(self) -> int:
        value = ttk.Style(self.window).lookup("TNotebook.Tab", "padding")
        if isinstance(value, (tuple, list)) and value:
            try:
                return int(value[0])
            except (TypeError, ValueError):
                return 12
        try:
            parts = str(value).split()
            return int(parts[0]) if parts else 12
        except (TypeError, ValueError):
            return 12

    def _fit(self) -> None:
        try:
            self.window.update_idletasks()
            font = tkfont.nametofont("TkDefaultFont", root=self.window)
            pad_x = self._tab_pad_x()
            tabs_width = sum(font.measure(text) + 2 * pad_x for text in self.tabs)
            width = max(640, self.notebook.winfo_reqwidth(),
                        self.button_bar.winfo_reqwidth() + 16,
                        tabs_width + 24)
            pages_height = max((tab.winfo_reqheight()
                                for tab in self.tabs.values()), default=0)
            height = max(520, self.notebook.winfo_reqheight()
                         + self.button_bar.winfo_reqheight() + 32,
                         pages_height + self.button_bar.winfo_reqheight() + 48)
            self.window.geometry(f"{width}x{height}")
            self.window.minsize(max(560, width), max(420, height))
            self._center(width, height)
        except (tk.TclError, ValueError):
            pass

    def _center(self, width: int | None = None, height: int | None = None) -> None:
        try:
            self.window.update_idletasks()
            root = self.app.root
            width = width or max(640, self.window.winfo_width())
            height = height or max(520, self.window.winfo_height())
            x = root.winfo_rootx() + max(0, (root.winfo_width() - width) // 2)
            y = root.winfo_rooty() + max(0, (root.winfo_height() - height) // 2)
            self.window.geometry(f"{width}x{height}+{x}+{y}")
        except tk.TclError:
            pass

    def _tab(self, name: str) -> ttk.Frame:
        frame = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(frame, text=name)
        self.tabs[name] = frame
        return frame

    def _wrap_label(self, label: ttk.Label, parent: ttk.Frame,
                    right_pad: int = 8) -> None:
        """Keep *label* wrapped to the width of its parent frame."""
        def resize(event: tk.Event | None = None) -> None:
            try:
                width = event.width if event is not None else parent.winfo_width()
                if width <= 1:
                    return
                offset = label.winfo_x() if label.winfo_x() > 1 else 0
                label.configure(wraplength=max(120, width - offset - right_pad))
            except tk.TclError:
                pass
        parent.bind("<Configure>", resize, add="+")
        try:
            label.after_idle(resize)
        except tk.TclError:
            pass

    def _hint(self, parent: ttk.Frame, text: str, *, row: int,
              column: int = 0, columnspan: int = 1,
              padx: int | tuple[int, int] = 0,
              pady: int | tuple[int, int] = (2, 0)) -> ttk.Label:
        """A left-aligned, wrapping hint label that fills its grid cell."""
        right = padx[1] if isinstance(padx, tuple) else padx
        label = ttk.Label(parent, text=text, justify="left", anchor="w",
                          font="TkSmallCaptionFont", wraplength=420)
        label.grid(row=row, column=column, columnspan=columnspan,
                   sticky="ew", padx=padx, pady=pady)
        self._wrap_label(label, parent, right_pad=right + 8)
        return label

    def _section(self, parent: ttk.Frame, title: str) -> ttk.LabelFrame:
        frame = ttk.LabelFrame(parent, text=title, padding=10)
        frame.pack(fill="x", padx=12, pady=6)
        return frame

    def _build(self) -> None:
        outer = ttk.Frame(self.window, padding=8)
        outer.pack(fill="both", expand=True)

        self.button_bar = ttk.Frame(outer)
        self.button_bar.pack(side="bottom", fill="x", pady=(8, 0), padx=8)
        ttk.Button(self.button_bar, text="Close",
                   command=self.close).pack(side="right")
        ttk.Button(self.button_bar, text="OK",
                   command=self.ok).pack(side="right", padx=6)
        ttk.Button(self.button_bar, text="Apply",
                   command=self.apply).pack(side="right")

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(side="top", fill="both", expand=True)
        self._build_general(self._tab("General"))
        self._build_appearance(self._tab("Appearance"))
        self._build_downloads(self._tab("Downloads"))
        self._build_network(self._tab("Network"))
        self._build_accounts(self._tab("Accounts"))
        self._build_filters(self._tab("Filters"))
        self._build_advanced(self._tab("Advanced"))

    def _build_general(self, tab: ttk.Frame) -> None:
        folders = self._section(tab, "Folders")
        ttk.Label(folders, text="Default output folder:").grid(
            row=0, column=0, sticky="w")
        self.app.general_output_entry = ttk.Entry(folders,
                                                  textvariable=self.app.output_var)
        self.app.general_output_entry.grid(row=0, column=1, sticky="we", padx=6)
        ttk.Button(folders, text=f"Browse{ELLIPSIS}",
                   command=self.app.pick_out).grid(row=0, column=2, sticky="w")
        ttk.Label(folders, text="Language:").grid(row=1, column=0, sticky="w",
                                                  pady=(10, 0))
        self._hint(folders, "English (fixed in this build)", row=1, column=1,
                   columnspan=2, padx=6, pady=(10, 0))
        folders.columnconfigure(0, minsize=165)
        folders.columnconfigure(1, weight=1)

    def _build_appearance(self, tab: ttk.Frame) -> None:
        themes = self._section(tab, "Theme")
        theme_frame = ttk.Frame(themes)
        theme_frame.grid(row=0, column=0, columnspan=2, sticky="w")
        for index, (label, value) in enumerate((
                ("Light", "light"), ("Dark", "dark"),
                ("High contrast", "high_contrast"), ("Follow system", "system"))):
            ttk.Radiobutton(theme_frame, text=label, value=value,
                            variable=self.app.appearance_var,
                            command=self.app._preview_appearance).grid(
                row=index // 2, column=index % 2, sticky="w", padx=6, pady=3)
        themes.columnconfigure(0, minsize=165)
        themes.columnconfigure(1, weight=1)

        style = self._section(tab, "Colours and size")
        ttk.Label(style, text="Accent colour:").grid(row=0, column=0, sticky="w")
        self.app.accent_combo = ttk.Combobox(
            style, values=list(ACCENT_PRESETS), state="readonly", width=14,
            textvariable=self.app.accent_var)
        self.app.accent_combo.grid(row=0, column=1, sticky="w", padx=6, pady=3)
        self.app.accent_combo.bind("<<ComboboxSelected>>",
                                   lambda _event: self.app._preview_appearance())

        ttk.Label(style, text="Font size:").grid(row=1, column=0, sticky="w",
                                                 pady=(8, 0))
        font_frame = ttk.Frame(style)
        font_frame.grid(row=1, column=1, sticky="w", padx=6, pady=(8, 0))
        for column, value in enumerate(("S", "M", "L")):
            ttk.Radiobutton(font_frame, text=value, value=value,
                            variable=self.app.font_scale_var,
                            command=self.app._preview_appearance).grid(
                row=0, column=column, sticky="w", padx=6)

        ttk.Label(style, text="Row density:").grid(row=2, column=0, sticky="w",
                                                   pady=(8, 0))
        density_frame = ttk.Frame(style)
        density_frame.grid(row=2, column=1, sticky="w", padx=6, pady=(8, 0))
        for column, (label, value) in enumerate((("Compact", "compact"),
                                                 ("Normal", "normal"))):
            ttk.Radiobutton(density_frame, text=label, value=value,
                            variable=self.app.row_density_var,
                            command=self.app._preview_appearance).grid(
                row=0, column=column, sticky="w", padx=6)
        style.columnconfigure(0, minsize=165)
        style.columnconfigure(1, weight=1)

        preview = self._section(tab, "Preview")
        self.app.preview_swatch = tk.Frame(preview, height=80,
                                           borderwidth=1, relief="solid")
        self.app.preview_swatch.pack(fill="x")
        self.app.preview_swatch.pack_propagate(False)
        self.app.preview_text = tk.Label(self.app.preview_swatch,
                                         text="Sample text")
        self.app.preview_text.pack(expand=True)

    def _build_downloads(self, tab: ttk.Frame) -> None:
        speed = self._section(tab, "Transfers")
        ttk.Label(speed, text="Workers:").grid(row=0, column=0, sticky="w")
        self.app.workers = ttk.Spinbox(speed, from_=1, to=16, width=6)
        self.app.workers.set(5)
        self.app.workers.grid(row=0, column=1, sticky="w", padx=6, pady=3)

        ttk.Label(speed, text="Speed limit (KB/s):").grid(row=1, column=0,
                                                          sticky="w")
        self.app.limit_rate = ttk.Entry(speed, width=12)
        self.app.limit_rate.insert(0, "0")
        self.app.limit_rate.grid(row=1, column=1, sticky="w", padx=6, pady=3)

        ttk.Label(speed, text="Max transfer time (s):").grid(row=2, column=0,
                                                             sticky="w")
        self.app.max_transfer_entry = ttk.Entry(speed, width=12)
        self.app.max_transfer_entry.insert(0, "0")
        self.app.max_transfer_entry.grid(row=2, column=1, sticky="w", padx=6,
                                         pady=3)
        self._hint(speed, "0 = disabled", row=2, column=2, pady=3)

        ttk.Label(speed, text="Per-host request rate:").grid(row=3, column=0,
                                                             sticky="w")
        self.app.host_rate_entry = ttk.Entry(speed, width=12)
        self.app.host_rate_entry.insert(0, "0")
        self.app.host_rate_entry.grid(row=3, column=1, sticky="w", padx=6, pady=3)
        speed.columnconfigure(0, minsize=180)
        speed.columnconfigure(2, weight=1)

        existing = self._section(tab, "Existing files")
        self.app.skip = tk.BooleanVar(value=True)
        ttk.Checkbutton(existing,
                        text="Skip files already on disk (by size)",
                        variable=self.app.skip).grid(row=0, column=0, sticky="w")
        self.app.trust_dates = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            existing,
            text="Also treat a newer server date as an update "
                 "(can cause false updates)",
            variable=self.app.trust_dates).grid(row=1, column=0, sticky="w",
                                                pady=(4, 0))
        self._hint(
            existing,
            "Why dates are ignored by default: a listing date can change "
            "without the file changing, so only size decides.",
            row=2, column=0, columnspan=3, padx=(22, 8), pady=(2, 0))
        self.app.content_check = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            existing,
            text="Compare archive contents when the size differs (.7z / .zip)",
            variable=self.app.content_check).grid(row=3, column=0, sticky="w",
                                                  pady=(8, 0))
        self._hint(
            existing,
            "Why: the site sometimes repacks a .7z / .zip archive, which changes "
            "its size but not the files inside. The check reads the file list "
            "and CRCs only.",
            row=4, column=0, columnspan=3, padx=(22, 8), pady=(2, 0))
        existing.columnconfigure(0, weight=1)
        existing.columnconfigure(2, weight=1)

    def _build_network(self, tab: ttk.Frame) -> None:
        proxy = self._section(tab, "Proxy")
        ttk.Label(proxy, text="Proxy:").grid(row=0, column=0, sticky="w")
        self.app.proxy_entry = ttk.Entry(proxy, width=46)
        self.app.proxy_entry.grid(row=0, column=1, sticky="we", padx=6)
        self._hint(proxy, "(blank = system/environment)", row=1, column=1,
                   padx=6, pady=(4, 0))
        proxy.columnconfigure(0, minsize=165)
        proxy.columnconfigure(1, weight=1)

        cache = self._section(tab, "Cache")
        ttk.Label(cache, text="Cache max age (hours):").grid(row=0, column=0,
                                                             sticky="w")
        self.app.cache_age = ttk.Entry(cache, width=10)
        self.app.cache_age.insert(0, "24")
        self.app.cache_age.grid(row=0, column=1, sticky="w", padx=6)
        self._hint(cache, "(0 = never expire)", row=0, column=2)
        ttk.Checkbutton(cache, text="Use cached scan by default",
                        variable=self.app.use_cache).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.app.fetch_sizes = tk.BooleanVar(value=False)
        ttk.Checkbutton(cache, text="Fetch sizes on scan",
                        variable=self.app.fetch_sizes).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
        cache.columnconfigure(0, minsize=165)
        cache.columnconfigure(2, weight=1)

    def _build_accounts(self, tab: ttk.Frame) -> None:
        status = self._section(tab, "Status")
        self.app.login_status_label = self._hint(status, "", row=0, column=0)
        self.app.accounts_allowance_label = self._hint(
            status, "", row=1, column=0, pady=(4, 0))
        ttk.Button(status, text="Refresh allowance",
                   command=self.app._refresh_allowance).grid(
            row=2, column=0, sticky="w", pady=(8, 0))
        status.columnconfigure(0, weight=1)

        actions = self._section(tab, "Sign in")
        self.app.login_btn = ttk.Button(actions, text=f"Login{ELLIPSIS}",
                                        command=self.app._login_retroroms)
        self.app.login_btn.grid(row=0, column=0, sticky="w")
        ttk.Button(actions, text=f"Paste cookie{ELLIPSIS}",
                   command=self.app._paste_cookie).grid(
            row=0, column=1, sticky="w", padx=6)
        ttk.Button(actions, text=f"Browse cookies file{ELLIPSIS}",
                   command=self.app.pick_cookies).grid(
            row=0, column=2, sticky="w")

        saved = self._section(tab, "Saved session")
        ttk.Label(saved, text="Cookies file:").grid(row=0, column=0, sticky="w")
        self.app.cookies_entry = ttk.Entry(saved)
        self.app.cookies_entry.grid(row=0, column=1, columnspan=2, sticky="we",
                                    padx=6)
        self.app.remember_login = tk.BooleanVar(value=True)
        ttk.Checkbutton(saved, text="Remember session",
                        variable=self.app.remember_login,
                        command=self.app._remember_login_changed).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Button(saved, text="Forget saved session",
                   command=self.app._forget_saved_session).grid(
            row=1, column=2, sticky="e", pady=(8, 0))
        saved.columnconfigure(0, minsize=165)
        saved.columnconfigure(1, weight=1)

    def _build_filters(self, tab: ttk.Frame) -> None:
        filters = self._section(tab, "Regions and languages")
        ttk.Label(filters, text="Regions:").grid(row=0, column=0, sticky="w")
        self.app.regions_entry = ttk.Entry(filters, width=38,
                                           textvariable=self.app.regions_var)
        self.app.regions_entry.grid(row=0, column=1, sticky="we", padx=6)
        self._hint(filters, "e.g. USA,Europe,World", row=1, column=1,
                   padx=6, pady=(4, 0))
        ttk.Label(filters, text="Languages:").grid(row=2, column=0, sticky="w",
                                                   pady=(10, 0))
        self.app.languages_entry = ttk.Entry(filters, width=28,
                                             textvariable=self.app.languages_var)
        self.app.languages_entry.grid(row=2, column=1, sticky="we", padx=6,
                                      pady=(10, 0))
        self._hint(filters, "(blank = all; e.g. USA,World / En)", row=3,
                   column=1, padx=6, pady=(4, 0))
        self._hint(filters, "Untagged files are kept unless excluded.", row=4,
                   column=0, columnspan=2, pady=(12, 0))
        filters.columnconfigure(0, minsize=165)
        filters.columnconfigure(1, weight=1)

    def _update_index_clicked(self) -> None:
        """Start the same background index as the main window; never waits for it."""
        if self.app.start_local_index():
            text = "Indexing started \u2014 progress on the main window."
        elif self.app._index_runner.running:
            text = "Indexing is already running \u2014 progress on the main window."
        else:
            text = ""
        self.index_note.configure(text=text)

    def _build_advanced(self, tab: ttk.Frame) -> None:
        checksums = self._section(tab, "Checksums")
        ttk.Label(checksums, text="Checksum manifest:").grid(
            row=0, column=0, sticky="w")
        self.app.checksum_entry = ttk.Entry(checksums)
        self.app.checksum_entry.grid(row=0, column=1, sticky="we", padx=6)
        ttk.Button(checksums, text=f"Browse{ELLIPSIS}",
                   command=self.app.pick_checksums).grid(row=0, column=2,
                                                         sticky="w")
        ttk.Button(checksums, text="Load",
                   command=lambda: self.app.load_checksums(show=True)).grid(
            row=0, column=3, sticky="w", padx=(6, 0))
        checksums.columnconfigure(1, weight=1)

        compare = self._section(tab, "Comparison")
        ttk.Label(compare, text="Compare folder:").grid(
            row=0, column=0, sticky="w")
        # Same variable as the main window's Compare field: one value, two views.
        self.app.compare_settings_entry = ttk.Entry(compare,
                                                    textvariable=self.app.compare_var)
        self.app.compare_settings_entry.grid(row=0, column=1, sticky="we", padx=6)
        ttk.Button(compare, text=f"Browse{ELLIPSIS}",
                   command=self.app.pick_compare).grid(row=0, column=2,
                                                       sticky="w")
        self.app.match_by_name = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            compare,
            text="Match files by name when the folder layout differs",
            variable=self.app.match_by_name).grid(row=1, column=0, columnspan=3,
                                                  sticky="w", pady=(8, 0))
        ttk.Checkbutton(compare, text="Cache local folder index (faster compares)",
                        variable=self.app.cache_local_index,
                        command=self.app._cache_local_index_changed).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(compare, text="Update local index",
                   command=self._update_index_clicked).grid(
            row=2, column=2, sticky="w", pady=(4, 0))
        self.index_note = self._hint(compare, "", row=4, column=0,
                                     columnspan=3, pady=(2, 0))
        ttk.Checkbutton(
            compare,
            text="Detect files removed on the server (never deleted automatically)",
            variable=self.app.detect_removed).grid(
            row=3, column=0, columnspan=3, sticky="w", pady=(4, 0))
        compare.columnconfigure(0, weight=1)
        compare.columnconfigure(1, weight=1)

        maintenance = self._section(tab, "Maintenance")
        self.app.auto_rss = tk.BooleanVar(value=False)
        ttk.Checkbutton(maintenance, text="Auto-check RSS every 30 min",
                        variable=self.app.auto_rss).grid(
            row=0, column=0, columnspan=6, sticky="w")
        buttons = ttk.Frame(maintenance)
        buttons.grid(row=1, column=0, columnspan=6, sticky="w", pady=(8, 0))
        for column, (label, command) in enumerate((
                ("Open log file", self.app._open_log_file),
                ("Open cache folder", self.app._open_cache_folder),
                ("Clear scan cache", self.app._clear_scan_cache),
                ("Clear RSS cache", self.app._clear_feed_cache),
                ("Open state folder", self.app._open_state_folder),
                ("Reset progress", self.app._reset_progress))):
            ttk.Button(buttons, text=label, command=command).grid(
                row=0, column=column, sticky="w", padx=(0, 6), pady=2)
