"""Removed-on-server detection, move/delete helpers and the compare CSV writer."""

from __future__ import annotations

import csv
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.removed import (REMOVED_FOLDER, delete_removed, find_removed,
                                 move_removed, needs_second_confirmation,
                                 totals, write_report)
from rdownloader.util import REMOVED


def _touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class FindRemovedTests(unittest.TestCase):
    def test_unmatched_local_file_is_reported_with_size_and_relative_path(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kept = _touch(root / "32x" / "kept.7z", b"12345")
            gone = _touch(root / "32x" / "gone.7z", b"1234567")
            found = find_removed(root, root, [kept])
            self.assertEqual([item.path for item in found], [gone])
            self.assertEqual(found[0].size, 7)
            self.assertEqual(found[0].relative, "32x/gone.7z")

    def test_file_matched_elsewhere_by_name_is_not_removed(self) -> None:
        # The remote file maps to 32x/a.7z, but the matcher paired it with
        # Other/a.7z. The matched path is passed in, so Other/a.7z stays.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            elsewhere = _touch(root / "Other" / "a.7z")
            self.assertEqual(find_removed(root, root, [elsewhere]), [])

    def test_extension_filter_limits_what_is_reported(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch(root / "a.7z")
            _touch(root / "notes.txt")
            found = find_removed(root, root, [],
                                 accept=lambda name: name.lower().endswith(".7z"))
            self.assertEqual([item.path.name for item in found], ["a.7z"])

    def test_scoped_subtree_ignores_files_outside_it(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            inside = _touch(root / "32x" / "inside.7z")
            _touch(root / "Misc" / "outside.7z")
            found = find_removed(root, root / "32x", [])
            self.assertEqual([item.path for item in found], [inside])

    def test_sidecars_partials_cookies_and_hidden_files_are_never_reported(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (".rdownloader_state.cfg", ".rdownloader_done.cfg",
                         "game.7z.rdpart", "game.7z.rdpart.json",
                         "retroroms-cookies.txt", ".hidden.7z"):
                _touch(root / name)
            self.assertEqual(find_removed(root, root, []), [])

    def test_removed_folder_and_hidden_folders_are_not_entered(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch(root / REMOVED_FOLDER / "old.7z")
            _touch(root / ".rdownloader_runs" / "run.7z")
            real = _touch(root / "32x" / "real.7z")
            self.assertEqual([item.path for item in find_removed(root, root, [])],
                             [real])

    def test_missing_subtree_returns_empty_list(self) -> None:
        with TemporaryDirectory() as tmp:
            self.assertEqual(find_removed(Path(tmp), Path(tmp) / "nope", []), [])

    def test_status_constant_is_the_documented_text(self) -> None:
        self.assertEqual(REMOVED, "Removed")


class MoveAndDeleteTests(unittest.TestCase):
    def test_move_places_file_under_removed_folder_and_keeps_relative_path(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = _touch(root / "32x" / "gone.7z", b"abc")
            files = find_removed(root, root, [])
            messages: list[str] = []
            outcomes = move_removed(files, root, log=messages.append)
            target = root / REMOVED_FOLDER / "32x" / "gone.7z"
            self.assertTrue(outcomes[0].done)
            self.assertTrue(target.exists())
            self.assertFalse(source.exists())
            self.assertEqual(len(messages), 1)
            self.assertIn("gone.7z", messages[0])

    def test_move_never_overwrites_an_existing_target(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = _touch(root / "a.7z", b"new")
            existing = _touch(root / REMOVED_FOLDER / "a.7z", b"old")
            outcomes = move_removed(find_removed(root, root, []), root)
            self.assertFalse(outcomes[0].done)
            self.assertEqual(existing.read_bytes(), b"old")
            self.assertEqual(source.read_bytes(), b"new")

    def test_delete_removes_files_and_logs_each_one(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = _touch(root / "a.7z")
            second = _touch(root / "b.7z")
            messages: list[str] = []
            outcomes = delete_removed(find_removed(root, root, []), log=messages.append)
            self.assertTrue(all(outcome.done for outcome in outcomes))
            self.assertFalse(first.exists() or second.exists())
            self.assertEqual(len(messages), 2)

    def test_delete_reports_a_file_that_vanished_meanwhile(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch(root / "late.7z")
            item = find_removed(root, root, [])
            (root / "late.7z").unlink()
            outcomes = delete_removed(item)
            self.assertFalse(outcomes[0].done)
            self.assertIn("Not deleted", outcomes[0].message)

    def test_totals_and_second_confirmation_threshold(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _touch(root / "a.7z", b"12")
            _touch(root / "b.7z", b"345")
            self.assertEqual(totals(find_removed(root, root, [])), (2, 5))
        self.assertFalse(needs_second_confirmation(50))
        self.assertTrue(needs_second_confirmation(51))


class SummaryTests(unittest.TestCase):
    def test_compare_log_line_includes_removed_count(self) -> None:
        from rdownloader.gui.app import App
        from rdownloader.util import CURRENT, NEW, UPDATE

        text = App._compare_summary({NEW: 1, UPDATE: 2, CURRENT: 3, REMOVED: 4}, 5)
        self.assertEqual(text, "Compare: 1 new, 2 update, 3 current, 4 removed "
                               "(5 ignored: same size, newer server date)")


class ReportTests(unittest.TestCase):
    def test_report_has_header_rows_and_empty_cells_for_none(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.csv"
            count = write_report(path, [
                ("Update", "32x/a, b.7z", 1400, "D:/x/a.7z", 1200, "2026-01-02", "2025-12-01"),
                (REMOVED, "", None, "D:/x/gone.7z", 9, None, "2026-03-04"),
            ])
            self.assertEqual(count, 2)
            raw = path.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "Excel needs a UTF-8 BOM")
            with path.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(rows[0], ["status", "remote_path", "remote_size", "local_path",
                                       "local_size", "remote_date", "local_date"])
            self.assertEqual(rows[1][1], "32x/a, b.7z")          # comma is quoted
            self.assertEqual(rows[2], [REMOVED, "", "", "D:/x/gone.7z", "9", "", "2026-03-04"])


if __name__ == "__main__":
    unittest.main()
