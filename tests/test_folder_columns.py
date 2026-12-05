"""Folder and file columns: Update wording in the tree, aggregates, pending and local dates."""

from __future__ import annotations

import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.gui import App, DisplayFile
from rdownloader.selection import SelectionStore
from rdownloader.state import STATE_FILE, GuiSettings

BASE = "https://source.invalid/Arcade/FBNeo"


class FolderColumnTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.app = App(self.root)
        self.app.settings = GuiSettings(Path(self.tmp.name) / STATE_FILE)
        self.app.queue_path = Path(self.tmp.name) / "queue.json"
        self.app.cache_dir = Path(self.tmp.name) / "cache"
        self.app.selection_store = SelectionStore(Path(self.tmp.name) / "selection.json")
        for name in ("showinfo", "showwarning", "showerror", "askyesno"):
            patcher = mock.patch(f"tkinter.messagebox.{name}", return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app.base_path = "/Arcade/FBNeo"
        self.app._scan_base_url = BASE
        self.new = BASE + "/32x/new.7z"
        self.upd = BASE + "/32x/upd.7z"
        self.same = BASE + "/32x/same.7z"
        self.unknown = BASE + "/32x/unknown.7z"

    def _show(self, rows) -> None:  # noqa: ANN001
        self.app.files = [row.url for row in rows]
        self.app.selected = set(self.app.files)
        self.app._show_files(rows)
        self.root.update_idletasks()

    def _standard_rows(self) -> list[DisplayFile]:
        return [
            DisplayFile(self.new, "Pending", date(2026, 11, 14), None, "New",
                        remote_size=10),
            DisplayFile(self.upd, "Pending", date(2026, 11, 12), date(2026, 11, 1),
                        "Update", remote_size=30, local_size=20, local_path=Path("x")),
            DisplayFile(self.same, "Pending", date(2026, 11, 10), date(2026, 11, 9),
                        "Current", remote_size=5, local_size=5,
                        local_path=Path("y")),
            DisplayFile(self.unknown, "Pending", date(2026, 11, 3), None, "New",
                        remote_size=None),
        ]

    # ------------------------------------------------------------ Update column
    def test_folder_shows_none_when_nothing_changed(self) -> None:
        self._show([DisplayFile(self.same, "Pending", date(2026, 11, 10),
                                date(2026, 11, 10), "Current", remote_size=5,
                                local_size=5, local_path=Path("y"))])
        self.assertEqual(self.app.tree.set("folder:32x", "update"), "None")
        self.assertEqual(self.app.tree.set(self.same, "update"), "None")

    def test_folder_counts_updates_and_new_files(self) -> None:
        self._show(self._standard_rows())
        self.assertEqual(self.app.tree.set("folder:32x", "update"), "1 upd, 2 new")
        self.assertEqual(self.app.tree.set(self.new, "update"), "New")
        self.assertEqual(self.app.tree.set(self.upd, "update"), "Update")

    def test_to_delete_count_is_added_to_the_folder_text(self) -> None:
        self._show(self._standard_rows())
        self.app._folder_removed["folder:32x"] = 5
        self.app._display_folder_status("folder:32x")
        self.assertEqual(self.app.tree.set("folder:32x", "update"),
                         "1 upd, 2 new, 5 to delete")

    def test_removed_only_folder_text_is_to_delete_without_a_removed_folder_row(self) -> None:
        self._show([DisplayFile(self.same, "Pending", date(2026, 11, 10),
                                date(2026, 11, 10), "Current", remote_size=5,
                                local_size=5, local_path=Path("y"))])
        self.app._folder_removed["folder:32x"] = 2
        self.app._display_folder_status("folder:32x")
        self.assertEqual(self.app.tree.set("folder:32x", "update"), "2 to delete")

    def test_pending_folder_shows_pending_text(self) -> None:
        self._show(self._standard_rows())
        self.app._mark_url_pending(self.new)
        self.app._display_folder_status("folder:32x")
        self.assertTrue(self.app.tree.set("folder:32x", "update").startswith("Pending"))

    # ------------------------------------------------------------- aggregates
    def test_remote_folder_size_is_exact_when_every_size_is_known(self) -> None:
        self._show(self._standard_rows()[:3])
        self.assertEqual(self.app.tree.set("folder:32x", "size"), "45 B")

    def test_remote_folder_size_gets_a_tilde_while_a_size_is_unknown(self) -> None:
        self._show(self._standard_rows())
        self.assertEqual(self.app.tree.set("folder:32x", "size"), "~45 B")

    def test_remote_folder_size_is_a_dash_when_no_size_is_known(self) -> None:
        rows = [DisplayFile(self.unknown, "Pending", date(2026, 11, 3), None, "New",
                            remote_size=None)]
        self._show(rows)
        self.assertEqual(self.app.tree.set("folder:32x", "size"), "—")

    def test_local_folder_size_sums_only_the_matched_local_files(self) -> None:
        self._show(self._standard_rows())
        self.assertEqual(self.app.tree.set("folder:32x", "local_size"), "25 B")
        self.assertEqual(self.app.tree.set(self.new, "local_size"), "")

    def test_folder_dates_use_listing_dates_and_newest_matched_local_file(self) -> None:
        self._show(self._standard_rows())
        self.assertEqual(self.app.tree.set("folder:32x", "modified"), "2026-11-14")
        self.assertEqual(self.app.tree.set("folder:32x", "local_date"), "2026-11-09")

    def test_file_local_date_comes_from_the_matched_local_file(self) -> None:
        self._show(self._standard_rows())
        self.assertEqual(self.app.tree.set(self.same, "local_date"), "2026-11-09")
        self.assertEqual(self.app.tree.set(self.new, "local_date"), "")
        self.assertEqual(self.app.tree.set(self.same, "size"), "5 B")
        self.assertEqual(self.app.tree.set(self.same, "local_size"), "5 B")

    def test_folder_aggregates_drop_to_empty_when_a_folder_has_no_local_match(self) -> None:
        self._show([DisplayFile(self.new, "Pending", date(2026, 11, 14), None, "New",
                                remote_size=10)])
        self.assertEqual(self.app.tree.set("folder:32x", "local_size"), "")
        self.assertEqual(self.app.tree.set("folder:32x", "local_date"), "")


if __name__ == "__main__":
    unittest.main()
