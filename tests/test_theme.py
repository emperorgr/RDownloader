"""Theme palette tests (no Tk widgets)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from rdownloader import theme
from rdownloader.state import GuiSettings
from rdownloader.theme import ACCENTS, DARK, HIGH_CONTRAST, LIGHT, THEMES, palette


class _Key:
    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


def _fake_winreg(value: int | None = None, error: Exception | None = None):
    def open_key(*args):  # noqa: ANN002
        if error is not None:
            raise error
        return _Key()

    def query_value(*args):  # noqa: ANN002
        if error is not None:
            raise error
        return value, 1

    return SimpleNamespace(HKEY_CURRENT_USER=object(), OpenKey=open_key,
                           QueryValueEx=query_value)


class SystemThemeTests(unittest.TestCase):
    def test_registry_value_selects_light_or_dark(self) -> None:
        for value, expected in ((1, "light"), (0, "dark")):
            with mock.patch.object(theme.sys, "platform", "win32"), \
                    mock.patch.dict(sys.modules, {"winreg": _fake_winreg(value)}):
                self.assertEqual(theme.system_theme(), expected)

    def test_missing_registry_value_falls_back(self) -> None:
        fake = _fake_winreg(error=OSError("missing"))
        with mock.patch.object(theme.sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"winreg": fake}):
            self.assertIsNone(theme.system_theme())

    def test_non_windows_is_a_noop(self) -> None:
        with mock.patch.object(theme.sys, "platform", "linux"):
            self.assertIsNone(theme.system_theme())


class PaletteTests(unittest.TestCase):
    def test_known_themes(self) -> None:
        self.assertIs(palette("light"), LIGHT)
        self.assertIs(palette("DARK"), DARK)
        self.assertIs(palette("high_contrast"), HIGH_CONTRAST)
        self.assertNotEqual(LIGHT["bg"], DARK["bg"])

    def test_unknown_theme_falls_back_to_light(self) -> None:
        self.assertIs(palette("solarized"), LIGHT)

    def test_palettes_share_the_same_keys(self) -> None:
        expected = set(LIGHT)
        for name, colors in THEMES.items():
            self.assertEqual(set(colors), expected, name)

    def test_accent_overrides_only_the_accent(self) -> None:
        for name, accent in (("light", "green"), ("dark", "rose"),
                             ("high_contrast", "amber")):
            colors = palette(name, accent)
            self.assertEqual(colors["accent"], ACCENTS[accent])
            self.assertEqual(colors["bg"], THEMES[name]["bg"])
            self.assertNotEqual(colors, THEMES[name])
        self.assertEqual(LIGHT["accent"], "#2563eb")

    def test_theme_settings_round_trip(self) -> None:
        with TemporaryDirectory() as tmp:
            settings = GuiSettings(Path(tmp) / "state.cfg")
            settings.save_values({"theme": "high_contrast", "accent": "violet",
                                  "font_scale": "L", "row_density": "compact"})
            values = settings.load_values()
            self.assertEqual(values["theme"], "high_contrast")
            self.assertEqual(values["accent"], "violet")
            self.assertEqual(values["font_scale"], "L")
            self.assertEqual(values["row_density"], "compact")


if __name__ == "__main__":
    unittest.main()
