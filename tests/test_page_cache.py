"""Listing-page cache tests (validators + entries)."""

from __future__ import annotations

import json
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.cache import PageCache
from rdownloader.util import ListingEntry

URL = "https://source.invalid/Arcade/FBNeo"


class PageCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = PageCache(Path(self.tmp.name) / "pages")
        self.entries = [
            ListingEntry(URL + "/a.7z", "a.7z", date(2026, 11, 14), "file"),
            ListingEntry(URL + "/Sub", "Sub", None, "dir"),
        ]

    def test_round_trip_with_validators(self) -> None:
        self.cache.put(URL, self.entries, etag='"abc"',
                       last_modified="Wed, 19 Nov 2026 10:00:00 GMT")
        snapshot = self.cache.get(URL)

        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(list(snapshot.entries), self.entries)
        self.assertEqual(snapshot.etag, '"abc"')
        self.assertIn("19 Nov 2026", snapshot.last_modified)

    def test_trailing_slash_uses_same_entry(self) -> None:
        self.cache.put(URL, self.entries, etag='"abc"')
        self.assertIsNotNone(self.cache.get(URL + "/"))

    def test_missing_page_is_none(self) -> None:
        self.assertIsNone(self.cache.get(URL))

    def test_corrupt_page_is_none(self) -> None:
        path = self.cache.path_for(URL)
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.cache.get(URL))

    def test_version_mismatch_is_ignored(self) -> None:
        self.cache.put(URL, self.entries, etag='"abc"')
        path = self.cache.path_for(URL)
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["version"] = 999
        path.write_text(json.dumps(payload), encoding="utf-8")
        self.assertIsNone(self.cache.get(URL))

    def test_clear(self) -> None:
        self.cache.put(URL, self.entries)
        self.cache.put(URL + "/two", self.entries)
        self.assertEqual(self.cache.clear(), 2)
        self.assertIsNone(self.cache.get(URL))
        self.assertEqual(self.cache.clear(), 0)

    def test_no_temp_files_left(self) -> None:
        self.cache.put(URL, self.entries)
        self.assertEqual(list(self.cache.directory.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
