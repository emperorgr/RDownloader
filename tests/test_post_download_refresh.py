"""Post-download verification, post-run refresh and quick index refresh tests."""

from __future__ import annotations

import os
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader import local_index
from rdownloader.client import RDownloaderClient
from rdownloader.config import Options
from rdownloader.local_index import build_name_index, load_cache
from rdownloader.post_run import RunFile, refresh_run_files
from rdownloader.util import CURRENT, NEW, UPDATE, LocalStat, NameIndex, human_bytes
from tests.fake_server import FakeServer

PAYLOAD = b"abcdefghij" * 500  # 5000 bytes


def _client(output: Path) -> RDownloaderClient:
    return RDownloaderClient(Options(output=output, workers=1, live_bar=False,
                                     quiet=True, timeout=10))


class DownloadVerificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "out"
        self.out.mkdir()

    def test_same_size_local_file_is_skipped_not_downloaded(self) -> None:
        with FakeServer(PAYLOAD) as server:
            url = server.url + "game.7z"
            target = self.out / "game.7z"
            target.write_bytes(PAYLOAD)
            client = _client(self.out)
            client.start = server.url
            result = client.download_file(url, known_size=len(PAYLOAD))
        self.assertEqual(result.status, "skipped")
        self.assertEqual(target.read_bytes(), PAYLOAD)

    def test_short_transfer_is_not_reported_ok(self) -> None:
        # The listing promised more bytes than the server sends and no
        # Content-Length is available, so only the listed size can catch it.
        with FakeServer(PAYLOAD) as server, \
                mock.patch("rdownloader.client._sleep"), \
                mock.patch.object(RDownloaderClient, "_total_size",
                                  staticmethod(lambda response, start: None)):
            url = server.url + "game.7z"
            client = _client(self.out)
            client.start = server.url
            with self.assertRaises(RuntimeError):
                client.download_file(url, known_size=len(PAYLOAD) + 100)
        self.assertFalse((self.out / "game.7z").exists())


class PostRunRefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        for folder in ("a", "b", "c"):
            (self.root / folder).mkdir(parents=True)
            (self.root / folder / "keep.7z").write_bytes(b"k" * 10)
        self.cache = Path(self.tmp.name) / "cache" / "index.json"
        build_name_index(self.root, self.cache)

    def _write(self, rel: str, size: int) -> Path:
        path = self.root / rel
        path.write_bytes(b"x" * size)
        return path

    def test_downloaded_file_becomes_current_with_its_local_size(self) -> None:
        target = self._write("a/x.7z", 300)
        files = [RunFile("u/a/x.7z", target, 300, date(2026, 1, 1), NEW, True)]
        result = refresh_run_files(files, compare_root=self.root, cache_path=self.cache)
        row = result.rows["u/a/x.7z"]
        self.assertEqual(row.status, CURRENT)
        self.assertEqual(row.local_size, 300)
        self.assertFalse(row.incomplete)

    def test_reported_ok_but_short_on_disk_is_incomplete_and_stays_update(self) -> None:
        target = self._write("b/y.7z", 120)
        files = [RunFile("u/b/y.7z", target, 500, None, UPDATE, True)]
        result = refresh_run_files(files, compare_root=self.root, cache_path=self.cache)
        row = result.rows["u/b/y.7z"]
        self.assertTrue(row.incomplete)
        self.assertEqual(row.status, UPDATE)
        self.assertIn("120", row.reason)

    def test_reported_ok_but_missing_is_incomplete_new(self) -> None:
        target = self.root / "b" / "gone.7z"
        files = [RunFile("u/b/gone.7z", target, 500, None, NEW, True)]
        result = refresh_run_files(files, compare_root=self.root, cache_path=self.cache)
        row = result.rows["u/b/gone.7z"]
        self.assertTrue(row.incomplete)
        self.assertEqual(row.status, NEW)

    def test_failed_file_keeps_its_old_local_state(self) -> None:
        target = self._write("c/z.7z", 40)
        files = [RunFile("u/c/z.7z", target, 90, None, UPDATE, False)]
        result = refresh_run_files(files, compare_root=self.root, cache_path=self.cache)
        row = result.rows["u/c/z.7z"]
        self.assertFalse(row.incomplete)
        self.assertEqual(row.status, UPDATE)
        self.assertEqual(row.local_size, 40)

    def test_quick_refresh_lists_only_affected_folders_and_updates_cache(self) -> None:
        target = self._write("a/x.7z", 300)
        before = load_cache(self.cache, self.root)
        assert before is not None
        real_scandir = os.scandir
        listed: list[str] = []

        def counting(path):  # noqa: ANN001
            listed.append(os.path.basename(os.fspath(path)))
            return real_scandir(path)

        files = [RunFile("u/a/x.7z", target, 300, None, NEW, True)]
        with mock.patch.object(local_index.os, "scandir", side_effect=counting):
            result = refresh_run_files(files, compare_root=self.root,
                                       cache_path=self.cache)

        self.assertEqual(listed, ["a"])
        self.assertEqual(set(result.listings), {self.root / "a"})
        after = load_cache(self.cache, self.root)
        assert after is not None
        self.assertEqual(after["a"]["files"]["x.7z"][0], 300)
        self.assertEqual(after["c"], before["c"])

    def test_name_index_takes_fresh_sizes_for_refreshed_folders(self) -> None:
        index, _ = build_name_index(self.root, self.cache)
        self.assertIsNone(index.match("x.7z", 300))
        target = self._write("a/x.7z", 300)
        files = [RunFile("u/a/x.7z", target, 300, None, NEW, True)]
        result = refresh_run_files(files, compare_root=self.root, cache_path=self.cache)
        index.replace_directories(result.listings)
        found = index.match("x.7z", 300)
        self.assertIsNotNone(found)
        self.assertEqual(found.path.parent, self.root / "a")
        # Folders that were not refreshed keep all their entries.
        self.assertEqual(len(index.candidates("keep.7z")), 3)

    def test_replace_directories_leaves_other_folders_alone(self) -> None:
        index = NameIndex()
        index.add_file(self.root / "c" / "keep.7z", LocalStat(10, 1.0))
        index.replace_directories({self.root / "a": {"x.7z": LocalStat(5, 2.0)}})
        self.assertIsNotNone(index.match("keep.7z", 10))
        self.assertIsNotNone(index.match("x.7z", 5))


class PostRunGuiTests(unittest.TestCase):
    """Headless checks of how the GUI applies a refresh result."""

    def setUp(self) -> None:
        try:
            probe = tk.Tk()
            probe.destroy()
        except Exception:  # noqa: BLE001 - no display
            self.skipTest("Tk is not available")
        from rdownloader.gui import App, DisplayFile  # noqa: WPS433 - local import
        from rdownloader.post_run import RefreshResult, RunRow
        from rdownloader.state import STATE_FILE, GuiSettings
        from rdownloader.selection import SelectionStore

        self.DisplayFile = DisplayFile
        self.RefreshResult = RefreshResult
        self.RunRow = RunRow
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.app = App(self.root)
        self.app.settings = GuiSettings(Path(self.tmp.name) / STATE_FILE)
        self.app.queue_path = Path(self.tmp.name) / "queue.json"
        self.app.cache_dir = Path(self.tmp.name) / "cache"
        self.app.log_path = Path(self.tmp.name) / "rdownloader.log"
        self.app.selection_store = SelectionStore(Path(self.tmp.name) / "selection.json")
        self.base = "https://source.invalid/Arcade/FBNeo"
        self.app._scan_base_url = self.base
        self.good = self.base + "/32x/good.7z"
        self.bad = self.base + "/32x/bad.7z"
        self.app.files = [self.good, self.bad]
        self.app.selected = set(self.app.files)
        self.app._file_remote_size[self.good] = 1000
        self.app._file_remote_size[self.bad] = 2000
        self.app._show_files([
            DisplayFile(self.good, "Pending", date(2026, 1, 1), date(2025, 1, 1), "Update"),
            DisplayFile(self.bad, "Pending", date(2026, 1, 1), date(2025, 1, 1), "Update"),
        ])
        self.app.only_changes.set(True)
        self.app._apply_change_filter(force=True)
        self.root.update_idletasks()

    def test_refreshed_rows_show_disk_state_and_drop_out_under_only_changes(self) -> None:
        app = self.app
        app._mark_complete(self.good, "good.7z", "downloaded", 1000)
        self.assertEqual(app.tree.set(self.good, "size"), human_bytes(1000))
        result = self.RefreshResult(rows={
            self.good: self.RunRow(self.good, CURRENT, Path("/x/good.7z"), 1000,
                                   date(2026, 1, 1)),
            self.bad: self.RunRow(self.bad, UPDATE, Path("/x/bad.7z"), 500,
                                  date(2025, 1, 1), incomplete=True,
                                  reason="500 bytes on disk, expected 2,000"),
        })
        app._apply_post_run(result)
        self.root.update_idletasks()

        self.assertEqual(app._file_update[self.good], CURRENT)
        self.assertEqual(app._file_local_size[self.good], 1000)
        self.assertEqual(app.tree.parent(self.good), "")  # hidden under Only changes
        self.assertIn(self.bad, app.failed_urls)
        self.assertEqual(app.tree.set(self.bad, "status"), "✗ Incomplete")
        self.assertTrue(app.tree.exists(self.bad))
        self.assertNotEqual(app.tree.parent(self.bad), "")

    def test_skipped_existing_is_labelled_as_skipped_not_downloaded(self) -> None:
        self.app._mark_complete(self.good, "good.7z", "skipped", 0)
        self.assertNotIn("Downloaded", self.app.tree.set(self.good, "status"))


if __name__ == "__main__":
    unittest.main()
