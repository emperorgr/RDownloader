"""Remote sizes kept in the scan cache: carry-over, checkpoints and resume.

The real batch fetcher from the client is used with a fake remote-size source,
so these tests count the HEAD/GET requests that would really be made.
"""

from __future__ import annotations

import unittest
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.cache import ScanCache, SizeCheckpoint, carry_over_sizes, with_sizes
from rdownloader.client import RDownloaderClient
from rdownloader.util import ListingEntry

BASE = "https://source.invalid/Arcade/FBNeo"


class FakeSizer:
    """Stands in for the client: counts remote_size calls, sizes from a table."""

    fill_sizes_batches = RDownloaderClient.fill_sizes_batches

    def __init__(self, sizes: dict[str, int | None]) -> None:
        self.sizes = sizes
        self.calls = 0

    def remote_size(self, url: str) -> int | None:
        self.calls += 1
        return self.sizes.get(url)


def make_files(count: int, day: int = 1) -> list[ListingEntry]:
    return [ListingEntry(f"{BASE}/f{i:05d}.7z", f"f{i:05d}.7z",
                         date(2026, 11, day)) for i in range(count)]


class CarryOverTests(unittest.TestCase):
    def test_unchanged_date_keeps_the_old_size(self) -> None:
        old = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 1), None, 10)]
        new = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 1))]
        self.assertEqual(carry_over_sizes(new, old)[0].size, 10)

    def test_changed_date_drops_the_old_size(self) -> None:
        old = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 1), None, 10)]
        new = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 9))]
        self.assertIsNone(carry_over_sizes(new, old)[0].size)

    def test_new_file_has_no_size(self) -> None:
        old = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 1), None, 10)]
        new = [ListingEntry(f"{BASE}/b.7z", "b.7z", date(2026, 11, 1))]
        self.assertIsNone(carry_over_sizes(new, old)[0].size)

    def test_a_size_already_listed_is_not_replaced(self) -> None:
        old = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 1), None, 10)]
        new = [ListingEntry(f"{BASE}/a.7z", "a.7z", date(2026, 11, 1), None, 99)]
        self.assertEqual(carry_over_sizes(new, old)[0].size, 99)

    def test_with_sizes_ignores_none_values(self) -> None:
        files = make_files(2)
        merged = with_sizes(files, {files[0].url: 7, files[1].url: None})
        self.assertEqual([entry.size for entry in merged], [7, None])


class CachedSizeReuseTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = ScanCache(Path(tmp.name))
        self.start = BASE

    def test_fully_cached_scan_makes_no_size_requests(self) -> None:
        files = [ListingEntry(e.url, e.name, e.date, None, 100 + i)
                 for i, e in enumerate(make_files(40))]
        self.cache.save(self.start, files)
        snapshot = self.cache.load(self.start)
        missing = [e for e in snapshot.entries if e.size is None]
        client = FakeSizer({})
        self.assertEqual(list(client.fill_sizes_batches(missing)), [])
        self.assertEqual(client.calls, 0)

    def test_only_missing_sizes_are_requested(self) -> None:
        files = make_files(30)
        sized = [ListingEntry(e.url, e.name, e.date, None, 5) if i < 20 else e
                 for i, e in enumerate(files)]
        self.cache.save(self.start, sized)
        missing = [e for e in self.cache.load(self.start).entries if e.size is None]
        client = FakeSizer({e.url: 9 for e in files})
        list(client.fill_sizes_batches(missing, batch_size=4))
        self.assertEqual(client.calls, 10)


class ResumeAfterInterruptionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = ScanCache(Path(tmp.name))
        self.files = make_files(300)
        self.sizes = {e.url: 1000 + i for i, e in enumerate(self.files)}
        self.cache.save(BASE, self.files)

    def test_partial_sizes_are_saved_and_resumed(self) -> None:
        snapshot = self.cache.load(BASE)
        client = FakeSizer(self.sizes)
        checkpoint = SizeCheckpoint(self.cache, BASE, list(snapshot.entries),
                                    scanned_at=snapshot.scanned_at, every=100)
        missing = [e for e in snapshot.entries if e.size is None]
        # Stop once 250 sizes have been requested.
        for batch in client.fill_sizes_batches(
                missing, stop_check=lambda: client.calls >= 250,
                workers=1, batch_size=100):
            checkpoint.add(batch)
        checkpoint.flush()
        self.assertEqual(client.calls, 250)

        resumed = self.cache.load(BASE)
        self.assertEqual(sum(1 for e in resumed.entries if e.size is not None), 250)
        remaining = [e for e in resumed.entries if e.size is None]
        self.assertEqual(len(remaining), 50)

        second = FakeSizer(self.sizes)
        list(second.fill_sizes_batches(remaining))
        self.assertEqual(second.calls, 50)

    def test_interrupted_fetch_below_the_checkpoint_size_is_flushed_at_the_end(self) -> None:
        snapshot = self.cache.load(BASE)
        client = FakeSizer(self.sizes)
        checkpoint = SizeCheckpoint(self.cache, BASE, list(snapshot.entries),
                                    scanned_at=snapshot.scanned_at)  # every=500
        missing = [e for e in snapshot.entries if e.size is None]
        for batch in client.fill_sizes_batches(
                missing, stop_check=lambda: client.calls >= 30, workers=1):
            checkpoint.add(batch)
        self.assertIsNone(self.cache.load(BASE).entries[0].size)  # not yet written
        checkpoint.flush()
        known = sum(1 for e in self.cache.load(BASE).entries if e.size is not None)
        self.assertEqual(known, 30)

    def test_saving_sizes_keeps_the_original_scan_time(self) -> None:
        old = datetime(2026, 11, 1, 10, 0, 0)
        self.cache.save(BASE, self.files, scanned_at=old)
        checkpoint = SizeCheckpoint(self.cache, BASE, self.files, scanned_at=old,
                                    every=1)
        checkpoint.add({self.files[0].url: 5})
        self.assertEqual(self.cache.load(BASE).scanned_at, old)

    def test_superseded_checkpoint_does_not_write(self) -> None:
        checkpoint = SizeCheckpoint(self.cache, BASE, self.files, every=1,
                                    allow=lambda: False)
        checkpoint.add({self.files[0].url: 5})
        checkpoint.flush()
        self.assertIsNone(self.cache.load(BASE).entries[0].size)


class ChangedDateRefetchTests(unittest.TestCase):
    def test_only_new_and_changed_files_are_sized_after_a_fresh_listing(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cache = ScanCache(Path(tmp.name))
        old = make_files(10)
        cache.save(BASE, [ListingEntry(e.url, e.name, e.date, None, 50) for e in old])
        fresh = make_files(10)
        fresh[3] = ListingEntry(fresh[3].url, fresh[3].name, date(2026, 12, 1))
        fresh.append(ListingEntry(f"{BASE}/new.7z", "new.7z", date(2026, 11, 1)))
        carried = carry_over_sizes(fresh, cache.load(BASE).entries)
        missing = [e.url for e in carried if e.size is None]
        self.assertEqual(sorted(missing), sorted([fresh[3].url, fresh[10].url]))


if __name__ == "__main__":
    unittest.main()
