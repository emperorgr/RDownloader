"""GUI throughput regression: a huge content-check batch must not freeze Tk.

The scenario mirrors the reported LoLRoms FBNeo case: ~18,000 rows grouped in
20 folders, 17,000 archive candidates. The worker's events are pushed through
the same ``_poll`` drain loop the real app uses. The drain loop must be
time-boxed and the per-event work must be O(batch), not O(total rows).
"""

from __future__ import annotations

import queue
import time
import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.cache import ScanCache
from rdownloader.content_check import CheckTotals
from rdownloader.gui.common import (DisplayFile, EV_CONTENT_BATCH,
                                     EV_CONTENT_DONE, EV_CONTENT_PROGRESS)
from rdownloader.state import STATE_FILE, GuiSettings
from rdownloader.util import CURRENT, UPDATE

try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False

FOLDERS = 20
PER_FOLDER = 900
TOTAL = FOLDERS * PER_FOLDER
CANDIDATES = 17_000
BATCH = 20


@unittest.skipUnless(TK_AVAILABLE, "Tk display is not available")
class ContentCheckThroughputTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.addCleanup(self.tk.destroy)
        from rdownloader.gui import App

        self.app = App(self.tk)
        if self.app._index_after is not None:
            try:
                self.tk.after_cancel(self.app._index_after)
            except tk.TclError:
                pass
            self.app._index_after = None
        self.app.settings = GuiSettings(base / STATE_FILE)
        self.app.queue_path = base / "queue.json"
        self.app.cache_dir = base / "cache"
        self.app.cache = ScanCache(base / "scans")
        self.app.content_check.set(True)
        self.local = base / "local" / "game.7z"
        self.local.parent.mkdir(parents=True)
        self.local.write_bytes(b"x")

    def _rows(self) -> list[DisplayFile]:
        rows: list[DisplayFile] = []
        for folder in range(FOLDERS):
            name = f"folder{folder:02d}"
            for index in range(PER_FOLDER):
                position = folder * PER_FOLDER + index
                candidate = position < CANDIDATES
                remote = 200 + index
                local = 100 + index
                rows.append(DisplayFile(
                    f"https://source.invalid/{name}/game{index:05d}.7z",
                    "Skipped (done)", date(2026, 1, 1), None,
                    UPDATE if candidate else CURRENT,
                    remote_size=remote,
                    local_size=local if candidate else remote,
                    local_path=self.local,
                    local_note="same path"))
        return rows

    def test_17000_content_results_are_drained_without_a_long_chunk(self) -> None:
        rows = self._rows()
        self.app._show_files(rows)
        urls = [row.url for row in rows[:CANDIDATES]]
        self.assertEqual(len(urls), CANDIDATES)
        self.assertEqual(len(self.app._file_pending), CANDIDATES)

        generation = self.app._load_gen
        for start in range(0, len(urls), BATCH):
            chunk = urls[start:start + BATCH]
            done = min(start + BATCH, len(urls))
            self.app.q.put((EV_CONTENT_BATCH, (generation,
                                               [(url, "identical") for url in chunk])))
            self.app.q.put((EV_CONTENT_PROGRESS,
                            (generation, done, len(urls), done)))

        chunks: list[float] = []
        deadline = time.monotonic() + 20
        while not self.app.q.empty():
            self.assertLess(time.monotonic(), deadline, "event drain did not finish")
            started = time.perf_counter()
            self.app._poll()
            chunks.append(time.perf_counter() - started)

        self.assertTrue(chunks)
        self.assertLess(max(chunks), 0.2,
                        f"a single main-thread chunk took {max(chunks):.3f}s")
        self.assertLess(sum(chunks), 3.0,
                        f"draining all events took {sum(chunks):.3f}s")
        self.assertEqual(self.app.status_label["text"],
                         "Checking contents: 17,000/17,000 \u00b7 17,000 repacked")

        self.app.q.put((EV_CONTENT_DONE, (generation, CheckTotals(
            compared=CANDIDATES, identical=CANDIDATES), None, False)))
        while not self.app.q.empty():
            self.app._poll()

        self.assertEqual(self.app._file_pending, set())
        self.assertEqual(self.app._folder_pending, {})
        self.assertEqual(self.app.remote_stats["current"], TOTAL)
        self.assertEqual(self.app.remote_stats["update"], 0)
        self.assertEqual(self.app.remote_stats["new"], 0)
        for folder in range(FOLDERS):
            key = f"folder:folder{folder:02d}"
            self.assertEqual(self.app._folder_current.get(key), PER_FOLDER)
            self.assertFalse(self.app._folder_updates.get(key))
            self.assertFalse(self.app._folder_new.get(key))
            self.assertEqual(self.app.tree.set(key, "update"), "None")
            self.assertEqual(self.app.tree.set(key, "status"),
                             f"{PER_FOLDER:,}/{PER_FOLDER:,} done")

    def test_no_worker_thread_touches_tk(self) -> None:
        """The content worker only queues events; Tk calls stay on the main thread."""
        import rdownloader.content_check as cc
        from unittest import mock

        seen: list[str] = []
        real_compare = cc.compare_pair

        def fake_compare(*args, **kwargs):  # noqa: ANN002, ANN003
            seen.append("worker")
            return cc.IDENTICAL

        rows = self._rows()[:BATCH]
        self.app._show_files(rows)
        urls = [row.url for row in rows]
        candidates = [cc.Candidate(url, 10, None, self.local) for url in urls]
        with mock.patch.object(cc, "compare_pair", new=fake_compare):
            with mock.patch.object(self.app, "_display_file_status",
                                   wraps=self.app._display_file_status) as display:
                cc.run_content_check(None, _NoCache(), candidates,
                                     on_outcomes=lambda batch: self.app.q.put(
                                         (EV_CONTENT_BATCH,
                                          (self.app._load_gen, batch))))
                self.assertEqual(seen, ["worker"] * len(urls))
                # The worker itself never called a GUI handler; only the queued
                # event does when the main thread drains it.
                display.assert_not_called()
                while not self.app.q.empty():
                    self.app._poll()
                self.assertTrue(display.called)


class _NoCache:
    def flush(self) -> None:
        pass


if __name__ == "__main__":
    unittest.main()
