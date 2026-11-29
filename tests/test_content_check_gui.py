"""GUI side of the content check: labels, counts, Stop and the CSV report.

The worker runs for real against a local range server; the GUI thread is
driven by draining the queue, as the app's event loop would.
"""

from __future__ import annotations

import queue
import shutil
import time
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.archive_sig import SignatureCache
from rdownloader.client import RDownloaderClient
from rdownloader.content_check import (CURRENT_REPACKED_LABEL,
                                        REPACKED as REPACKED_DETAIL)
from rdownloader.localmatch import HOW_MAPPED, LocalResolution
from rdownloader.sites import SITES
from rdownloader.state import STATE_FILE, DoneRegistry, GuiSettings
from rdownloader.cache import ScanCache
from rdownloader.util import (CURRENT, NEW, UPDATE, ListingEntry, LocalStat)

from .test_archive_sig import BASE, CHANGED, REPACKED, RangeServer

try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False


class ArchiveClient:
    """Lists one archive; sizes are either fetched or already in the listing."""

    listing: list[ListingEntry] = []
    size: int | None = None
    known_size = False
    target: Path | None = None
    sized = 0
    range_calls = 0

    def __init__(self, opts) -> None:  # noqa: ANN001
        self.opts = opts
        self.start = None
        self._real = RDownloaderClient(opts)

    def site(self):  # noqa: ANN201
        return SITES[0]

    def crawl(self, url, stop_check=None, scan_workers=4, extra_starts=(),  # noqa: ANN001
              page_cache=None, fetch_sizes=None, on_progress=None):
        assert fetch_sizes is False
        if on_progress is not None:
            on_progress(1, 0)
        return list(self.listing)

    def target_path(self, url):  # noqa: ANN001
        return self.target

    def fill_sizes_batches(self, entries, stop_check=None, workers=4,  # noqa: ANN001
                           batch_size=100):
        for entry in entries:
            ArchiveClient.sized += 1
            yield {entry.url: self.size}

    def _get(self, url, **kwargs):  # noqa: ANN001, ANN003
        ArchiveClient.range_calls += 1
        return self._real._get(url, **kwargs)

    def close(self) -> None:
        self._real.close()


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class ContentCheckGuiTests(unittest.TestCase):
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
        self.app.out.delete(0, "end")
        self.app.out.insert(0, str(self.output))
        self.app._scan_base_url = "http://127.0.0.1/"
        self.app._has_auth = False
        self.local = self.output / "game.7z"
        shutil.copyfile(BASE, self.local)

    def _drain(self) -> list[str]:
        kinds: list[str] = []
        while True:
            try:
                kind, payload = self.app.q.get_nowait()
            except queue.Empty:
                break
            kinds.append(kind)
            self.app._handle_event(kind, payload)
        return kinds

    def _drain_until_idle(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                kind, payload = self.app.q.get(timeout=0.1)
            except queue.Empty:
                if not self.app._content_running and self.app.q.empty():
                    break
                continue
            self.app._handle_event(kind, payload)
        while True:
            try:
                kind, payload = self.app.q.get_nowait()
            except queue.Empty:
                break
            self.app._handle_event(kind, payload)

    def _update_row(self, url: str, local: Path) -> None:
        self.app._iid_by_name = {url.rsplit("/", 1)[-1]: url}
        self.app._file_update[url] = UPDATE
        self.app._file_local_path[url] = local
        self.app._file_remote_size[url] = None
        self.app.files = [url]

    def test_batch_flips_identical_row_and_labels_it(self) -> None:
        url = "http://127.0.0.1/dir/game.7z"
        self._update_row(url, self.local)
        self.app._apply_content_batch([(url, "identical")])
        self.assertEqual(self.app._file_update[url], CURRENT)
        self.assertIn(str(self.local), self.app._repacked_paths)
        self.assertEqual(self.app._file_content[url], "repacked")

    def test_different_row_keeps_update(self) -> None:
        url = "http://127.0.0.1/dir/game.7z"
        self._update_row(url, self.local)
        self.app._apply_content_batch([(url, "different")])
        self.assertEqual(self.app._file_update[url], UPDATE)
        self.assertEqual(self.app._repacked_paths, set())

    def test_download_updates_count_excludes_repacked(self) -> None:
        url = "http://127.0.0.1/dir/game.7z"
        self._update_row(url, self.local)
        self.app._update_download_buttons(False)
        self.assertEqual(self.app.updates_btn["text"], "Download Updates (1)")
        self.app._apply_content_batch([(url, "identical")])
        self.app._update_download_buttons(False)
        self.assertEqual(self.app.updates_btn["text"], "Download Updates")
        self.assertEqual(str(self.app.updates_btn["state"]), "disabled")

    def test_csv_rows_carry_the_repacked_label(self) -> None:
        url = "http://127.0.0.1/dir/game.7z"
        self._update_row(url, self.local)
        self.app._compare_rows = [(UPDATE, "dir/game.7z", 5, str(self.local),
                                   440, "", "")]
        self.app._apply_content_batch([(url, "identical")])
        self.assertEqual(self.app._report_rows()[0][0], CURRENT_REPACKED_LABEL)
        self.app._repacked_paths.clear()
        self.assertEqual(self.app._report_rows()[0][0], UPDATE)

    def test_stop_during_content_check_leaves_downloads_alone(self) -> None:
        self.app._content_running = True
        with mock.patch.object(self.app.controller, "request_stop") as stop:
            self.app._request_stop()
        self.assertTrue(self.app._content_cancel)
        self.assertIn("content check", self.app.status_label["text"])
        stop.assert_not_called()
        self.app._content_running = False
        self.app._content_cancel = False

    def test_worker_flips_repacked_and_keeps_changed(self) -> None:
        cases = ((REPACKED.read_bytes(), CURRENT), (CHANGED.read_bytes(), UPDATE))
        for payload, expected in cases:
            with self.subTest(expected=expected):
                with RangeServer(payload) as server:
                    url = server.url
                    self._update_row(url, self.local)
                    self.app._file_remote_size[url] = len(payload)
                    self.app._file_update[url] = UPDATE
                    self.app._maybe_start_content_check()
                    self._drain_until_idle()
                    self.assertEqual(self.app._file_update[url], expected)
                    self.assertFalse(self.app._content_running)
                    self.app._file_content.clear()
                    self.app._repacked_paths.clear()

    def test_new_rows_are_not_checked(self) -> None:
        url = "http://127.0.0.1/dir/game.7z"
        self.app._iid_by_name = {"game.7z": url}
        self.app._file_update[url] = NEW
        self.app._file_local_path[url] = self.local
        with mock.patch("rdownloader.gui.app.run_content_check") as run:
            self.app._maybe_start_content_check()
        run.assert_not_called()
        self.assertFalse(self.app._content_running)

    def test_cache_is_written_under_the_app_cache_dir(self) -> None:
        with RangeServer(REPACKED.read_bytes()) as server:
            self._update_row(server.url, self.local)
            self.app._maybe_start_content_check()
            self._drain_until_idle()
        content = list((Path(self.app.cache_dir) / "content").glob("*.json"))
        self.assertEqual(len(content), 1)
        self.assertGreater(len(SignatureCache(content[0])), 0)

    def _load_archive(self, server, payload: bytes, *, known_size: bool,
                      content: bool = True) -> str:
        ArchiveClient.listing = [ListingEntry(
            server.url, "game.7z", date(2026, 1, 1),
            "file", len(payload) if known_size else None)]
        ArchiveClient.size = len(payload)
        ArchiveClient.known_size = known_size
        ArchiveClient.target = self.local
        ArchiveClient.sized = 0
        ArchiveClient.range_calls = 0
        self.app._scan_base_url = server.url
        self.app.content_check.set(content)
        self.app.fetch_sizes.set(True)
        opts = self.app._opts()
        self.app._load_gen += 1
        with mock.patch("rdownloader.gui.RDownloaderClient", ArchiveClient):
            self.app._load_worker(server.url, False, None, opts,
                                  DoneRegistry(self.output), (), self.app._load_gen)
        return ArchiveClient.listing[0].url

    def test_fresh_size_fetch_flips_repacked_in_the_same_batch(self) -> None:
        payload = REPACKED.read_bytes()
        with RangeServer(payload) as server:
            url = self._load_archive(server, payload, known_size=False)
            kinds = self._drain()
        self.assertEqual(ArchiveClient.sized, 1)
        self.assertEqual(self.app._file_update[url], CURRENT)
        self.assertEqual(self.app._file_content[url], REPACKED_DETAIL)
        self.assertEqual(self.app.tree.set(url, "update"), CURRENT_REPACKED_LABEL)
        self.assertEqual(self.app._content_checked, {url})
        self.assertNotIn("content_batch", kinds)
        self.assertNotIn("content_progress", kinds)
        content = list((Path(self.app.cache_dir) / "content").glob("*.json"))
        self.assertEqual(len(content), 1)

    def test_fresh_size_fetch_keeps_update_for_changed_archive(self) -> None:
        payload = CHANGED.read_bytes()
        with RangeServer(payload) as server:
            url = self._load_archive(server, payload, known_size=False)
            kinds = self._drain()
        self.assertEqual(self.app._file_update[url], UPDATE)
        self.assertNotIn(url, self.app._file_content)
        self.assertEqual(self.app.tree.set(url, "update"), UPDATE)
        self.assertEqual(self.app._content_checked, {url})
        self.assertNotIn("content_batch", kinds)

    def test_cached_size_only_scan_runs_the_content_fallback(self) -> None:
        payload = REPACKED.read_bytes()
        with RangeServer(payload) as server:
            url = self._load_archive(server, payload, known_size=True)
            self.assertEqual(ArchiveClient.sized, 0)
            self._drain_until_idle()
        self.assertEqual(self.app._file_update[url], CURRENT)
        self.assertEqual(self.app._file_content[url], REPACKED_DETAIL)
        self.assertEqual(self.app.tree.set(url, "update"), CURRENT_REPACKED_LABEL)
        content = list((Path(self.app.cache_dir) / "content").glob("*.json"))
        self.assertEqual(len(content), 1)

    def test_content_check_off_skips_inline_and_fallback(self) -> None:
        payload = REPACKED.read_bytes()
        with RangeServer(payload) as server:
            url = self._load_archive(server, payload, known_size=False,
                                     content=False)
            self._drain()
        self.assertEqual(self.app._file_update[url], UPDATE)
        self.assertNotIn(url, self.app._file_content)
        self.assertEqual(self.app._content_checked, set())
        self.assertEqual(ArchiveClient.range_calls, 0)
        self.assertFalse((Path(self.app.cache_dir) / "content").exists())

    def test_stop_before_inline_check_keeps_the_update_row(self) -> None:
        payload = REPACKED.read_bytes()
        with RangeServer(payload) as server:
            self.app.stop = True
            url = self._load_archive(server, payload, known_size=False)
            self._drain()
        self.assertEqual(self.app._file_update[url], UPDATE)
        self.assertNotIn(url, self.app._file_content)
        self.assertEqual(self.app._content_checked, set())
        self.assertEqual(ArchiveClient.range_calls, 0)


if __name__ == "__main__":
    unittest.main()
