"""Sizes written by older builds from rounded listings are dropped on load.

Old builds stored "886 KB" as 886000 bytes (a multiple of 1000). Caches carry a
``sizes_v`` marker from this change on; unmarked caches get such sizes dropped so
the file is probed again. Caches with the marker are trusted as written.
"""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.cache import (
    CACHE_VERSION,
    PAGE_CACHE_VERSION,
    SIZES_VERSION,
    PageCache,
    ScanCache,
    SizeCheckpoint,
    drop_unverified_sizes,
)
from rdownloader.client import RDownloaderClient
from rdownloader.util import ListingEntry

BASE = "https://lolroms.com/Arcade/FBNeo/32x"
TRUE_ABURNER = 907_515  # Content-Range total read from the server (886.25 KB)


def _entry(name: str, size: int | None, day: int = 1) -> ListingEntry:
    return ListingEntry(f"{BASE}/{name}", name, date(2026, 12, day), "file", size)


def _old_payload(files: list[dict], start_url: str = BASE) -> dict:
    """A scan cache exactly as the previous build wrote it (no sizes_v key)."""
    return {"version": CACHE_VERSION, "start_url": start_url,
            "scanned_at": datetime(2026, 12, 4, 10, 0).isoformat(timespec="seconds"),
            "complete": True, "files": files}


def _row(name: str, size, day: int = 1) -> dict:
    return {"url": f"{BASE}/{name}", "name": name,
            "date": date(2026, 12, day).isoformat(), "kind": "file", "size": size}


class OldCacheSizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = ScanCache(Path(self.tmp.name) / "scans")
        self.cache.directory.mkdir(parents=True)

    def _write_raw(self, payload: dict) -> None:
        self.cache.path_for(BASE).write_text(json.dumps(payload), encoding="utf-8")

    def test_old_listing_sizes_are_dropped_and_true_sizes_kept(self) -> None:
        self._write_raw(_old_payload([
            _row("aburner.7z", 886_000),          # "886 KB" read with the 1000 base
            _row("bracers.7z", 1_100_000),        # "1.1 MB" read with the 1000 base
            _row("exact.7z", TRUE_ABURNER),       # a true probe value is kept
        ]))
        snapshot = self.cache.load(BASE)
        self.assertIsNotNone(snapshot)
        sizes = {entry.name: entry.size for entry in snapshot.entries}
        self.assertEqual(sizes, {"aburner.7z": None, "bracers.7z": None,
                                 "exact.7z": TRUE_ABURNER})

    def test_dropped_file_is_probed_again_and_gets_the_true_size(self) -> None:
        self._write_raw(_old_payload([_row("aburner.7z", 886_000)]))
        files = list(self.cache.load(BASE).entries)

        class Sizer:
            fill_sizes = RDownloaderClient.fill_sizes
            calls: list[str] = []

            def remote_size(self, url: str) -> int | None:
                self.calls.append(url)
                return TRUE_ABURNER

        sizer = Sizer()
        result = sizer.fill_sizes(files)
        self.assertEqual(sizer.calls, [f"{BASE}/aburner.7z"])
        self.assertEqual(result[0].size, TRUE_ABURNER)

    def test_edge_sizes_zero_and_one_thousand_are_dropped(self) -> None:
        self._write_raw(_old_payload([_row("empty.7z", 0), _row("kilo.7z", 1000),
                                      _row("tiny.7z", 999), _row("odd.7z", 1001)]))
        sizes = {e.name: e.size for e in self.cache.load(BASE).entries}
        self.assertEqual(sizes, {"empty.7z": None, "kilo.7z": None,
                                 "tiny.7z": 999, "odd.7z": 1001})

    def test_unmarked_cache_still_loads_with_names_dates_and_kinds(self) -> None:
        self._write_raw(_old_payload([_row("a.7z", None), _row("b.7z", 907_515, day=2)]))
        snapshot = self.cache.load(BASE)
        self.assertEqual([e.name for e in snapshot.entries], ["a.7z", "b.7z"])
        self.assertEqual(snapshot.entries[1].date, date(2026, 12, 2))

    def test_marked_cache_keeps_everything_as_written(self) -> None:
        payload = _old_payload([_row("aburner.7z", 886_000), _row("kilo.7z", 1000),
                                _row("empty.7z", 0), _row("true.7z", TRUE_ABURNER)])
        payload["sizes_v"] = SIZES_VERSION
        self._write_raw(payload)
        sizes = {e.name: e.size for e in self.cache.load(BASE).entries}
        self.assertEqual(sizes, {"aburner.7z": 886_000, "kilo.7z": 1000,
                                 "empty.7z": 0, "true.7z": TRUE_ABURNER})

    def test_save_writes_the_marker(self) -> None:
        self.cache.save(BASE, [_entry("aburner.7z", TRUE_ABURNER)])
        raw = json.loads(self.cache.path_for(BASE).read_text(encoding="utf-8"))
        self.assertEqual(raw["sizes_v"], SIZES_VERSION)
        self.assertEqual(raw["version"], CACHE_VERSION)
        self.assertEqual(self.cache.load(BASE).entries[0].size, TRUE_ABURNER)

    def test_size_checkpoint_writes_the_marker(self) -> None:
        files = [_entry("aburner.7z", None), _entry("bracers.7z", None)]
        checkpoint = SizeCheckpoint(self.cache, BASE, files, every=1)
        checkpoint.add({f"{BASE}/aburner.7z": TRUE_ABURNER})
        raw = json.loads(self.cache.path_for(BASE).read_text(encoding="utf-8"))
        self.assertEqual(raw["sizes_v"], SIZES_VERSION)
        sizes = {e.name: e.size for e in self.cache.load(BASE).entries}
        self.assertEqual(sizes, {"aburner.7z": TRUE_ABURNER, "bracers.7z": None})

    def test_drop_helper_keeps_other_fields(self) -> None:
        entry = ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 12, 1), "file", 886_000,
                             886_000, 512)
        (result,) = drop_unverified_sizes([entry])
        self.assertIsNone(result.size)
        self.assertEqual((result.size_hint, result.size_tolerance), (886_000, 512))
        self.assertEqual(result.date, date(2026, 12, 1))


class OldPageCacheSizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pages = PageCache(Path(self.tmp.name) / "pages")
        self.pages.directory.mkdir(parents=True)

    def test_old_page_entries_lose_listing_sizes(self) -> None:
        path = self.pages.path_for(BASE)
        path.write_text(json.dumps({
            "version": PAGE_CACHE_VERSION, "url": BASE, "etag": '"x"',
            "last_modified": "", "fetched_at": "2026-12-04T10:00:00",
            "entries": [_row("aburner.7z", 886_000), _row("true.7z", TRUE_ABURNER)],
        }), encoding="utf-8")
        snapshot = self.pages.get(BASE)
        sizes = {e.name: e.size for e in snapshot.entries}
        self.assertEqual(sizes, {"aburner.7z": None, "true.7z": TRUE_ABURNER})
        self.assertEqual(snapshot.etag, '"x"')

    def test_page_cache_writes_the_marker(self) -> None:
        self.pages.put(BASE, [_entry("true.7z", TRUE_ABURNER)], etag='"y"')
        raw = json.loads(self.pages.path_for(BASE).read_text(encoding="utf-8"))
        self.assertEqual(raw["sizes_v"], SIZES_VERSION)
        self.assertEqual(self.pages.get(BASE).entries[0].size, TRUE_ABURNER)


if __name__ == "__main__":
    unittest.main()
