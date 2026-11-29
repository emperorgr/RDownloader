"""Rolling 24-hour allowance tests (fake clock)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.limits import DailyLimits, parse_usage_text


class FakeClock:
    def __init__(self, now: float = 1_700_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class DailyLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "limits.json"
        self.clock = FakeClock()
        self.limits = DailyLimits(self.path, clock=self.clock)

    def test_counts_and_remaining(self) -> None:
        for _ in range(3):
            self.limits.record("retroroms")
        self.assertEqual(self.limits.used("retroroms"), 3)
        self.assertEqual(self.limits.remaining("retroroms", 100), 97)

    def test_rolling_window(self) -> None:
        self.limits.record("retroroms", 2)
        self.clock.advance(23 * 3600)
        self.assertEqual(self.limits.used("retroroms"), 2)
        self.clock.advance(2 * 3600)
        self.assertEqual(self.limits.used("retroroms"), 0)

    def test_sites_are_independent(self) -> None:
        self.limits.record("retroroms")
        self.limits.record("other", 4)
        self.assertEqual(self.limits.used("retroroms"), 1)
        self.assertEqual(self.limits.used("other"), 4)

    def test_unlimited_has_no_remaining_value(self) -> None:
        self.assertEqual(self.limits.remaining("retroroms", 0), 0)

    def test_clear(self) -> None:
        self.limits.record("retroroms", 2)
        self.limits.clear("retroroms")
        self.assertEqual(self.limits.used("retroroms"), 0)

    def test_corrupt_file_starts_empty(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.limits.used("retroroms"), 0)
        self.limits.record("retroroms")
        self.assertEqual(self.limits.used("retroroms"), 1)

    def test_file_is_pruned_on_record(self) -> None:
        self.path.write_text(json.dumps({
            "version": 1,
            "events": {"retroroms": [1.0, 2.0]},
        }), encoding="utf-8")
        self.limits.record("retroroms")
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["events"]["retroroms"]), 1)

    def test_set_used_replaces_the_local_count(self) -> None:
        self.limits.record("retroroms", 5)
        self.limits.set_used("retroroms", 10)
        self.assertEqual(self.limits.used("retroroms"), 10)
        self.limits.record("retroroms")
        self.assertEqual(self.limits.used("retroroms"), 11)


class UsageTextTests(unittest.TestCase):
    def test_common_phrasings(self) -> None:
        for text in (
            "10 of 100 files in the last 24 hours",
            "You have used 10 / 100 files in the last 24 hours.",
            "10 files out of 100 in the last 24 hours",
            "Usage: 10 of 100 files in the last 24 hrs",
            "10 of 100 downloads in the last 24 hours",
        ):
            self.assertEqual(parse_usage_text(text), (10, 100), text)

    def test_requires_the_24_hour_window(self) -> None:
        self.assertIsNone(parse_usage_text("10 of 100 files"))
        self.assertIsNone(parse_usage_text("10 of 100 files in the last 7 days"))

    def test_no_numbers(self) -> None:
        self.assertIsNone(parse_usage_text("no usage information"))
        self.assertIsNone(parse_usage_text(""))


if __name__ == "__main__":
    unittest.main()
