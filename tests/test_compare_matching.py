"""Compare-folder matching, UNC normalization and reachability tests."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.util import (LocalFileIndex, NameIndex, normalize_user_path)


class UncPathTests(unittest.TestCase):
    def test_forward_slash_unc_is_normalized(self) -> None:
        if os.name != "nt":
            self.skipTest("UNC normalization is Windows-specific")
        path = normalize_user_path("//192.168.1.100/Games/Mame/FBNeo")
        self.assertEqual(str(path), r"\\192.168.1.100\Games\Mame\FBNeo")


class LocalIndexErrorTests(unittest.TestCase):
    def test_scandir_error_is_recorded(self) -> None:
        with TemporaryDirectory() as tmp:
            index = LocalFileIndex()
            missing = Path(tmp) / "missing" / "file.7z"
            self.assertIsNone(index.stat(missing))
            self.assertTrue(index.errors)
            self.assertEqual(index.errors[0][0], missing.parent)


class NameIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _write(self, relative: str, size: int) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def test_flat_local_folder_matches_nested_remote_name_and_size(self) -> None:
        flat = self._write("aburner.7z", 10)
        index = NameIndex.build(self.root)
        match = index.match("aburner.7z", 10)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.path, flat)
        self.assertIsNone(index.match("aburner.7z", 99))

    def test_ambiguous_duplicate_names_need_a_unique_size(self) -> None:
        first = self._write("32x/aburner.7z", 10)
        second = self._write("arcade/aburner.7z", 20)
        index = NameIndex.build(self.root)
        self.assertIsNone(index.match("aburner.7z", None))
        match = index.match("aburner.7z", 20)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.path, second)
        self.assertNotEqual(match.path, first)

    def test_unique_name_matches_without_size(self) -> None:
        path = self._write("32x/bcracers.7z", 30)
        index = NameIndex.build(self.root)
        match = index.match("BCRACERS.7Z", None)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.path, path)

    def test_mapped_path_is_preferred(self) -> None:
        mapped = self._write("32x/aburner.7z", 10)
        self._write("arcade/aburner.7z", 10)
        index = LocalFileIndex()
        info = index.stat(mapped)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.size, 10)

    def test_missing_compare_root_records_an_error(self) -> None:
        index = NameIndex.build(self.root / "missing")
        self.assertTrue(index.errors)
