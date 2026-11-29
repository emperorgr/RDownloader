"""Light/dark ttk themes and Windows high-DPI setup."""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

LIGHT = {
    "bg": "#f3f4f6", "fg": "#111827", "muted": "#6b7280",
    "field": "#ffffff", "header": "#e5e7eb", "border": "#cbd5e1",
    "accent": "#2563eb", "hover": "#dbeafe",
    "selection": "#bfdbfe", "selection_fg": "#0f172a",
    "pending_bg": "#dbeafe", "pending_fg": "#123a75",
    "done_fg": "#047857", "skipped_fg": "#6b7280",
    "failed_fg": "#b91c1c", "excluded_fg": "#9ca3af",
}

DARK = {
    "bg": "#111827", "fg": "#e5e7eb", "muted": "#9ca3af",
    "field": "#1f2937", "header": "#374151", "border": "#4b5563",
    "accent": "#60a5fa", "hover": "#374151",
    "selection": "#1d4ed8", "selection_fg": "#f9fafb",
    "pending_bg": "#1e3a8a", "pending_fg": "#dbeafe",
    "done_fg": "#34d399", "skipped_fg": "#9ca3af",
    "failed_fg": "#f87171", "excluded_fg": "#6b7280",
}

HIGH_CONTRAST = {
    "bg": "#000000", "fg": "#ffffff", "muted": "#c0c0c0",
    "field": "#000000", "header": "#1a1a1a", "border": "#ffffff",
    "accent": "#00ffff", "hover": "#333333",
    "selection": "#005f5f", "selection_fg": "#ffffff",
    "pending_bg": "#00003f", "pending_fg": "#ffffff",
    "done_fg": "#00ff00", "skipped_fg": "#c0c0c0",
    "failed_fg": "#ff5555", "excluded_fg": "#808080",
}

ACCENTS = {
    "blue": "#2563eb",
    "teal": "#0f766e",
    "green": "#15803d",
    "amber": "#b45309",
    "violet": "#7c3aed",
    "rose": "#be123c",
}

FONT_SCALES = {"s": 0.9, "m": 1.0, "l": 1.15}
FONT_NAMES = ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont",
              "TkFixedFont", "TkCaptionFont", "TkSmallCaptionFont",
              "TkTooltipFont")

THEMES = {"light": LIGHT, "dark": DARK, "high_contrast": HIGH_CONTRAST}


def palette(name: str, accent: str = "") -> dict[str, str]:
    colors = THEMES.get(str(name).lower(), LIGHT)
    colour = ACCENTS.get(str(accent).lower())
    if not colour:
        return colors
    result = dict(colors)
    result["accent"] = colour
    return result


def apply_theme(root: tk.Misc, name: str, accent: str = "") -> dict[str, str]:
    """Style ttk widgets and the window; returns the active palette."""
    colors = palette(name, accent)
    try:
        root.configure(background=colors["bg"])
    except tk.TclError:
        pass

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(".", background=colors["bg"], foreground=colors["fg"],
                    fieldbackground=colors["field"], bordercolor=colors["border"],
                    lightcolor=colors["bg"], darkcolor=colors["bg"],
                    troughcolor=colors["header"],
                    selectbackground=colors["selection"],
                    selectforeground=colors["selection_fg"])
    for widget in ("TFrame", "TLabel", "TLabelframe", "TLabelframe.Label",
                   "TCheckbutton", "TRadiobutton", "TMenubutton", "TButton",
                   "TEntry", "TSpinbox", "TScrollbar", "TProgressbar"):
        style.configure(widget, background=colors["bg"], foreground=colors["fg"])
    style.configure("TLabelframe", background=colors["bg"],
                    foreground=colors["fg"], bordercolor=colors["border"])
    style.configure("TLabelframe.Label", background=colors["bg"],
                    foreground=colors["fg"])
    style.configure("TButton", background=colors["header"], foreground=colors["fg"],
                    bordercolor=colors["border"], focuscolor=colors["accent"])
    style.map("TButton",
              background=[("active", colors["hover"]), ("disabled", colors["bg"])],
              foreground=[("disabled", colors["muted"])])
    for widget in ("TCheckbutton", "TRadiobutton"):
        style.configure(widget, background=colors["bg"], foreground=colors["fg"],
                        indicatorcolor=colors["field"],
                        focuscolor=colors["accent"])
        style.map(widget,
                  background=[("active", colors["bg"])],
                  foreground=[("disabled", colors["muted"]),
                              ("active", colors["fg"])],
                  indicatorcolor=[("selected", colors["accent"]),
                                  ("disabled", colors["muted"])])
    style.configure("TNotebook", background=colors["bg"],
                    bordercolor=colors["border"])
    style.configure("TNotebook.Tab", background=colors["header"],
                    foreground=colors["fg"], padding=(12, 5),
                    bordercolor=colors["border"])
    style.map("TNotebook.Tab",
              background=[("selected", colors["field"]),
                          ("active", colors["hover"])],
              foreground=[("selected", colors["fg"]),
                          ("active", colors["fg"]),
                          ("disabled", colors["muted"])])
    style.configure("TEntry", fieldbackground=colors["field"], insertcolor=colors["fg"],
                    foreground=colors["fg"], bordercolor=colors["border"])
    style.map("TEntry", fieldbackground=[("disabled", colors["bg"])],
              foreground=[("disabled", colors["muted"])])
    style.configure("TSpinbox", fieldbackground=colors["field"],
                    foreground=colors["fg"], arrowcolor=colors["fg"],
                    bordercolor=colors["border"])
    style.configure("TCombobox", fieldbackground=colors["field"],
                    foreground=colors["fg"], background=colors["header"],
                    arrowcolor=colors["fg"], bordercolor=colors["border"],
                    insertcolor=colors["fg"], selectbackground=colors["field"],
                    selectforeground=colors["fg"])
    style.map("TCombobox",
              fieldbackground=[("readonly", colors["field"]),
                               ("disabled", colors["bg"])],
              foreground=[("readonly", colors["fg"]),
                          ("disabled", colors["muted"])],
              selectbackground=[("readonly", colors["field"])],
              selectforeground=[("readonly", colors["fg"])],
              background=[("readonly", colors["header"]),
                          ("active", colors["hover"])],
              arrowcolor=[("disabled", colors["muted"])])
    try:
        root.option_add("*TCombobox*Listbox.background", colors["field"])
        root.option_add("*TCombobox*Listbox.foreground", colors["fg"])
        root.option_add("*TCombobox*Listbox.selectBackground", colors["selection"])
        root.option_add("*TCombobox*Listbox.selectForeground", colors["selection_fg"])
    except tk.TclError:
        pass
    style.configure("Treeview", background=colors["field"],
                    fieldbackground=colors["field"], foreground=colors["fg"],
                    bordercolor=colors["border"], rowheight=22)
    style.map("Treeview",
              background=[("selected", colors["selection"])],
              foreground=[("selected", colors["selection_fg"])])
    style.configure("Treeview.Heading", background=colors["header"],
                    foreground=colors["fg"], bordercolor=colors["border"])
    style.map("Treeview.Heading", background=[("active", colors["hover"])])
    style.configure("TProgressbar", background=colors["accent"],
                    troughcolor=colors["header"])
    return colors


def system_theme() -> str | None:
    """Read the Windows apps light/dark preference, or ``None`` if unavailable."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    path = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if int(value) != 0 else "dark"
    except (OSError, TypeError, ValueError):
        return None


def font_sizes(root: tk.Misc) -> dict[str, int]:
    """Capture the current named-font sizes before scaling is applied."""
    sizes: dict[str, int] = {}
    for name in FONT_NAMES:
        try:
            sizes[name] = int(tkfont.nametofont(name, root=root).cget("size"))
        except (tk.TclError, ValueError):
            continue
    return sizes


def _apply_menu_fonts(widget: tk.Misc, font_name: str) -> None:
    try:
        children = widget.winfo_children()
    except tk.TclError:
        return
    for child in children:
        if isinstance(child, tk.Menu):
            try:
                child.configure(font=font_name)
            except tk.TclError:
                pass
        _apply_menu_fonts(child, font_name)


def apply_font_scale(root: tk.Misc, scale: str,
                     base: dict[str, int] | None = None) -> None:
    """Scale every named Tk font and the styles that depend on text size."""
    factor = FONT_SCALES.get(str(scale).lower(), 1.0)
    for name, base_size in (base or {}).items():
        try:
            tkfont.nametofont(name, root=root).configure(
                size=max(1, int(round(base_size * factor))))
        except (tk.TclError, ValueError):
            continue

    try:
        default = tkfont.nametofont("TkDefaultFont", root=root)
        line = max(12, int(default.metrics("linespace")))
        style = ttk.Style(root)
        tab_pad = (max(6, int(line * 0.45)), max(2, int(line * 0.18)))
        button_pad = (max(6, int(line * 0.55)), max(2, int(line * 0.22)))
        style.configure("TNotebook.Tab", padding=tab_pad)
        style.configure("TButton", padding=button_pad)
        style.configure("TMenubutton", padding=button_pad)
        heading = tkfont.nametofont("TkHeadingFont", root=root)
        style.configure("Treeview.Heading", font=heading.name,
                        padding=(max(4, int(line * 0.35)),
                                 max(2, int(line * 0.18))))
    except (tk.TclError, ValueError):
        pass

    try:
        menu_font = tkfont.nametofont("TkMenuFont", root=root)
        root.option_add("*Menu.font", menu_font.name)
        _apply_menu_fonts(root, menu_font.name)
    except (tk.TclError, ValueError):
        pass


def apply_density(root: tk.Misc, density: str) -> None:
    """Set tree row height for compact or normal density, scaled to the font."""
    try:
        line = tkfont.nametofont("TkDefaultFont", root=root).metrics("linespace")
        extra = 4 if str(density).lower() == "compact" else 8
        ttk.Style(root).configure("Treeview",
                                  rowheight=max(16, int(line) + extra))
    except (tk.TclError, ValueError):
        pass


def enable_high_dpi() -> bool:
    """Ask Windows for per-monitor DPI awareness before Tk is created."""
    if sys.platform != "win32":
        return False
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
        return True
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            return True
        except (AttributeError, OSError):
            return False


def apply_dpi_scaling(root: tk.Misc) -> None:
    """Match Tk's point size to the monitor DPI."""
    try:
        scale = float(root.winfo_fpixels("1i")) / 72.0
        if scale > 0:
            root.tk.call("tk", "scaling", scale)
    except (tk.TclError, ValueError):
        pass

