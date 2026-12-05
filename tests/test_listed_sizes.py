"""Rounded sizes shown by listings ("886 KB"), the shared size base, and their
interplay with exact sizes from remote probes.

A listing size is a hint: it is never an exact size, so a file is only ever
marked Current from an exact byte count (Range probe or an exact listing).
"""

from __future__ import annotations

import unittest
from datetime import date

from rdownloader.cache import _entries_from_payload, _entries_to_payload
from rdownloader.client import RDownloaderClient
from rdownloader.util import (
    CURRENT,
    UPDATE,
    ListingEntry,
    compare_stat,
    extract_listing,
    human_bytes,
    parse_listed_size,
    parse_size,
)

BASE = "https://lolroms.com/Arcade/FBNeo/32x"
KIB = 1024
MIB = 1024 * 1024


class SizeBaseTests(unittest.TestCase):
    """The formatter and every parser must agree on 1 KB = 1024 bytes."""

    def test_kb_and_mb_parse_with_the_same_base_as_human_bytes(self) -> None:
        self.assertEqual(parse_size("886 KB"), 886 * KIB)
        self.assertEqual(parse_size("1.5 MB"), int(1.5 * MIB))
        # Round trip: what the app prints for a byte count parses back to it.
        for size in (886 * KIB, 907_392, 1_153_433, 3 * 1024 ** 3):
            text = human_bytes(size)
            self.assertAlmostEqual(parse_size(text), size, delta=max(1, size // 100))

    def test_site_number_matches_local_bytes_in_the_app_format(self) -> None:
        # aburner: the app shows the local file as 886.25 KB; the site rounds it to 886 KB.
        local = 907_392
        self.assertEqual(human_bytes(local), "886.12 KB")
        self.assertEqual(round(local / KIB), 886)


class ParseListedSizeTests(unittest.TestCase):
    def test_rounded_listing_sizes_are_hints_with_half_digit_tolerance(self) -> None:
        self.assertEqual(parse_listed_size("2026-12-01 • 886 KB"),
                         (None, 886 * KIB, 512))
        # "1.1 MB": the last displayed digit is tenths, so +/- 0.05 MB.
        exact, hint, tolerance = parse_listed_size("2026-12-01 • 1.1 MB")
        self.assertIsNone(exact)
        self.assertEqual(hint, round(1.1 * MIB))
        self.assertEqual(tolerance, round(0.05 * MIB))
        # "2 MB": units digit, so +/- 0.5 MB.
        self.assertEqual(parse_listed_size("2 MB"), (None, 2 * MIB, MIB // 2))

    def test_explicit_byte_counts_are_exact(self) -> None:
        self.assertEqual(parse_listed_size("2026-11-02 1,234,567 bytes"),
                         (1_234_567, None, 0))
        self.assertEqual(parse_listed_size("1019 B"), (1019, None, 0))

    def test_date_only_or_unknown_text_gives_no_size(self) -> None:
        self.assertEqual(parse_listed_size("2026-11-14"), (None, None, 0))
        self.assertEqual(parse_listed_size(""), (None, None, 0))
        self.assertEqual(parse_listed_size("-"), (None, None, 0))


class DateAndSizeMarkupTests(unittest.TestCase):
    """Listing rows in the current 'DATE • SIZE' markup and older date-only rows."""

    ROWS = (
        '<div class="row"><a href="/Arcade/FBNeo/32x/aburner.7z">aburner.7z</a>'
        '<span class="file-meta">2026-12-01 • 886 KB</span></div>'
        '<div class="row"><a href="/Arcade/FBNeo/32x/megamw2.7z">megamw2.7z</a>'
        '<span class="file-meta">2026-11-30 • 111 KB</span></div>'
        '<div class="row"><a href="/Arcade/FBNeo/32x/metalhed.7z">metalhed.7z</a>'
        '<span class="file-meta">2026-11-30 • 2 MB</span></div>'
        '<div class="row"><a href="/Arcade/FBNeo/32x/old.7z">old.7z</a>'
        '<span class="file-meta">2026-11-14</span></div>'
    )

    def test_new_markup_sets_hint_and_leaves_exact_size_unknown(self) -> None:
        entries = extract_listing(self.ROWS, BASE)
        by_name = {entry.name: entry for entry in entries}
        self.assertEqual(by_name["aburner.7z"].date, date(2026, 12, 1))
        self.assertIsNone(by_name["aburner.7z"].size)
        self.assertEqual(by_name["aburner.7z"].size_hint, 886 * KIB)
        self.assertEqual(by_name["aburner.7z"].size_tolerance, 512)
        self.assertEqual(by_name["metalhed.7z"].size_hint, 2 * MIB)
        self.assertEqual(by_name["metalhed.7z"].size_tolerance, MIB // 2)

    def test_date_only_rows_still_parse(self) -> None:
        entries = {entry.name: entry for entry in extract_listing(self.ROWS, BASE)}
        self.assertEqual(entries["old.7z"].date, date(2026, 11, 14))
        self.assertIsNone(entries["old.7z"].size)
        self.assertIsNone(entries["old.7z"].size_hint)
        self.assertEqual(entries["old.7z"].size_tolerance, 0)


class RealListingFixtureTests(unittest.TestCase):
    """First 15 rows of a live listing page (captured 2026-12-05), markup kept as served.

    Exact remote sizes were read with ranged GETs (Content-Range totals) on the
    same day; local copies had identical sizes.
    """

    BULLET = "\u2022"
    ROWS = [
        ("aburner.7z", "886 KB", 907_515),
        ("bcracers.7z", "956 KB", 979_186),
        ("blackthn.7z", "1.1 MB", 1_132_062),
        ("brutal.7z", "1.7 MB", None),
        ("chaotix.7z", "1.4 MB", None),
        ("clayfgt2.7z", "273 KB", None),
        ("cybrawl.7z", "1.3 MB", None),
        ("darxide.7z", "680 KB", None),
        ("doom.7z", "1.1 MB", 1_202_468),
        ("eccod.7z", "1.4 MB", None),
        ("fifa96.7z", "933 KB", None),
        ("golfmag.7z", "1.7 MB", None),
        ("kolibri.7z", "1.3 MB", None),
        ("megamw2.7z", "111 KB", None),
        ("metalhed.7z", "2 MB", 2_113_509),
    ]

    def _page(self) -> str:
        lines = [
            f'<div class="row"><a href="/Arcade/FBNeo/32x/{name}">{name[:-3]}</a>'
            f'<span class="file-meta">2026-12-01 {self.BULLET} {shown}</span></div>'
            for name, shown, _ in self.ROWS
        ]
        return "\n".join(lines)

    def test_every_row_gives_a_hint_and_no_exact_size(self) -> None:
        entries = {entry.url.rsplit("/", 1)[-1]: entry for entry in extract_listing(
            self._page(), "https://lolroms.com/Arcade/FBNeo/32x")}
        self.assertEqual(len(entries), 15)
        for name, shown, _ in self.ROWS:
            entry = entries[name]
            self.assertIsNone(entry.size, name)
            self.assertIsNotNone(entry.size_hint, name)
            self.assertEqual(entry.date, date(2026, 12, 1))
            self.assertEqual(parse_listed_size(f"x {shown}")[1], entry.size_hint, name)

    def test_site_numbers_are_binary_units_of_the_true_bytes(self) -> None:
        # Content-Range totals from the live server: the site rounds these in KB/MB
        # with 1024-based units (decimal units would give 908 KB, 2.1 MB, ...).
        self.assertEqual(round(907_515 / KIB), 886)
        self.assertEqual(round(979_186 / KIB), 956)
        self.assertEqual(round(1_132_062 / MIB, 1), 1.1)
        self.assertEqual(round(1_202_468 / MIB, 1), 1.1)
        self.assertEqual(round(2_113_509 / MIB), 2)
        self.assertNotEqual(round(2_113_509 / 1_000_000, 1), 2.0)

    def test_hint_brackets_the_true_bytes_for_the_probed_files(self) -> None:
        entries = {entry.url.rsplit("/", 1)[-1]: entry for entry in extract_listing(
            self._page(), "https://lolroms.com/Arcade/FBNeo/32x")}
        for name, _, true_bytes in self.ROWS:
            if true_bytes is None:
                continue
            entry = entries[name]
            self.assertLessEqual(abs(true_bytes - entry.size_hint), entry.size_tolerance,
                                 name)


class HintNeverDecidesTests(unittest.TestCase):
    def test_a_hint_that_matches_local_size_does_not_make_a_file_current(self) -> None:
        # Without an exact size the compare falls back to dates only, so a
        # rounded hint equal to the local size cannot mark the file Current.
        status, _, _ = compare_stat(date(2026, 12, 1), None, None)
        self.assertEqual(status, "New")
        hint = 886 * KIB
        status_hint_only, _, _ = compare_stat(date(2026, 12, 1), None,
                                              _local(hint), trust_dates=True)
        self.assertEqual(status_hint_only, UPDATE)  # date-only rule, not the hint
        self.assertEqual(compare_stat(date(2026, 11, 1), None, _local(hint))[0], CURRENT)

    def test_exact_size_drives_the_compare_when_known(self) -> None:
        self.assertEqual(compare_stat(None, 886 * KIB, _local(886 * KIB + 128))[0], UPDATE)
        self.assertEqual(compare_stat(None, 907_392, _local(907_392))[0], CURRENT)


class FillSizesTests(unittest.TestCase):
    class Sizer:
        fill_sizes = RDownloaderClient.fill_sizes

        def __init__(self, sizes: dict[str, int]) -> None:
            self.sizes = sizes
            self.calls: list[str] = []

        def remote_size(self, url: str) -> int | None:
            self.calls.append(url)
            return self.sizes.get(url)

    def test_hint_entries_still_get_an_exact_probe(self) -> None:
        url = BASE + "/aburner.7z"
        entry = ListingEntry(url, "aburner.7z", date(2026, 12, 1), "file", None,
                             886 * KIB, 512)
        sizer = self.Sizer({url: 907_392})
        result = sizer.fill_sizes([entry])
        self.assertEqual(sizer.calls, [url])
        self.assertEqual(result[0].size, 907_392)
        self.assertEqual(result[0].size_hint, 886 * KIB)  # hint kept beside the exact size

    def test_exact_entries_are_not_probed_again(self) -> None:
        url = BASE + "/a.7z"
        sizer = self.Sizer({})
        result = sizer.fill_sizes([ListingEntry(url, "a.7z", None, "file", 10)])
        self.assertEqual(sizer.calls, [])
        self.assertEqual(result[0].size, 10)


class CacheHintTests(unittest.TestCase):
    def test_hint_round_trips_and_old_caches_still_load(self) -> None:
        entries = [ListingEntry(BASE + "/a.7z", "a.7z", date(2026, 12, 1), "file", None,
                                886 * KIB, 512)]
        loaded = _entries_from_payload(_entries_to_payload(entries))
        self.assertEqual(loaded[0].size_hint, 886 * KIB)
        self.assertEqual(loaded[0].size_tolerance, 512)
        old = _entries_from_payload([{"url": BASE + "/b.7z", "name": "b.7z",
                                      "date": None, "kind": "file", "size": 5}])
        self.assertEqual((old[0].size, old[0].size_hint, old[0].size_tolerance), (5, None, 0))


def _local(size: int):
    from rdownloader.util import LocalStat
    return LocalStat(size, 0.0)


if __name__ == "__main__":
    unittest.main()
