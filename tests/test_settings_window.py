"""Pure helper tests for the Settings window (no display required)."""

from __future__ import annotations

import unittest

from rdownloader.gui.settings_window import (ACCENT_PRESETS, account_text,
                                              allowance_text, filter_summary)
from rdownloader.theme import ACCENTS

try:
    import tkinter as tk

    from rdownloader.gui import App

    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001 - headless machines or Python without Tk
    TK_AVAILABLE = False


class SettingsHelperTests(unittest.TestCase):
    def test_filter_summary(self) -> None:
        self.assertEqual(filter_summary("", ""),
                         "Regions: all · Languages: all")
        self.assertEqual(filter_summary("USA, Europe", "En"),
                         "Regions: USA · Europe · Languages: En")

    def test_allowance_text(self) -> None:
        self.assertEqual(allowance_text("RetroRoms BDA", 37, 100),
                         "RetroRoms BDA: 37/100 files in last 24 h")
        self.assertEqual(allowance_text("LoLRoms", 0, 0), "")

    def test_account_indicator_text(self) -> None:
        self.assertEqual(account_text("RetroRoms BDA", False, 0, 100),
                         "RetroRoms BDA: not signed in")
        self.assertEqual(account_text("RetroRoms BDA", True, 37, 100),
                         "RetroRoms BDA: signed in · 37/100 today")
        self.assertEqual(account_text("RetroRoms BDA", True, 0, 0),
                         "RetroRoms BDA: signed in")

    def test_accent_presets_match_theme(self) -> None:
        self.assertEqual(set(ACCENT_PRESETS), set(ACCENTS))


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class SettingsLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = App(self.root)
        self.settings = self.app.settings_window

    def tearDown(self) -> None:
        self.root.destroy()

    def test_no_sibling_widgets_share_a_grid_cell(self) -> None:
        for name, tab in self.settings.tabs.items():
            self._walk(tab, name)

    def test_font_scales_fit_tabs_and_button_bar(self) -> None:
        from tkinter import font as tkfont
        from tkinter import ttk

        window = self.settings.window
        window.deiconify()
        for theme_name in ("light", "dark", "high_contrast"):
            for scale in ("S", "M", "L"):
                self.app.font_scale_var.set(scale)
                self.app._apply_theme(theme_name, save=False)
                self.settings.refit()
                window.update_idletasks()

                font = tkfont.nametofont("TkDefaultFont", root=window)
                pad_x = self.settings._tab_pad_x()
                required_tabs = sum(font.measure(name) + 2 * pad_x
                                    for name in self.settings.tabs)
                self.assertGreaterEqual(
                    window.winfo_reqwidth(), required_tabs,
                    f"{theme_name}/{scale}: tabs do not fit")
                self.assertGreaterEqual(
                    window.winfo_reqwidth(),
                    self.settings.notebook.winfo_reqwidth(),
                    f"{theme_name}/{scale}: window narrower than notebook")
                content_height = (self.settings.notebook.winfo_reqheight()
                                  + self.settings.button_bar.winfo_reqheight())
                self.assertGreaterEqual(
                    window.winfo_reqheight(), content_height,
                    f"{theme_name}/{scale}: buttons could be clipped")
                self.assertTrue(self.settings.button_bar.winfo_manager())

    def test_hint_labels_wrap_to_their_frame(self) -> None:
        from tkinter import ttk

        window = self.settings.window
        window.deiconify()
        window.update_idletasks()
        hints = 0
        texts: list[str] = []
        for tab in self.settings.tabs.values():
            for widget in self._descendants(tab):
                if not isinstance(widget, ttk.Label):
                    continue
                wrap = str(widget.cget("wraplength"))
                if not wrap:
                    continue
                hints += 1
                texts.append(str(widget.cget("text")))
                self.assertGreater(int(wrap), 0)
                self.assertEqual(str(widget.cget("justify")), "left")
                self.assertEqual(str(widget.cget("anchor")), "w")
                self.assertIn("ew", str(widget.grid_info().get("sticky", "")))
        self.assertGreater(hints, 0)
        self.assertTrue(any(text.startswith("Why dates") for text in texts))
        self.assertTrue(any(text.startswith("Why: the site") for text in texts))

    def _descendants(self, parent: tk.Misc):
        for child in parent.winfo_children():
            yield child
            yield from self._descendants(child)

    def _walk(self, parent: tk.Misc, path: str) -> None:
        cells: dict[tuple[int, int], tk.Misc] = {}
        for child in parent.winfo_children():
            info = child.grid_info()
            if info:
                key = (int(info.get("row", 0)), int(info.get("column", 0)))
                self.assertNotIn(
                    key, cells,
                    f"{path}: {child.winfo_class()} overlaps "
                    f"{cells.get(key).winfo_class() if cells.get(key) else ''}")
                cells[key] = child
            self._walk(child, f"{path}/{child.winfo_class()}")


if __name__ == "__main__":
    unittest.main()
