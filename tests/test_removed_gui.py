"""End-to-end Removed-file flow: compare worker, tree rows, selection and actions.

Drives the real compare worker and event handler (same style as
test_gui_flow) with a fake listing, then checks the Removed rows.
"""

from __future__ import annotations

import csv
import queue
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.cache import ScanCache
from rdownloader.removed import REMOVED_FOLDER
from rdownloader.selection import SelectionStore, selection_key
from rdownloader.state import STATE_FILE, DoneRegistry, GuiSettings
from rdownloader.gui.common import TO_DELETE_TEXT
from rdownloader.util import ListingEntry, REMOVED
from tests.test_gui_flow import BASE, FakeClient

try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class RemovedFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.output = root / "out"
        self.output.mkdir()
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.addCleanup(self.tk.destroy)
        from rdownloader.gui import App
        self.app = App(self.tk)
        self.app.settings = GuiSettings(root / STATE_FILE)
        self.app.queue_path = root / "queue.json"
        self.app.cache_dir = root / "cache"
        self.app.cache = ScanCache(root / "scans")
        self.app.selection_store = SelectionStore(root / "selection.json")
        self.app.out.delete(0, "end")
        self.app.out.insert(0, str(self.output))
        self.app.base_path = "/Arcade/FBNeo"
        self.app._scan_base_url = BASE
        self.app._active_selection_key = selection_key(BASE, str(self.output))
        self.app.detect_removed.set(True)
        self.app.compare_var.set("")
        for name in ("showinfo", "showwarning", "showerror", "askyesno"):
            patcher = mock.patch(f"tkinter.messagebox.{name}", return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.kept = BASE + "/32x/aburner.7z"
        self.wanted = BASE + "/32x/bracers.7z"
        FakeClient.listing = [ListingEntry(self.kept, "aburner.7z"),
                              ListingEntry(self.wanted, "bracers.7z", date(2026, 11, 1))]
        FakeClient.sizes = {self.kept: 10, self.wanted: 30}
        FakeClient.batch_calls = []
        # Mapped local layout for BASE is output/32x/<name>.
        self.local_dir = self.output / "32x"
        self.local_dir.mkdir(parents=True)
        (self.local_dir / "aburner.7z").write_bytes(b"x" * 10)     # current
        self.orphan = self.local_dir / "orphan.7z"                   # not on server
        self.orphan.write_bytes(b"y" * 7)
        (self.local_dir / ".rdownloader_state.cfg").write_text("x")  # sidecar, ignored

    def _drain(self) -> None:
        while True:
            try:
                kind, payload = self.app.q.get_nowait()
            except queue.Empty:
                return
            self.app._handle_event(kind, payload)

    def _compare_all(self) -> None:
        self.app.fetch_sizes.set(True)
        opts = self.app._opts()
        opts.fetch_sizes = True
        registry = DoneRegistry(self.output)
        self.app._load_gen += 1
        with mock.patch("rdownloader.gui.RDownloaderClient", FakeClient):
            self.app._load_worker(BASE, False, None, opts, registry, (),
                                  self.app._load_gen)
        self._drain()
        urls = list(self.app._iid_by_name.values())
        dates = {url: self.app._file_remote_date.get(url) for url in urls}
        sizes = {url: self.app._file_remote_size.get(url) for url in urls}
        self.app._recompare_worker(urls, BASE, "", str(self.output), "", dates, sizes,
                                   False, True, True, ())
        self._drain()

    def _removed_iid(self) -> str:
        from rdownloader.gui.common import REMOVED_IID_PREFIX
        return REMOVED_IID_PREFIX + str(self.orphan)

    def test_orphan_is_shown_as_removed_and_never_selected(self) -> None:
        self._compare_all()
        iid = self._removed_iid()
        self.assertTrue(self.app.tree.exists(iid))
        self.assertEqual(self.app.tree.set(iid, "update"), TO_DELETE_TEXT)
        self.assertEqual(self.app.tree.set(iid, "status"), "Not on server")
        self.assertEqual(self.app.tree.set(iid, "local_size"), "7 B")
        self.assertEqual(self.app.tree.set(iid, "size"), "")  # no remote size
        self.assertEqual(self.app.tree.set(iid, "local_date"),
                         date.fromtimestamp(self.orphan.stat().st_mtime).isoformat())
        self.app._set_file_selected(iid, True)
        self.assertNotIn(iid, self.app.selected)
        self.assertNotIn(str(self.orphan), self.app.selected)
        # Folder recursion never offers the removed row either.
        self.assertNotIn(iid, list(self.app._descendant_files("folder:32x")))

    def test_local_only_folders_are_never_listed_or_flagged(self) -> None:
        # _Extra has no remote counterpart at the compare root; FBNeo/ is a
        # local-only folder nested inside the scanned 32x folder.
        extra = self.output / "_Extra"
        extra.mkdir()
        (extra / "manual.7z").write_bytes(b"1" * 5)
        nested = self.local_dir / "FBNeo"
        nested.mkdir()
        (nested / "nested.7z").write_bytes(b"2" * 6)
        self._compare_all()
        self.assertFalse(self.app.tree.exists("folder:_Extra"))
        self.assertFalse(self.app.tree.exists("folder:32x/FBNeo"))
        self.assertEqual(set(self.app._removed_files), {self._removed_iid()})
        self.assertTrue((extra / "manual.7z").exists(), "detection never deletes")
        self.assertTrue((nested / "nested.7z").exists())

    def test_folder_menu_reviews_files_to_delete_without_deleting(self) -> None:
        self._compare_all()
        menu = self.app._build_tree_menu("folder:32x")
        labels = [menu.entrycget(index, "label") for index in range(menu.index("end") + 1)
                  if menu.type(index) == "command"]
        self.assertIn("Review files to delete in this folder\u2026", labels)
        self.app._show_removed_list([self._removed_iid()], "Files to delete in this folder")
        for child in self.tk.winfo_children():
            if isinstance(child, tk.Toplevel):
                child.destroy()
        self.assertTrue(self.orphan.exists())
        self.assertIn(self._removed_iid(), self.app._removed_files)

    def test_delete_confirmation_shows_counts_and_a_sample(self) -> None:
        self._compare_all()
        with mock.patch("tkinter.messagebox.askyesno", return_value=False) as ask:
            self.app._removed_action("delete", [self._removed_iid()])
        message = ask.call_args[0][1]
        self.assertIn("Permanently delete 1 file(s)", message)
        self.assertIn("32x/orphan.7z", message)
        self.assertTrue(self.orphan.exists())

    def test_sidecar_and_matched_files_are_not_reported(self) -> None:
        self._compare_all()
        self.assertEqual(set(self.app._removed_files), {self._removed_iid()})

    def test_keep_hides_the_row_for_the_session(self) -> None:
        self._compare_all()
        iid = self._removed_iid()
        self.app._removed_action("keep", [iid])
        self.assertFalse(self.tree_visible(iid))
        self.assertTrue(self.orphan.exists())
        # A new compare does not bring a hidden row back.
        self._compare_all()
        self.assertFalse(self.app.tree.exists(iid) and self.tree_visible(iid))

    def tree_visible(self, iid: str) -> bool:
        parent = self.app.tree.parent(iid)
        return iid in self.app.tree.get_children(parent)

    def test_move_puts_file_under_removed_folder_and_drops_the_row(self) -> None:
        self._compare_all()
        iid = self._removed_iid()
        self.app._removed_action("move", [iid])
        target = self.output / REMOVED_FOLDER / "32x" / "orphan.7z"
        self.assertTrue(target.exists())
        self.assertFalse(self.orphan.exists())
        self.assertFalse(self.app.tree.exists(iid))
        self.assertEqual(self.app._removed_files, {})

    def test_delete_removes_the_file_after_confirmation(self) -> None:
        self._compare_all()
        iid = self._removed_iid()
        self.app._removed_action("delete", [iid])
        self.assertFalse(self.orphan.exists())
        self.assertEqual(self.app._removed_files, {})

    def test_toolbar_actions_skip_rows_hidden_with_keep(self) -> None:
        self._compare_all()
        iid = self._removed_iid()
        self.app._removed_action("keep", [iid])
        self.assertEqual(self.app._visible_removed_iids(), [])
        self.app._removed_action("delete", self.app._visible_removed_iids())
        self.assertTrue(self.orphan.exists(), "a hidden file must not be deleted")

    def test_delete_is_cancelled_when_the_user_says_no(self) -> None:
        self._compare_all()
        iid = self._removed_iid()
        with mock.patch("tkinter.messagebox.askyesno", return_value=False):
            self.app._removed_action("delete", [iid])
        self.assertTrue(self.orphan.exists())
        self.assertIn(iid, self.app._removed_files)

    def test_detection_off_reports_nothing(self) -> None:
        self.app.detect_removed.set(False)
        self._compare_all_without_detection()
        self.assertEqual(self.app._removed_files, {})

    def _compare_all_without_detection(self) -> None:
        urls = list(self.app._iid_by_name.values()) or [self.kept, self.wanted]
        self.app._recompare_worker(urls, BASE, "", str(self.output), "", {}, {},
                                   False, True, False, ())
        self._drain()

    def test_report_export_writes_removed_row(self) -> None:
        self._compare_all()
        report = Path(self.tmp.name) / "report.csv"
        with mock.patch("tkinter.filedialog.asksaveasfilename", return_value=str(report)):
            self.app._export_compare_report()
        with report.open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
        removed_rows = [row for row in rows if row and row[0] == REMOVED]
        self.assertEqual(len(removed_rows), 1)
        self.assertEqual(removed_rows[0][3], str(self.orphan))
        self.assertEqual(removed_rows[0][4], "7")


if __name__ == "__main__":
    unittest.main()
