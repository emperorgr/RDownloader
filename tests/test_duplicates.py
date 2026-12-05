"""Read-only nested-duplicate helper tests."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.duplicates import (find_nested_folder, merge_into_parent,
                                    scan_folder)


class DuplicateHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "Output"
        self.nested = self.output / "FBNeo"
        (self.nested / "a2600").mkdir(parents=True)
        (self.nested / "coleco").mkdir(parents=True)
        (self.nested / "a2600" / "game.7z").write_bytes(b"a" * 10)
        (self.nested / "coleco" / "other.7z").write_bytes(b"b" * 20)
        (self.output / "a2600").mkdir(parents=True)
        (self.output / "a2600" / "existing.7z").write_bytes(b"c" * 5)

    def test_find_and_scan_only_the_nested_folder(self) -> None:
        source = find_nested_folder(self.output, "FBNeo")
        self.assertEqual(source, self.nested)
        scan = scan_folder(source)
        self.assertEqual(scan.files, 2)
        self.assertEqual(scan.size, 30)
        self.assertEqual(scan.per_folder["a2600"], (1, 10))
        self.assertEqual(scan.per_folder["coleco"], (1, 20))
        self.assertIsNone(find_nested_folder(self.output, "NotThere"))
        self.assertIsNone(find_nested_folder(self.output, ""))

    def test_merge_moves_files_and_keeps_existing_destinations(self) -> None:
        # A destination with the same relative name already exists: keep it.
        (self.output / "a2600" / "game.7z").write_bytes(b"keep")

        moved = merge_into_parent(self.nested, self.output)

        self.assertEqual(moved.moved, 1)       # coleco/other.7z
        self.assertEqual(moved.skipped, 1)     # a2600/game.7z
        self.assertEqual(moved.moved_bytes, 20)
        self.assertEqual((self.output / "coleco" / "other.7z").read_bytes(),
                         b"b" * 20)
        self.assertEqual((self.output / "a2600" / "game.7z").read_bytes(), b"keep")
        self.assertEqual((self.nested / "a2600" / "game.7z").read_bytes(), b"a" * 10)
        self.assertFalse((self.nested / "coleco" / "other.7z").exists())
        self.assertFalse(moved.errors)


if __name__ == "__main__":
    unittest.main()
