"""Download-target regression: the URL base folder is never re-created.

The reported bug had Output = .../FBNeo 1.0.0.03 with a2600, coleco, ... right
under it, but downloads went to Output/FBNeo/a2600/... and were duplicated.
"""

from __future__ import annotations

import tkinter as tk
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.parse import urlparse

from rdownloader.cache import ScanCache
from rdownloader.client import RDownloaderClient
from rdownloader.config import Options
from rdownloader.gui.common import DisplayFile
from rdownloader.state import STATE_FILE, GuiSettings
from rdownloader.util import (CURRENT, NEW, UPDATE, download_target,
                              local_path_for)
from tests.fake_server import FakeServer

try:
    _probe = tk.Tk()
    _probe.destroy()
    TK_AVAILABLE = True
except Exception:  # noqa: BLE001
    TK_AVAILABLE = False

OUTPUT_BASE = "https://lolroms.com/Arcade/FBNeo"


class PathRuleTests(unittest.TestCase):
    def test_base_folder_is_not_part_of_the_relative_path(self) -> None:
        self.assertEqual(local_path_for(OUTPUT_BASE + "/a2600/game.7z", OUTPUT_BASE),
                         Path("a2600", "game.7z"))
        self.assertEqual(local_path_for(OUTPUT_BASE + "/root.7z", OUTPUT_BASE),
                         Path("root.7z"))

    def test_retroroms_strip_root_still_applies(self) -> None:
        root = "https://bda.retroroms.info/"
        self.assertEqual(
            local_path_for("https://bda.retroroms.info/downloads/raine/game.7z", root),
            Path("raine", "game.7z"))

    def test_nested_base_override_is_corrected(self) -> None:
        out = Path("D:/Output")
        url = OUTPUT_BASE + "/a2600/game.7z"
        target, warning = download_target(
            out, url, OUTPUT_BASE,
            target_override=out / "FBNeo" / "a2600" / "game.7z")
        self.assertEqual(target, out / "a2600" / "game.7z")
        self.assertIsNotNone(warning)

    def test_matched_update_is_preferred(self) -> None:
        out = Path("D:/Output")
        url = OUTPUT_BASE + "/a2600/game.7z"
        matched = out / "a2600" / "game.7z"
        target, warning = download_target(
            out, url, OUTPUT_BASE,
            target_override=out / "FBNeo" / "a2600" / "game.7z",
            matched_path=matched, prefer_matched=True)
        self.assertEqual(target, matched)
        self.assertIsNone(warning)


class ClientTargetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.out = TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.output = Path(self.out.name)
        (self.output / "a2600").mkdir()
        (self.output / "coleco").mkdir()

    def _client(self, base: str, logs: list[str] | None = None) -> RDownloaderClient:
        client = RDownloaderClient(Options(
            output=self.output, workers=1, live_bar=False, quiet=True,
            timeout=10, log_cb=logs.append if logs is not None else None))
        client.start = base
        return client

    def test_download_writes_below_output_not_nested_base(self) -> None:
        with FakeServer(b"a" * 32) as server:
            base = server.url + "Arcade/FBNeo/"
            target = self._client(base).download_file(base + "a2600/game.7z")
            self.assertEqual(target.status, "downloaded")
            self.assertEqual((self.output / "a2600" / "game.7z").read_bytes(),
                             b"a" * 32)
            self.assertFalse((self.output / "FBNeo").exists())

    def test_nested_override_is_corrected_with_a_warning(self) -> None:
        logs: list[str] = []
        with FakeServer(b"b" * 16) as server:
            base = server.url + "Arcade/FBNeo/"
            nested = self.output / "FBNeo" / "coleco" / "game.7z"
            result = self._client(base, logs).download_file(
                base + "coleco/game.7z", target_override=nested,
                overwrite=True)
            self.assertEqual(result.status, "downloaded")
            self.assertEqual((self.output / "coleco" / "game.7z").read_bytes(),
                             b"b" * 16)
            self.assertFalse(nested.exists())
            self.assertTrue(any("[path]" in line for line in logs), logs)

    def test_matched_update_overwrites_the_matched_file(self) -> None:
        with FakeServer(b"new-content") as server:
            base = server.url + "Arcade/FBNeo/"
            matched = self.output / "a2600" / "game.7z"
            matched.write_bytes(b"old")
            result = self._client(base).download_file(
                base + "a2600/game.7z", target_override=matched, overwrite=True)
            self.assertEqual(result.status, "downloaded")
            self.assertEqual(matched.read_bytes(), b"new-content")
            self.assertFalse((self.output / "FBNeo").exists())


@unittest.skipUnless(TK_AVAILABLE, "Tk is not available")
class DownloadActionTargetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.output = root / "FBNeo 1.0.0.03"
        self.output.mkdir()
        (self.output / "a2600").mkdir()
        (self.output / "coleco").mkdir()
        self.compare = root / "compare"
        (self.compare / "a2600").mkdir(parents=True)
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
        self.app._scan_base_url = OUTPUT_BASE
        self.app.base_path = urlparse(OUTPUT_BASE).path
        self.app.content_check.set(False)
        for name in ("showinfo", "showwarning", "showerror", "askyesno"):
            patcher = mock.patch(f"tkinter.messagebox.{name}", return_value=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.new_a = OUTPUT_BASE + "/a2600/new.7z"
        self.new_c = OUTPUT_BASE + "/coleco/new.7z"
        self.upd_a = OUTPUT_BASE + "/a2600/update.7z"
        self.matched_a = self.output / "a2600" / "update.7z"

    def _rows(self) -> list[DisplayFile]:
        return [
            DisplayFile(self.new_a, "Pending", date(2026, 1, 1), None, NEW,
                        remote_size=10),
            DisplayFile(self.new_c, "Pending", date(2026, 1, 1), None, NEW,
                        remote_size=11),
            DisplayFile(self.upd_a, "Pending", date(2026, 1, 1), None, UPDATE,
                        remote_size=20, local_size=19,
                        local_path=self.matched_a),
        ]

    def _show(self, compare: Path | None = None) -> None:
        self.app.compare_var.set(str(compare) if compare else "")
        rows = self._rows()
        self.app._show_files(rows)
        self.app.files = [row.url for row in rows]

    def _run(self, action: str) -> tuple[list[str], dict[str, Path | None]]:
        self.app._download_running = False
        self.app.controller.finish()
        with mock.patch("rdownloader.gui.app.threading.Thread") as thread:
            thread.return_value.start.return_value = None
            if action == "new":
                self.app.start_new()
            elif action == "updates":
                self.app.start_updates()
            elif action == "all":
                self.app.start_all()
            else:
                self.app.start()
        self.app._download_running = False
        self.app.controller.finish()
        return list(self.app._run_targets), dict(self.app._run_targets)

    def _assert_no_nested_base(self, targets: dict[str, Path | None]) -> None:
        for target in targets.values():
            if target is not None:
                self.assertNotIn("FBNeo", Path(target).parts,
                                 f"nested base folder in {target}")

    def test_download_new_uses_output_relative_path(self) -> None:
        self._show()
        urls, targets = self._run("new")
        self.assertEqual(set(urls), {self.new_a, self.new_c})
        self.assertEqual(targets[self.new_a], self.output / "a2600" / "new.7z")
        self.assertEqual(targets[self.new_c], self.output / "coleco" / "new.7z")
        self._assert_no_nested_base(targets)

    def test_download_updates_uses_matched_path(self) -> None:
        self._show()
        _, targets = self._run("updates")
        self.assertEqual(targets[self.upd_a], self.matched_a)
        self._assert_no_nested_base(targets)

    def test_download_all_mixes_new_and_matched(self) -> None:
        self._show()
        urls, targets = self._run("all")
        self.assertEqual(set(urls), {self.new_a, self.new_c, self.upd_a})
        self.assertEqual(targets[self.new_a], self.output / "a2600" / "new.7z")
        self.assertEqual(targets[self.upd_a], self.matched_a)
        self._assert_no_nested_base(targets)

    def test_download_selected_uses_the_same_rule(self) -> None:
        self._show()
        self.app._set_file_selected(self.new_a, True)
        self.app._set_file_selected(self.upd_a, True)
        urls, targets = self._run("selected")
        self.assertEqual(set(urls), {self.new_a, self.upd_a})
        self.assertEqual(targets[self.new_a], self.output / "a2600" / "new.7z")
        self.assertEqual(targets[self.upd_a], self.matched_a)
        self._assert_no_nested_base(targets)

    def test_folder_scope_and_recursive_flag_keep_the_rule(self) -> None:
        for recursive in (True, False):
            with self.subTest(recursive=recursive):
                self._show()
                self.app.rec.set(recursive)
                self.app.tree.focus("folder:a2600")
                urls, targets = self._run("all")
                self.assertEqual(set(urls), {self.new_a, self.upd_a})
                self.assertEqual(targets[self.new_a],
                                 self.output / "a2600" / "new.7z")
                self.assertEqual(targets[self.upd_a], self.matched_a)
                self._assert_no_nested_base(targets)

    def test_right_click_folder_selection_then_download(self) -> None:
        self._show()
        self.app._set_folder_selected("folder:a2600", True)
        urls, targets = self._run("selected")
        self.assertEqual(set(urls), {self.new_a, self.upd_a})
        self.assertEqual(targets[self.new_a], self.output / "a2600" / "new.7z")
        self._assert_no_nested_base(targets)

    def test_compare_folder_different_from_output(self) -> None:
        self._show(compare=self.compare)
        self.app._file_local_path[self.upd_a] = self.compare / "a2600" / "update.7z"
        urls, targets = self._run("all")
        self.assertEqual(set(urls), {self.new_a, self.new_c, self.upd_a})
        # New files still go to Output; existing files keep their matched path.
        self.assertEqual(targets[self.new_a], self.output / "a2600" / "new.7z")
        self.assertEqual(targets[self.upd_a],
                         self.compare / "a2600" / "update.7z")
        self.assertFalse((self.output / "FBNeo").exists())

    def test_entire_site_base_has_no_extra_base_folder(self) -> None:
        self.app.full_site.set(True)
        self.app._scan_base_url = "https://lolroms.com/"
        self.new_a = "https://lolroms.com/Arcade/FBNeo/a2600/new.7z"
        self.new_c = "https://lolroms.com/Arcade/FBNeo/coleco/new.7z"
        self._show()
        _, targets = self._run("new")
        self.assertEqual(targets[self.new_a],
                         self.output / "Arcade" / "FBNeo" / "a2600" / "new.7z")
        self.assertFalse((self.output / "FBNeo").exists() and
                         not (self.output / "Arcade").exists())

    def test_resume_targets_are_repaired(self) -> None:
        self._show()
        old_nested = self.output / "FBNeo"
        targets = self.app._resolved_download_targets(
            [self.new_a, self.upd_a],
            {self.new_a: old_nested / "a2600" / "new.7z",
             self.upd_a: old_nested / "a2600" / "update.7z"})
        self.assertEqual(targets[self.new_a], self.output / "a2600" / "new.7z")
        self.assertEqual(targets[self.upd_a], self.matched_a)
        self.assertFalse(old_nested.exists())


if __name__ == "__main__":
    unittest.main()
