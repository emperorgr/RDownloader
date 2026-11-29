"""Portable-vs-installed path selection tests."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.paths import choose_state_dir, is_writable


class WritableTests(unittest.TestCase):
    def test_writable_folder(self) -> None:
        with TemporaryDirectory() as folder:
            base = Path(folder) / "state"
            self.assertTrue(is_writable(base))
            self.assertTrue(base.is_dir())
            self.assertEqual(list(base.iterdir()), [])

    def test_file_instead_of_folder_is_not_writable(self) -> None:
        with TemporaryDirectory() as folder:
            blocker = Path(folder) / "state"
            blocker.write_text("x", encoding="utf-8")
            self.assertFalse(is_writable(blocker))


class ChooseStateDirTests(unittest.TestCase):
    def test_writable_base_wins(self) -> None:
        with TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            appdata = Path(folder) / "appdata"
            self.assertEqual(choose_state_dir(base, appdata), base)

    def test_read_only_base_falls_back_to_appdata(self) -> None:
        with TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.write_text("not a folder", encoding="utf-8")
            appdata = Path(folder) / "appdata"
            self.assertEqual(choose_state_dir(base, appdata), appdata)
            self.assertTrue(appdata.is_dir())

    def test_portable_marker_forces_base(self) -> None:
        with TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            appdata = Path(folder) / "appdata"
            self.assertEqual(choose_state_dir(base, appdata, portable=True), base)


if __name__ == "__main__":
    unittest.main()
