"""Update-column wording, its sort order, and the folder size helpers (no window needed)."""

from __future__ import annotations

import unittest

from rdownloader.gui.common import (TO_DELETE_TEXT, UPDATE_NONE, file_update_text,
                                    folder_size_text, folder_update_text,
                                    remote_folder_parts, update_sort_rank)
from rdownloader.util import CURRENT, NEW, REMOVED, SIZE_DIFF, UPDATE, human_bytes


class FileUpdateTextTests(unittest.TestCase):
    def test_each_internal_status_has_its_column_text(self) -> None:
        self.assertEqual(file_update_text(CURRENT), "None")
        self.assertEqual(file_update_text(NEW), "New")
        self.assertEqual(file_update_text(UPDATE), "Update")
        self.assertEqual(file_update_text(SIZE_DIFF), "Update")
        self.assertEqual(file_update_text(REMOVED), "To delete")

    def test_internal_statuses_are_unchanged(self) -> None:
        self.assertEqual((CURRENT, NEW, UPDATE, REMOVED), ("Current", "New", "Update", "Removed"))


class FolderUpdateTextTests(unittest.TestCase):
    def test_no_change_reads_none(self) -> None:
        self.assertEqual(folder_update_text(0, 0, 0, 9), "None")

    def test_only_new(self) -> None:
        self.assertEqual(folder_update_text(0, 3, 0, 9), "3 new")

    def test_only_updates(self) -> None:
        self.assertEqual(folder_update_text(12, 0, 0, 40), "12 upd")

    def test_updates_and_new_in_that_order(self) -> None:
        self.assertEqual(folder_update_text(12, 3, 0, 40), "12 upd, 3 new")

    def test_to_delete_is_appended(self) -> None:
        self.assertEqual(folder_update_text(12, 3, 5, 40), "12 upd, 3 new, 5 to delete")

    def test_only_to_delete(self) -> None:
        self.assertEqual(folder_update_text(0, 0, 4, 9), "4 to delete")

    def test_folder_without_remote_files_is_blank(self) -> None:
        self.assertEqual(folder_update_text(0, 0, 0, 0), "")

    def test_large_counts_use_thousands_separators(self) -> None:
        self.assertEqual(folder_update_text(1234, 0, 0, 2000), "1,234 upd")


class SortRankTests(unittest.TestCase):
    def test_updates_then_new_then_to_delete_then_none_then_pending(self) -> None:
        order = ["Update", "12 upd, 3 new", "New", "3 new", TO_DELETE_TEXT, "4 to delete",
                 UPDATE_NONE, "Pending…"]
        ranks = [update_sort_rank(text) for text in order]
        self.assertEqual(ranks, [1, 1, 0, 0, 2, 2, 3, 5])
        self.assertLess(update_sort_rank("New"), update_sort_rank("Update"))


class FolderSizeTextTests(unittest.TestCase):
    def test_exact_when_every_size_is_known(self) -> None:
        self.assertEqual(folder_size_text(45, 0, 3, human_bytes), "45 B")

    def test_tilde_while_some_sizes_are_unknown(self) -> None:
        self.assertEqual(folder_size_text(15, 1, 3, human_bytes), "~15 B")

    def test_dash_when_no_size_is_known_yet(self) -> None:
        self.assertEqual(folder_size_text(0, 3, 3, human_bytes), "—")

    def test_empty_folder_has_no_size_text(self) -> None:
        self.assertEqual(folder_size_text(0, 0, 0, human_bytes), "")


class RemoteFolderPartsTests(unittest.TestCase):
    def test_parts_are_relative_to_the_scan_base_without_the_file_name(self) -> None:
        base = "https://host.invalid/Arcade/FBNeo"
        self.assertEqual(remote_folder_parts(base + "/32x/Sub/a.7z", base), ("32x", "Sub"))
        self.assertEqual(remote_folder_parts(base + "/root.7z", base), ())


if __name__ == "__main__":
    unittest.main()
