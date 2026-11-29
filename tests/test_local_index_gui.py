"""GUI flow for the main window's local index button (skipped without a display)."""

from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader import local_index
from rdownloader.state import STATE_FILE, GuiSettings
from rdownloader.util import normalize_user_path

try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False


@unittest.skipUnless(TK_AVAILABLE, "Tk display is not available")
class IndexButtonFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.folder = base / "collection"
        (self.folder / "32x").mkdir(parents=True)
        (self.folder / "32x" / "aburner.7z").write_bytes(b"x" * 3)
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.addCleanup(self.tk.destroy)
        from rdownloader.gui import App
        self.app = App(self.tk)
        self.app.settings = GuiSettings(base / STATE_FILE)
        self.app.cache_dir = base / "cache"
        self.app.compare_var.set(str(self.folder))
        if self.app._index_after is not None:
            self.tk.after_cancel(self.app._index_after)
            self.app._index_after = None
        self.logged: list[str] = []
        self.app._append = self.logged.append      # capture the log lines

        self.gate = threading.Event()
        self.calls: list[Path] = []
        real_build = local_index.build_name_index

        def gated_build(root, cache_path=None, force=False, progress=None,  # noqa: ANN001
                        cancel=None):
            self.calls.append(Path(root))
            self.gate.wait(10)
            return real_build(root, cache_path, force=force, progress=progress,
                              cancel=cancel)

        patcher = mock.patch("rdownloader.local_index.build_name_index", new=gated_build)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _drain(self, until=None) -> None:  # noqa: ANN001
        """Handle queued worker events until the worker is idle (and *until* holds)."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            while True:
                try:
                    kind, payload = self.app.q.get_nowait()
                except queue.Empty:
                    break
                self.app._handle_event(kind, payload)
            if (not self.app._index_runner.running
                    and (until is None or until())):
                return
            time.sleep(0.01)
        self.fail("index worker did not finish")

    def test_clicking_twice_or_starting_again_runs_only_one_worker(self) -> None:
        self.app.index_btn.invoke()                  # first click starts the build
        self.assertTrue(self.app._index_runner.running)
        self.assertEqual(self.app.index_btn.cget("text"), "Cancel index")

        self.assertFalse(self.app.start_local_index())   # Settings path: refused

        self.app.index_btn.invoke()                  # second click cancels, starts nothing
        self.gate.set()
        self._drain()

        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.app.index_btn.cget("text"), "Update index")
        self.assertTrue(any("Local index cancelled" in line for line in self.logged))

    def test_completed_build_logs_summary_and_caches_for_compares(self) -> None:
        self.gate.set()
        self.assertTrue(self.app.start_local_index())
        self._drain(until=lambda: self.app.index_label.cget("text").startswith("Index: 1 files"))
        self.assertEqual(self.app.index_btn.cget("text"), "Update index")
        self.assertTrue(any(line.startswith("Local index updated: 1 files in 2 folders")
                            for line in self.logged), self.logged)
        key = str(normalize_user_path(self.folder)).casefold()
        self.assertIn(key, self.app._name_index_cache)
        self.assertTrue(self.app.index_label.cget("text").startswith("Index: 1 files"))


if __name__ == "__main__":
    unittest.main()
