"""Tests for the persistent local compare-folder index."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import threading
import time

from rdownloader.local_index import (IndexCancelled, IndexRunner, IndexSummary,
                                     build_name_index, format_age,
                                     format_index_status, format_progress_line,
                                     index_cache_path, load_cache,
                                     read_cache_summary)
from rdownloader.progress import ProgressEstimator


class LocalIndexCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "collection"
        self.cache_root = Path(self.tmp.name) / "cache"
        self.cache = index_cache_path(self.cache_root, self.root)

    def _write(self, relative: str, size: int) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path

    def test_cache_path_is_stable_per_folder(self) -> None:
        self.assertEqual(index_cache_path(self.cache_root, self.root), self.cache)
        other = index_cache_path(self.cache_root, Path(self.tmp.name) / "other")
        self.assertNotEqual(other, self.cache)
        self.assertEqual(self.cache.parent.name, "local_index")

    def test_first_build_writes_cache_and_second_reuses_it(self) -> None:
        self._write("32x/aburner.7z", 10)
        index, stats = build_name_index(self.root, self.cache)
        self.assertTrue(self.cache.exists())
        self.assertFalse(stats.loaded_from_cache)
        self.assertEqual(len(index.entries()), 1)

        again, stats = build_name_index(self.root, self.cache)
        self.assertTrue(stats.loaded_from_cache)
        self.assertEqual(stats.rescanned, 0)
        self.assertEqual(stats.reused, stats.directories)
        match = again.match("aburner.7z", 10)
        self.assertIsNotNone(match)

    def test_changed_folder_mtime_triggers_rescan_of_that_folder_only(self) -> None:
        self._write("32x/aburner.7z", 10)
        self._write("arcade/other.7z", 5)
        build_name_index(self.root, self.cache)

        new_file = self._write("32x/bracers.7z", 30)
        stamp = time.time() + 30
        os.utime(self.root / "32x", (stamp, stamp))
        index, stats = build_name_index(self.root, self.cache)
        self.assertGreaterEqual(stats.rescanned, 1)
        self.assertGreaterEqual(stats.reused, 1)
        match = index.match("bracers.7z", 30)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.path, new_file)

    def test_removed_file_disappears_from_index(self) -> None:
        path = self._write("aburner.7z", 10)
        build_name_index(self.root, self.cache)
        path.unlink()
        stamp = time.time() + 30
        os.utime(self.root, (stamp, stamp))
        index, _ = build_name_index(self.root, self.cache)
        self.assertIsNone(index.match("aburner.7z", None))

    def test_forced_build_ignores_cache(self) -> None:
        self._write("aburner.7z", 10)
        build_name_index(self.root, self.cache)
        _, stats = build_name_index(self.root, self.cache, force=True)
        self.assertFalse(stats.loaded_from_cache)
        self.assertEqual(stats.reused, 0)

    def test_corrupt_cache_falls_back_to_full_build(self) -> None:
        self._write("aburner.7z", 10)
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text("{broken", encoding="utf-8")
        index, stats = build_name_index(self.root, self.cache)
        self.assertTrue(stats.cache_corrupt)
        self.assertFalse(stats.loaded_from_cache)
        self.assertIsNotNone(index.match("aburner.7z", 10))
        # The corrupt file is replaced by a valid cache.
        self.assertIsNotNone(load_cache(self.cache, self.root))

    def test_cache_with_bad_shape_is_rejected(self) -> None:
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(json.dumps({"version": 1, "root": str(self.root),
                                          "dirs": {"": {"mtime": 1.0,
                                                        "files": {"a": "bad"}}}}),
                              encoding="utf-8")
        self.assertIsNone(load_cache(self.cache, self.root))

    def test_cache_for_another_root_is_ignored(self) -> None:
        self._write("aburner.7z", 10)
        build_name_index(self.root, self.cache)
        data = json.loads(self.cache.read_text(encoding="utf-8"))
        data["root"] = str(Path(self.tmp.name) / "elsewhere")
        self.cache.write_text(json.dumps(data), encoding="utf-8")
        _, stats = build_name_index(self.root, self.cache)
        self.assertFalse(stats.loaded_from_cache)

    def test_cached_size_and_mtime_are_restored(self) -> None:
        path = self._write("aburner.7z", 12)
        stamp = datetime(2030, 1, 2, 3, 4).timestamp()
        os.utime(path, (stamp, stamp))
        build_name_index(self.root, self.cache)
        index, _ = build_name_index(self.root, self.cache)
        match = index.match("aburner.7z", 12)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.stat.size, 12)
        self.assertAlmostEqual(match.stat.mtime, stamp, places=3)

    def test_unwritable_cache_location_does_not_fail_the_build(self) -> None:
        self._write("aburner.7z", 10)
        blocker = Path(self.tmp.name) / "blocker"
        blocker.write_text("not a folder", encoding="utf-8")
        index, _ = build_name_index(self.root, blocker / "x" / "index.json")
        self.assertIsNotNone(index.match("aburner.7z", 10))

    def _count_scandir(self) -> tuple[dict[str, int], mock._patch]:
        calls = {"n": 0}
        real = os.scandir

        def counting(path):  # noqa: ANN001
            calls["n"] += 1
            return real(path)

        return calls, mock.patch("rdownloader.local_index.os.scandir",
                                 side_effect=counting)

    def test_second_load_does_not_list_unchanged_folders(self) -> None:
        self._write("32x/aburner.7z", 10)
        self._write("arcade/other.7z", 5)
        build_name_index(self.root, self.cache)
        calls, patcher = self._count_scandir()
        with patcher:
            index, stats = build_name_index(self.root, self.cache)
        self.assertEqual(calls["n"], 0)
        self.assertEqual(stats.rescanned, 0)
        self.assertEqual(stats.reused, stats.directories)
        self.assertIsNotNone(index.match("aburner.7z", 10))

    def test_removed_folder_is_dropped_from_the_cache(self) -> None:
        self._write("keep/a.7z", 3)
        self._write("gone/b.7z", 4)
        build_name_index(self.root, self.cache)
        shutil.rmtree(self.root / "gone")
        stamp = time.time() + 30
        os.utime(self.root, (stamp, stamp))
        index, _ = build_name_index(self.root, self.cache)
        self.assertIsNone(index.match("b.7z", 4))
        cached = load_cache(self.cache, self.root)
        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertNotIn("gone", cached)
        self.assertIn("keep", cached)

    def test_new_file_in_changed_folder_is_added(self) -> None:
        self._write("32x/aburner.7z", 10)
        build_name_index(self.root, self.cache)
        path = self._write("32x/bracers.7z", 30)
        stamp = time.time() + 30
        os.utime(self.root / "32x", (stamp, stamp))
        index, stats = build_name_index(self.root, self.cache)
        match = index.match("bracers.7z", 30)
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.path, path)
        self.assertGreaterEqual(stats.rescanned, 1)

    def test_small_mtime_drift_still_reuses_the_folder(self) -> None:
        self._write("32x/aburner.7z", 10)
        self._write("arcade/other.7z", 5)
        build_name_index(self.root, self.cache)
        data = json.loads(self.cache.read_text(encoding="utf-8"))
        for entry in data["dirs"].values():
            if entry["mtime"] is not None:
                entry["mtime"] += 1_500_000  # 1.5 ms: within tolerance
        self.cache.write_text(json.dumps(data), encoding="utf-8")

        calls, patcher = self._count_scandir()
        with patcher:
            _, stats = build_name_index(self.root, self.cache)
        self.assertEqual(calls["n"], 0)
        self.assertEqual(stats.rescanned, 0)

    def test_root_comparison_ignores_case(self) -> None:
        self._write("aburner.7z", 10)
        build_name_index(self.root, self.cache)
        data = json.loads(self.cache.read_text(encoding="utf-8"))
        data["root"] = data["root"].upper()
        self.cache.write_text(json.dumps(data), encoding="utf-8")
        self.assertIsNotNone(load_cache(self.cache, self.root))
        _, stats = build_name_index(self.root, self.cache)
        self.assertTrue(stats.loaded_from_cache)
        self.assertEqual(stats.rescanned, 0)

    @unittest.skipUnless(os.name == "nt", "UNC path spelling is Windows-specific")
    def test_cache_key_normalises_slashes_case_and_trailing_separator(self) -> None:
        variants = [
            r"//192.168.1.100/Games/Mame/",
            r"\\192.168.1.100\Games\Mame",
            r"\\192.168.1.100\games\MAME\\",
        ]
        paths = {index_cache_path(self.cache_root, Path(text)) for text in variants}
        self.assertEqual(len(paths), 1)

    def test_interrupted_build_resumes_from_checkpoint(self) -> None:
        for name in ("a", "b", "c", "d"):
            self._write(f"{name}/one.7z", 1)

        def crash_progress(done: int, total: int, files: int) -> None:
            if done >= 2:
                raise RuntimeError("simulated interruption")

        with self.assertRaises(RuntimeError):
            build_name_index(self.root, self.cache,
                             progress=crash_progress, checkpoint_seconds=0)
        cached = load_cache(self.cache, self.root)
        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertGreaterEqual(len(cached), 1)

        calls, patcher = self._count_scandir()
        with patcher:
            index, stats = build_name_index(self.root, self.cache)
        self.assertTrue(stats.loaded_from_cache)
        self.assertGreaterEqual(stats.reused, 1)
        self.assertLess(calls["n"], stats.directories)
        self.assertEqual(len(index.entries()), 4)


class _TreeMixin:
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "collection"
        self.cache = Path(self.tmp.name) / "cache" / "index.json"
        for relative in ("a/one.7z", "a/b/two.7z", "c/three.7z", "d/four.7z"):
            self._write(relative, 4)

    def _write(self, relative: str, size: int) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        return path


class IndexProgressTests(_TreeMixin, unittest.TestCase):
    def test_progress_is_monotonic_and_ends_at_total(self) -> None:
        calls: list[tuple[int, int, int]] = []
        build_name_index(self.root, self.cache,
                         progress=lambda d, t, f: calls.append((d, t, f)))
        self.assertGreaterEqual(len(calls), 2)
        done = [c[0] for c in calls]
        self.assertEqual(done, sorted(done))
        totals = [c[1] for c in calls]
        self.assertEqual(totals, sorted(totals))
        last_done, last_total, last_files = calls[-1]
        self.assertEqual(last_done, last_total)
        self.assertEqual(last_total, 5)  # root, a, a/b, c, d
        self.assertEqual(last_files, 4)

        # The display fraction stays monotonic, is capped while running, and is 1.0 at the end.
        estimator = ProgressEstimator()
        fractions = [estimator.fraction(d, t) for d, t, _f in calls[:-1]]
        self.assertEqual(fractions, sorted(fractions))
        self.assertLessEqual(max(fractions), 0.99)
        self.assertEqual(estimator.fraction(last_done, last_total, finished=True), 1.0)

    def test_cancel_mid_way_keeps_the_previous_cache(self) -> None:
        build_name_index(self.root, self.cache)
        before = self.cache.read_bytes()
        self._write("e/five.7z", 9)  # a change the cancelled build would have saved

        checks = {"n": 0}

        def cancel() -> bool:
            checks["n"] += 1
            return checks["n"] > 2

        with self.assertRaises(IndexCancelled):
            build_name_index(self.root, self.cache, force=True, cancel=cancel)
        self.assertEqual(self.cache.read_bytes(), before)
        index, _ = build_name_index(self.root, self.cache)
        self.assertIsNotNone(index.match("five.7z", 9))

    def test_unchanged_folders_are_skipped_on_incremental_update(self) -> None:
        build_name_index(self.root, self.cache)
        self._write("c/extra.7z", 7)  # only folder c changes
        _, stats = build_name_index(self.root, self.cache)
        self.assertEqual(stats.rescanned, 1)
        self.assertEqual(stats.reused, stats.directories - 1)
        self.assertEqual(stats.files, 5)

    def test_stats_count_folders_and_files(self) -> None:
        _, stats = build_name_index(self.root, self.cache)
        self.assertEqual(stats.directories, 5)
        self.assertEqual(stats.files, 4)


class IndexRunnerTests(_TreeMixin, unittest.TestCase):
    def _wait_idle(self, runner: IndexRunner) -> None:
        deadline = time.monotonic() + 10
        while runner.running and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(runner.running)

    def test_second_start_is_refused_while_running(self) -> None:
        runner = IndexRunner()
        gate = threading.Event()
        finished = threading.Event()
        outcomes = []

        def on_progress(done, total, files) -> None:  # noqa: ANN001
            gate.wait(10)

        def on_done(outcome) -> None:  # noqa: ANN001
            outcomes.append(outcome)
            finished.set()

        self.assertTrue(runner.start(self.root, self.cache, False, on_progress, on_done))
        self.assertFalse(runner.start(self.root, self.cache, False, on_progress, on_done))
        gate.set()
        self.assertTrue(finished.wait(10))
        self.assertEqual(outcomes[0].status, "ok")
        self._wait_idle(runner)
        finished.clear()
        self.assertTrue(runner.start(self.root, self.cache, False, None,
                                     lambda o: finished.set()))
        self.assertTrue(finished.wait(10))

    def test_cancel_from_progress_reports_cancelled_and_keeps_cache(self) -> None:
        build_name_index(self.root, self.cache)
        before = self.cache.read_bytes()
        runner = IndexRunner()
        outcomes = []
        finished = threading.Event()

        def on_progress(done, total, files) -> None:  # noqa: ANN001
            if done >= 1:
                runner.cancel()

        def on_done(outcome) -> None:  # noqa: ANN001
            outcomes.append(outcome)
            finished.set()

        self._write("e/five.7z", 9)
        self.assertTrue(runner.start(self.root, self.cache, True, on_progress, on_done))
        self.assertTrue(finished.wait(10))
        self.assertEqual(outcomes[0].status, "cancelled")
        self.assertEqual(self.cache.read_bytes(), before)


class IndexStatusTextTests(_TreeMixin, unittest.TestCase):
    def test_not_built(self) -> None:
        self.assertEqual(format_index_status(None), "Index: not built")

    def test_building_percent(self) -> None:
        self.assertEqual(format_index_status(None, running=True, fraction=0.42),
                         "Index: building 42%\u2026")

    def test_refreshing_keeps_the_cached_summary(self) -> None:
        now = 1_800_000_000.0
        summary = IndexSummary(15631, now - 3600)
        self.assertEqual(
            format_index_status(summary, running=True, fraction=0.5, now=now),
            "Index: 15,631 files \u00b7 updated 1 h ago \u00b7 refreshing 50%\u2026")

    def test_built_summary_with_age(self) -> None:
        now = 1_800_000_000.0
        summary = IndexSummary(15631, now - 2 * 3600)
        self.assertEqual(format_index_status(summary, now=now),
                         "Index: 15,631 files \u00b7 updated 2 h ago")

    def test_age_wording(self) -> None:
        self.assertEqual(format_age(30), "just now")
        self.assertEqual(format_age(300), "5 min ago")
        self.assertEqual(format_age(3 * 86400), "3 days ago")

    def test_progress_line(self) -> None:
        self.assertEqual(format_progress_line(1234, 17, 30, 12.0),
                         "Indexing local folder\u2026 1,234 files \u00b7 17/30 folders"
                         " \u00b7 ETA ~12s")
        self.assertNotIn("ETA", format_progress_line(10, 30, 30, 0.0))

    def test_summary_reads_the_saved_cache(self) -> None:
        self.assertIsNone(read_cache_summary(self.cache))
        build_name_index(self.root, self.cache)
        summary = read_cache_summary(self.cache)
        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertEqual(summary.files, 4)
        self.assertIsNotNone(summary.saved_at)


if __name__ == "__main__":
    unittest.main()
