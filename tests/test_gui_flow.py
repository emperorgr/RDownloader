"""GUI flow tests: listing-then-sizing, download counts, selections and Settings.

These drive the real worker and event handler with a fake client, so the
order of events the GUI thread sees is the one under test.
"""

from __future__ import annotations

import os
import queue
import tkinter as tk
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.cache import ScanCache
from rdownloader.config import Options
from rdownloader.selection import ACTION_ALL, SelectionStore, selection_key
from rdownloader.sites import SITES
from rdownloader.state import STATE_FILE, DoneRegistry, GuiSettings
from rdownloader.util import CURRENT, ListingEntry, local_path_for

try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False

BASE = "https://source.invalid/Arcade/FBNeo"


class FakeClient:
    """Lists a fixed set of files with no sizes; sizes come from a table."""

    listing: list[ListingEntry] = []
    sizes: dict[str, int | None] = {}
    batch_calls: list[int] = []

    def __init__(self, opts: Options) -> None:
        self.opts = opts
        self.start = None
        self.target_dir = opts.output

    def site(self):  # noqa: ANN201
        return SITES[0]

    def crawl(self, url, stop_check=None, scan_workers=4, extra_starts=(),  # noqa: ANN001
              page_cache=None, fetch_sizes=None, on_progress=None):
        assert fetch_sizes is False, "listing must not size files inline"
        if on_progress is not None:
            on_progress(1, 0)
        return list(self.listing)

    def target_path(self, url):  # noqa: ANN001
        from rdownloader.util import local_path_for
        return self.target_dir / local_path_for(url, BASE)

    def legacy_layout_path(self, url, target):  # noqa: ANN001
        return None

    def fill_sizes_batches(self, entries, stop_check=None, workers=4,  # noqa: ANN001
                           batch_size=100):
        for start in range(0, len(entries), batch_size):
            if stop_check and stop_check():
                return
            chunk = entries[start:start + batch_size]
            FakeClient.batch_calls.append(len(chunk))
            yield {entry.url: self.sizes.get(entry.url) for entry in chunk}


class SplitBatchClient(FakeClient):
    """Yields one file per batch so a folder can be seen mid-check."""

    def fill_sizes_batches(self, entries, stop_check=None, workers=4,  # noqa: ANN001
                           batch_size=100):
        for entry in entries:
            if stop_check and stop_check():
                return
            yield {entry.url: self.sizes.get(entry.url)}


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class SizingFlowTests(unittest.TestCase):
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
        for name in ("showinfo", "showwarning", "showerror", "askyesno"):
            patcher = mock.patch(f"tkinter.messagebox.{name}", return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fake_a = BASE + "/32x/aburner.7z"
        self.fake_b = BASE + "/32x/bracers.7z"
        self.fake_c = BASE + "/root.7z"
        FakeClient.listing = [ListingEntry(self.fake_a, "aburner.7z"),
                              ListingEntry(self.fake_b, "bracers.7z"),
                              ListingEntry(self.fake_c, "root.7z", date(2026, 11, 1))]
        FakeClient.sizes = {self.fake_a: 10, self.fake_b: 30, self.fake_c: 5}
        FakeClient.batch_calls = []

    def _drain(self) -> list[str]:
        """Process queued worker events on this (the GUI) thread, in order."""
        kinds: list[str] = []
        while True:
            try:
                kind, payload = self.app.q.get_nowait()
            except queue.Empty:
                break
            kinds.append(kind)
            self.app._handle_event(kind, payload)
        return kinds

    def _run_load(self, fetch_sizes: bool = True) -> list[str]:
        self.app.fetch_sizes.set(fetch_sizes)
        opts = self.app._opts()
        opts.fetch_sizes = fetch_sizes
        registry = DoneRegistry(self.output)
        self.app._load_gen += 1
        with mock.patch("rdownloader.gui.RDownloaderClient", FakeClient):
            self.app._load_worker(BASE, False, None, opts, registry, (),
                                  self.app._load_gen)
        return self._drain()

    def test_list_is_posted_before_any_size_is_requested(self) -> None:
        kinds = self._run_load(fetch_sizes=True)
        self.assertLess(kinds.index("sizing_start"), kinds.index("files"))
        self.assertLess(kinds.index("files"), kinds.index("size_batch"))
        self.assertEqual(kinds[-1], "sizes_done")

    def test_rows_show_before_sizes_and_sizes_fill_in_afterwards(self) -> None:
        self.app.fetch_sizes.set(True)
        opts = self.app._opts()
        opts.fetch_sizes = True
        registry = DoneRegistry(self.output)
        self.app._load_gen += 1
        with mock.patch("rdownloader.gui.RDownloaderClient", FakeClient):
            self.app._load_worker(BASE, False, None, opts, registry, (),
                                  self.app._load_gen)
        # Process only the list first: sizes are still unknown there.
        while True:
            event = self.app.q.get_nowait()
            if event[0] == "files":
                break
            self.app._handle_event(*event)
        self.app._handle_event(*event)
        self.assertEqual(self.app.tree.set(self.fake_a, "size"), "…")
        self.assertTrue(self.app.tree.set(self.fake_a, "update").startswith("Pending"))
        self.assertTrue(self.app.tree.set("folder:32x", "update").startswith("Pending"))
        self.assertIn("New: \u2014", self.app.stats_label["text"])
        self.assertEqual(str(self.app.dl_new_btn["state"]), "disabled")
        self._drain()
        self.assertEqual(self.app.tree.set(self.fake_a, "size"), "10 B")
        self.assertEqual(self.app.tree.set(self.fake_a, "update"), "New")
        self.assertEqual(self.app.tree.set(self.fake_c, "update"), "New")
        self.assertIn("Sizes fetched: 3/3", self.app.status_label["text"])
        self.assertFalse(self.app._sizing)

    def test_folder_stays_pending_until_every_file_in_it_is_sized(self) -> None:
        self.app.fetch_sizes.set(True)
        opts = self.app._opts()
        opts.fetch_sizes = True
        registry = DoneRegistry(self.output)
        self.app._load_gen += 1
        with mock.patch("rdownloader.gui.RDownloaderClient", SplitBatchClient):
            self.app._load_worker(BASE, False, None, opts, registry, (),
                                  self.app._load_gen)
        while True:
            event = self.app.q.get_nowait()
            self.app._handle_event(*event)
            if event[0] == "size_batch":
                break
        # aburner is sized, but bracers in the same folder is not: the whole
        # folder (and its already-known file row) must remain Pending.
        self.assertTrue(self.app.tree.set("folder:32x", "update").startswith("Pending"))
        self.assertTrue(self.app.tree.set(self.fake_a, "update").startswith("Pending"))
        self.assertIn("New: \u2014", self.app.stats_label["text"])
        self._drain()
        self.assertEqual(self.app.tree.set("folder:32x", "update"), "2 new")
        self.assertEqual(self.app.tree.set(self.fake_a, "update"), "New")
        self.assertEqual(self.app.tree.set(self.fake_b, "update"), "New")

    def test_download_buttons_count_new_updates_and_all(self) -> None:
        self._run_load(fetch_sizes=True)
        self.assertEqual(self.app.dl_new_btn["text"], "Download New (3)")
        self.assertEqual(self.app.updates_btn["text"], "Download Updates")
        self.assertEqual(str(self.app.updates_btn["state"]), "disabled")
        self.assertEqual(self.app.dl_all_btn["text"], "Download All (3)")

    def test_stop_cancels_size_fetching(self) -> None:
        self.app._begin_sizing(3)
        self.app._request_stop()
        self.assertTrue(self.app.stop)
        self.assertIn("Stopping", self.app.status_label["text"])

    def test_sizing_blocks_downloads_with_a_message(self) -> None:
        self.app._sizing = True
        with mock.patch.object(self.app, "_start_download") as start:
            self.app.start_new()
        start.assert_not_called()
        self.app._sizing = False

    def test_stale_generation_results_are_ignored(self) -> None:
        self._run_load(fetch_sizes=False)
        self.app._begin_sizing(3)
        self.app._load_gen += 5
        self.app._handle_event("size_batch", (self.app._load_gen - 5,
                                              [(self.fake_a, "Update", None, 1, 99,
                                                "x")]))
        self.assertNotEqual(self.app.tree.set(self.fake_a, "size"), "99 B")

    def test_download_all_covers_new_and_updates_in_scope(self) -> None:
        self._run_load(fetch_sizes=True)
        self.app._file_update[self.fake_c] = "Update"
        urls = self.app._action_urls(ACTION_ALL)
        self.assertEqual(set(urls), {self.fake_a, self.fake_b, self.fake_c})
        self.app.tree.focus("folder:32x")
        self.assertEqual(set(self.app._action_urls(ACTION_ALL)), {self.fake_a, self.fake_b})

    def test_selection_is_remembered_per_site_and_output(self) -> None:
        self._run_load(fetch_sizes=True)
        self.app._set_file_selected(self.fake_a, True)
        self.app._persist_selection()
        self.app.selected = set()

        # The same scan again restores the saved ticks (only URLs still present).
        self.app._show_files([])  # clears the tree like a reload would
        self._run_load(fetch_sizes=True)
        self.assertIn(self.fake_a, self.app.selected)
        self.assertNotIn(self.fake_b, self.app.selected)

    def test_fresh_scan_without_saved_selection_is_empty(self) -> None:
        self.app._active_selection_key = selection_key("https://other.invalid/x", "out")
        self._run_load(fetch_sizes=True)
        self.assertEqual(self.app.selected, set())

    def test_switching_output_does_not_move_the_saved_ticks(self) -> None:
        self._run_load(fetch_sizes=True)
        self.app._set_file_selected(self.fake_b, True)
        self.app.out.delete(0, "end")
        self.app.out.insert(0, str(self.output / "elsewhere"))
        self.app._persist_selection()
        saved = self.app.selection_store.get(selection_key(BASE, str(self.output)))
        self.assertEqual(saved, [self.fake_b])
        self.assertEqual(self.app.selection_store.get(
            selection_key(BASE, str(self.output / "elsewhere"))), [])

    def test_name_index_is_cached_on_disk(self) -> None:
        folder = self.output / "compare"
        (folder / "32x").mkdir(parents=True)
        (folder / "32x" / "aburner.7z").write_bytes(b"x" * 10)
        self.app._name_index_for(folder, force=True)
        cache_files = list((self.app.cache_dir / "local_index").glob("*.json"))
        self.assertEqual(len(cache_files), 1)
        self.app._name_index_cache.clear()
        index = self.app._name_index_for(folder)
        self.assertIsNotNone(index.match("aburner.7z", 10))

    def test_compare_folder_is_shared_by_main_window_and_settings(self) -> None:
        self.app.compare_var.set(str(self.output))
        self.assertEqual(self.app.compare_entry.get(), str(self.output))
        self.assertEqual(self.app.compare_settings_entry.get(), str(self.output))
        self.assertEqual(self.app.settings_window.window.title(), "Settings")

    def test_compare_folder_is_persisted(self) -> None:
        self.app.compare_var.set(str(self.output))
        self.app._save_settings()
        values = self.app.settings.load_values()
        self.assertEqual(values["compare_folder"], str(self.output))

    def test_folder_compare_menu_uses_main_compare_folder(self) -> None:
        self._run_load(fetch_sizes=False)
        self.app.compare_var.set(str(self.output))
        with mock.patch.object(self.app, "recompare_all") as recompare:
            self.app._compare_folder_menu("folder:32x")
        recompare.assert_called_once()
        self.assertEqual(self.app.tree.focus(), "folder:32x")

    def test_right_click_folder_ticks_its_subtree(self) -> None:
        self._run_load(fetch_sizes=False)
        event = mock.Mock(x=1, y=1, x_root=1, y_root=1)
        with mock.patch.object(self.app.tree, "identify_row", return_value="folder:32x"), \
                mock.patch("tkinter.Menu.tk_popup"), mock.patch("tkinter.Menu.grab_release"):
            self.app._show_tree_menu(event)
        self.assertIn(self.fake_a, self.app.selected)
        self.assertIn(self.fake_b, self.app.selected)

    def test_persisted_selection_survives_a_new_app_instance(self) -> None:
        self._run_load(fetch_sizes=False)
        self.app._set_file_selected(self.fake_c, True)
        self.app._persist_selection()
        store = SelectionStore(self.app.selection_store.path)
        self.assertEqual(store.get(selection_key(BASE, str(self.output))), [self.fake_c])

    def test_without_size_fetch_missing_files_are_new_and_counted(self) -> None:
        self._run_load(fetch_sizes=False)
        self.assertEqual(len(self.app._action_urls(ACTION_ALL)), 3)
        self.assertEqual(self.app.dl_new_btn["text"], "Download New (3)")


if __name__ == "__main__":
    unittest.main()


class InterruptedSizingClient(FakeClient):
    """Stops sizing after the first file: as if Stop was pressed mid-fetch."""

    def fill_sizes_batches(self, entries, stop_check=None, workers=4,  # noqa: ANN001
                           batch_size=100):
        yield from super().fill_sizes_batches(entries[:1], stop_check, workers, 1)


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class CachedSizesAndSelectionTests(unittest.TestCase):
    """Sizes kept in the scan cache, and the remembered selection after a load."""

    setUp = SizingFlowTests.setUp
    _drain = SizingFlowTests._drain

    def _load(self, use_cache: bool, client_cls=FakeClient) -> list[str]:  # noqa: ANN001
        self.app.fetch_sizes.set(True)
        opts = self.app._opts()
        opts.fetch_sizes = True
        registry = DoneRegistry(self.output)
        self.app._load_gen += 1
        with mock.patch("rdownloader.gui.RDownloaderClient", client_cls):
            self.app._load_worker(BASE, use_cache, None, opts, registry, (),
                                  self.app._load_gen)
        return self._drain()

    def _make_current(self, url: str, size: int, when: datetime) -> None:
        """Put a local copy of *url* that matches the listing exactly."""
        target = self.output / local_path_for(url, BASE)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"x" * size)
        stamp = when.timestamp()
        os.utime(target, (stamp, stamp))

    def test_second_load_uses_cached_sizes_and_fetches_none(self) -> None:
        self._load(use_cache=False)
        FakeClient.batch_calls = []
        kinds = self._load(use_cache=True)
        self.assertEqual(FakeClient.batch_calls, [])
        self.assertNotIn("sizing_start", kinds)
        self.assertEqual(self.app.tree.set(self.fake_a, "size"), "10 B")

    def test_fresh_scan_keeps_sizes_and_refetches_only_changed_dates(self) -> None:
        self._load(use_cache=False)
        FakeClient.listing = [FakeClient.listing[0], FakeClient.listing[1],
                              ListingEntry(self.fake_c, "root.7z", date(2026, 11, 5))]
        FakeClient.batch_calls = []
        self._load(use_cache=False)  # a fresh crawl, not the cached list
        self.assertEqual(FakeClient.batch_calls, [1])  # only root.7z (date changed)
        self.assertEqual(self.app.tree.set(self.fake_a, "size"), "10 B")

    def test_sizes_fetched_before_stop_survive_in_the_cache(self) -> None:
        self._load(use_cache=False, client_cls=InterruptedSizingClient)
        FakeClient.batch_calls = []
        self._load(use_cache=True)
        self.assertEqual(FakeClient.batch_calls, [2])  # the two files never sized
        self.assertEqual(self.app.tree.set(self.fake_b, "size"), "30 B")

    def test_status_line_names_cached_sizes_when_part_is_cached(self) -> None:
        self.app._begin_sizing(10, 4)
        self.assertEqual(self.app.status_label["text"],
                         "Sizes: using cached sizes for 4 files, fetching 0/10")
        self.app._on_size_progress(3, 10)
        self.assertEqual(self.app.status_label["text"],
                         "Sizes: using cached sizes for 4 files, fetching 3/10")
        self.app._size_cached = 0

    def test_combined_size_and_content_progress_text(self) -> None:
        self.app._begin_sizing(10, 4, True)
        self.assertEqual(self.app.status_label["text"],
                         "Checking sizes & contents: 0/10 (4 sizes from cache)")
        self.app._on_size_progress(3, 10)
        self.assertEqual(self.app.status_label["text"],
                         "Checking sizes & contents: 3/10 (4 sizes from cache)")
        self.app._size_cached = 0
        self.app._size_combines_content = False

    def test_restore_ticks_only_new_or_updated_and_prunes_saved_file(self) -> None:
        FakeClient.listing[1] = ListingEntry(self.fake_b, "bracers.7z", date(2026, 11, 2))
        self._make_current(self.fake_b, 30, datetime(2026, 11, 2, 12, 0))
        self.app.selection_store.set(self.app._active_selection_key,
                                     {self.fake_a, self.fake_b, self.fake_c})
        self._load(use_cache=False)
        self.assertEqual(self.app._file_update[self.fake_b], CURRENT)
        self.assertEqual(self.app.tree.set(self.fake_b, "local"), "same path")
        self.assertEqual(self.app.tree.set(self.fake_b, "local_size"), "30 B")
        self.assertEqual(self.app.selected, {self.fake_a, self.fake_c})
        self.assertEqual(self.app.selection_store.get(self.app._active_selection_key),
                         sorted({self.fake_a, self.fake_c}))
        self.assertEqual(self.app._downloadable_selected(), [self.fake_a, self.fake_c])

    def test_hand_tick_on_current_file_is_counted_and_downloaded(self) -> None:
        FakeClient.listing[1] = ListingEntry(self.fake_b, "bracers.7z", date(2026, 11, 2))
        self._make_current(self.fake_b, 30, datetime(2026, 11, 2, 12, 0))
        self._load(use_cache=False)
        self.assertNotIn(self.fake_b, self.app._downloadable_selected())
        self.app._set_file_selected(self.fake_b, True)
        self.assertEqual(self.app._downloadable_selected(), [self.fake_b])
        self.app._set_file_selected(self.fake_b, False)
        self.assertEqual(self.app._downloadable_selected(), [])

