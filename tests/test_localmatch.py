"""Shared local-file resolver: regression tests for the folder-scope Update bug.

The real case: the collection root holds ``coleco\\1942sgm.7z`` (29,618 bytes)
while the server reports 29,521 bytes. That is an Update. The folder-scoped
compare used to look at ``<root>\\1942sgm.7z``, found nothing, and then
rejected the name-index candidate because its size differed, so it said New.
"""

from __future__ import annotations

import queue
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.localmatch import (HOW_BY_NAME, HOW_MAPPED, HOW_STRIPPED,
                                    resolve_local_file, summarize)
from rdownloader.removed import find_removed
from rdownloader.util import (CURRENT, NEW, UPDATE, LocalFileIndex, NameIndex,
                              compare_stat)

BASE = "https://lolroms.com/Arcade/FBNeo"
REMOTE_SIZE = 29521
LOCAL_SIZE = 29618


class ResolverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "FBNeo"
        self.root.mkdir()

    def _write(self, relative: str, size: int) -> Path:
        path = self.root.joinpath(*relative.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def _resolve(self, url: str, size: int | None, *, root: Path | None = None,
                 scope: str | None = None):
        compare_root = root or self.root
        return resolve_local_file(
            url, BASE, compare_root, size, index=LocalFileIndex(),
            name_index=NameIndex.build(compare_root), scope_prefix=scope)

    def _status(self, resolution, size: int | None) -> str:
        return compare_stat(None, size, resolution.stat)[0]

    def test_whole_scan_real_case_is_update(self) -> None:
        self._write("coleco/1942sgm.7z", LOCAL_SIZE)
        url = BASE + "/coleco/1942sgm.7z"
        res = self._resolve(url, REMOTE_SIZE)
        self.assertEqual(res.how, HOW_MAPPED)
        self.assertEqual(self._status(res, REMOTE_SIZE), UPDATE)

    def test_folder_scoped_compare_from_collection_root_is_update(self) -> None:
        self._write("coleco/1942sgm.7z", LOCAL_SIZE)
        url = BASE + "/coleco/1942sgm.7z"
        res = self._resolve(url, REMOTE_SIZE, scope="coleco")
        self.assertEqual(res.how, HOW_MAPPED)
        self.assertEqual(self._status(res, REMOTE_SIZE), UPDATE)
        self.assertNotEqual(self._status(res, REMOTE_SIZE), NEW)

    def test_folder_scoped_compare_when_root_is_the_folder_itself(self) -> None:
        folder = self.root / "coleco"
        folder.mkdir()
        (folder / "1942sgm.7z").write_bytes(b"x" * LOCAL_SIZE)
        url = BASE + "/coleco/1942sgm.7z"
        res = self._resolve(url, REMOTE_SIZE, root=folder, scope="coleco")
        self.assertEqual(res.how, HOW_STRIPPED)
        self.assertEqual(self._status(res, REMOTE_SIZE), UPDATE)
        equal = self._resolve(url, LOCAL_SIZE, root=folder, scope="coleco")
        self.assertEqual(self._status(equal, LOCAL_SIZE), CURRENT)

    def test_equal_size_is_current(self) -> None:
        self._write("coleco/1942sgm.7z", REMOTE_SIZE)
        url = BASE + "/coleco/1942sgm.7z"
        res = self._resolve(url, REMOTE_SIZE, scope="coleco")
        self.assertEqual(self._status(res, REMOTE_SIZE), CURRENT)

    def test_missing_file_is_new(self) -> None:
        self._write("arcade/other.7z", 5)
        url = BASE + "/coleco/1942sgm.7z"
        res = self._resolve(url, REMOTE_SIZE, scope="coleco")
        self.assertIsNone(res.path)
        self.assertFalse(res.ambiguous)
        self.assertEqual(self._status(res, REMOTE_SIZE), NEW)

    def test_same_name_in_two_folders_with_no_size_match_is_ambiguous_new(self) -> None:
        self._write("32x/aburner.7z", 10)
        self._write("arcade/aburner.7z", 20)
        url = BASE + "/coleco/aburner.7z"
        res = self._resolve(url, 99)
        self.assertTrue(res.ambiguous)
        self.assertIsNone(res.path)
        self.assertEqual(self._status(res, 99), NEW)
        self.assertEqual(len(res.candidates), 2)

    def test_same_name_prefers_the_remote_folder_name(self) -> None:
        # No file at the mapped path; two same-name files elsewhere, neither
        # the right size. The one under a folder called "coleco" wins.
        wanted = self._write("old/coleco/1942sgm.7z", LOCAL_SIZE)
        self._write("arcade/1942sgm.7z", LOCAL_SIZE + 5)
        url = BASE + "/coleco/1942sgm.7z"
        res = self._resolve(url, REMOTE_SIZE)
        self.assertEqual(res.how, HOW_BY_NAME)
        self.assertEqual(res.path, wanted)
        self.assertEqual(self._status(res, REMOTE_SIZE), UPDATE)

    def test_size_equal_candidate_elsewhere_is_preferred(self) -> None:
        self._write("coleco/game.7z", 11)  # wrong size, wrong place for the match
        arcade = self._write("arcade/game.7z", 42)
        url = BASE + "/misc/game.7z"
        res = self._resolve(url, 42)
        self.assertEqual(res.how, HOW_BY_NAME)
        self.assertEqual(res.path, arcade)
        self.assertEqual(self._status(res, 42), CURRENT)

    def test_single_same_name_file_with_other_size_is_update_not_new(self) -> None:
        self._write("32x/aburner.7z", 10)
        url = BASE + "/coleco/aburner.7z"
        res = self._resolve(url, 99)
        self.assertEqual(res.how, HOW_BY_NAME)
        self.assertEqual(self._status(res, 99), UPDATE)

    def test_removed_detection_keeps_matched_and_ambiguous_files(self) -> None:
        self._write("coleco/1942sgm.7z", LOCAL_SIZE)
        self._write("32x/aburner.7z", 10)
        self._write("arcade/aburner.7z", 20)
        orphan = self._write("coleco/orphan.7z", 3)
        keep = []
        for url, size in ((BASE + "/coleco/1942sgm.7z", REMOTE_SIZE),
                          (BASE + "/coleco/aburner.7z", 99)):
            res = self._resolve(url, size, scope="coleco")
            if res.path is not None:
                keep.append(res.path)
            keep.extend(res.candidates)
        removed = find_removed(self.root, [self.root / "coleco"], keep)
        names = [item.path.name for item in removed]
        self.assertEqual(names, ["orphan.7z"])
        self.assertIn(orphan, [item.path for item in removed])

    def test_summary_counts_each_outcome(self) -> None:
        self._write("coleco/a.7z", 1)
        self._write("x/b.7z", 2)
        self._write("y/b.7z", 3)
        rows = [
            self._resolve(BASE + "/coleco/a.7z", 1, scope="coleco"),
            self._resolve(BASE + "/coleco/b.7z", 9),
            self._resolve(BASE + "/coleco/zzz.7z", 9),
        ]
        self.assertEqual(
            summarize(rows).line(),
            "Matched: 1 at mapped path, 0 by name in other folders, "
            "1 ambiguous, 1 not found")

    def test_602_file_folder_all_update_or_current_never_new(self) -> None:
        remote = []
        for number in range(602):
            name = f"game{number:03}.7z"
            size = REMOTE_SIZE + number
            local_size = size if number % 2 else size + 7
            self._write(f"coleco/{name}", local_size)
            remote.append((BASE + f"/coleco/{name}", size))
        index = LocalFileIndex()
        name_index = NameIndex.build(self.root)
        statuses = []
        for url, size in remote:
            res = resolve_local_file(url, BASE, self.root, size, index=index,
                                     name_index=name_index, scope_prefix="coleco")
            statuses.append(self._status(res, size))
        self.assertEqual(statuses.count(NEW), 0)
        self.assertEqual(statuses.count(UPDATE), 301)
        self.assertEqual(statuses.count(CURRENT), 301)


def _drain_compare(app) -> dict:  # noqa: ANN001
    """Run the queued events and return the EV_COMPARE payload."""
    from rdownloader.gui.common import EV_COMPARE
    while True:
        try:
            kind, payload = app.q.get_nowait()
        except queue.Empty:
            break
        if kind == EV_COMPARE:
            return payload
    raise AssertionError("no comparison result was queued")


def _statuses(payload: dict) -> dict[str, str]:
    return {row[0]: row[1] for row in payload["results"]}


try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class EntryPointConsistencyTests(unittest.TestCase):
    """The whole-scan, folder-scoped and folder-worker paths agree."""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "FBNeo"
        self.root.mkdir()
        self.coleco = self.root / "coleco"
        self.coleco.mkdir()
        (self.coleco / "1942sgm.7z").write_bytes(b"x" * LOCAL_SIZE)
        (self.root / "arcade").mkdir()
        self.url = BASE + "/coleco/1942sgm.7z"
        self.sizes = {self.url: REMOTE_SIZE}
        self.dates = {self.url: None}

        self.tk = tk.Tk()
        self.tk.withdraw()
        self.addCleanup(self.tk.destroy)
        from rdownloader.gui import App
        from rdownloader.state import GuiSettings, STATE_FILE
        from rdownloader.cache import ScanCache
        from rdownloader.selection import SelectionStore
        self.app = App(self.tk)
        self.app.settings = GuiSettings(Path(self.tmp.name) / STATE_FILE)
        self.app.cache = ScanCache(Path(self.tmp.name) / "scans")
        self.app.selection_store = SelectionStore(Path(self.tmp.name) / "sel.json")
        self.app._scan_base_url = BASE
        self.app.out.delete(0, "end")
        self.app.out.insert(0, str(self.root))
        for name in ("showinfo", "showwarning", "showerror"):
            patcher = mock.patch(f"tkinter.messagebox.{name}", return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _whole(self) -> dict[str, str]:
        self.app._recompare_worker([self.url], BASE, str(self.root), str(self.root),
                                   "", self.dates, self.sizes, False, True, False, ())
        return _statuses(_drain_compare(self.app))

    def _folder_scoped(self) -> dict[str, str]:
        self.app._recompare_worker([self.url], BASE, str(self.root), str(self.root),
                                   "coleco", self.dates, self.sizes, False, True,
                                   False, ())
        return _statuses(_drain_compare(self.app))

    def _folder_worker(self) -> dict[str, str]:
        self.app._compare_folder_worker(str(self.root), [self.url], "coleco", BASE,
                                        self.dates, self.sizes, self.app._opts())
        return _statuses(_drain_compare(self.app))

    def test_all_three_entry_points_return_the_same_status(self) -> None:
        whole = self._whole()
        scoped = self._folder_scoped()
        worker = self._folder_worker()
        self.assertEqual(whole, {self.url: UPDATE})
        self.assertEqual(scoped, whole)
        self.assertEqual(worker, whole)


if __name__ == "__main__":
    unittest.main()
