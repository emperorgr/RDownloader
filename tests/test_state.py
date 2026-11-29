"""Persistence tests: atomic writes and the download ledger."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.state import (DoneRegistry, GuiSettings, setting_enabled,
                               valid_window_geometry)
from rdownloader.util import write_atomic

URL = "https://source.invalid/Arcade/FBNeo/Game.7z"


class AtomicWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "file.cfg"

    def test_replaces_content_without_leftover_temp(self) -> None:
        write_atomic(self.path, "first\n")
        write_atomic(self.path, "second\n")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "second\n")
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_missing_parent_is_reported(self) -> None:
        with self.assertRaises(OSError):
            write_atomic(Path(self.tmp.name) / "missing" / "file.cfg", "x")


class GeometryTests(unittest.TestCase):
    def test_valid_geometry(self) -> None:
        self.assertTrue(valid_window_geometry("1020x1080+100+20", 1920, 1080))
        self.assertTrue(valid_window_geometry("900x600-50+10", 1920, 1080))

    def test_offscreen_or_malformed_is_rejected(self) -> None:
        for text in ("", "big", "800x500+10+10", "1000x800+5000+10",
                     "1000x800+10+5000"):
            self.assertFalse(valid_window_geometry(text, 1920, 1080), text)


class GuiSettingsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / ".rdownloader_state.cfg"
        self.settings = GuiSettings(self.path)

    def test_round_trip(self) -> None:
        self.settings.save("  https://example.com/a  ", r"D:\roms")
        self.assertEqual(self.settings.load(), ("https://example.com/a", r"D:\roms"))

    def test_missing_file_returns_empty(self) -> None:
        self.assertEqual(self.settings.load(), ("", ""))

    def test_corrupt_file_returns_empty(self) -> None:
        self.path.write_text("not an ini", encoding="utf-8")
        self.assertEqual(self.settings.load(), ("", ""))

    def test_save_leaves_no_temp_file(self) -> None:
        self.settings.save("u", "o")
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_extra_values_round_trip(self) -> None:
        self.settings.save_values({
            "url": "u", "output": "o", "regions": "USA,World", "languages": "En",
            "limit_rate": "512", "cache_age": "12", "theme": "dark",
        })
        values = self.settings.load_values()
        self.assertEqual(values["regions"], "USA,World")
        self.assertEqual(values["languages"], "En")
        self.assertEqual(values["limit_rate"], "512")
        self.assertEqual(values["cache_age"], "12")
        self.assertEqual(values["theme"], "dark")

    def test_remember_login_default_and_persist(self) -> None:
        values = self.settings.load_values()
        self.assertTrue(setting_enabled(values, "remember_login", default=True))

        self.settings.save_values({"remember_login": "0"})
        values = self.settings.load_values()
        self.assertFalse(setting_enabled(values, "remember_login", default=True))

        self.settings.save_values({"remember_login": "1"})
        values = self.settings.load_values()
        self.assertTrue(setting_enabled(values, "remember_login", default=True))

    def test_save_keeps_other_values(self) -> None:
        self.settings.save_values({"url": "u", "output": "o", "regions": "USA"})
        self.settings.save("new-url", "new-output")
        values = self.settings.load_values()
        self.assertEqual(values["url"], "new-url")
        self.assertEqual(values["output"], "new-output")
        self.assertEqual(values["regions"], "USA")

    def test_missing_keys_default_to_empty(self) -> None:
        self.settings.save("u", "o")
        values = self.settings.load_values()
        for key in ("regions", "languages", "limit_rate", "cache_age", "theme"):
            self.assertEqual(values[key], "")

    def test_partial_updates_preserve_geometry(self) -> None:
        self.settings.save_values({"url": "u", "geometry": "1000x900+10+10"})
        self.settings.save_values({"languages": "En"})
        values = self.settings.load_values()
        self.assertEqual(values["geometry"], "1000x900+10+10")
        self.assertEqual(values["languages"], "En")


class DoneRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.registry = DoneRegistry(self.folder)

    def test_add_and_read(self) -> None:
        self.registry.add(URL)
        self.assertEqual(self.registry.read(), {URL})
        self.assertTrue((self.folder / ".rdownloader_done.cfg").exists())

    def test_duplicates_are_not_written_twice(self) -> None:
        self.registry.add(URL)
        self.registry.add(URL)
        self.registry.add("  " + URL + "  ")
        lines = (self.folder / ".rdownloader_done.cfg").read_text(
            encoding="utf-8").splitlines()
        self.assertEqual(lines, [URL])

    def test_blank_url_is_ignored(self) -> None:
        self.registry.add("   ")
        self.assertEqual(self.registry.read(), set())

    def test_reset(self) -> None:
        self.registry.add(URL)
        self.assertTrue(self.registry.reset())
        self.assertFalse(self.registry.reset())
        self.assertEqual(self.registry.read(), set())

    def test_second_instance_sees_existing_entries(self) -> None:
        self.registry.add(URL)
        other = DoneRegistry(self.folder)
        self.assertEqual(other.read(), {URL})


if __name__ == "__main__":
    unittest.main()
