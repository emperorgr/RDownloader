"""Typed download plan and outcome tests."""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.client import RDownloaderClient
from rdownloader.config import Options
from rdownloader.plan import DownloadOutcome, DownloadPlan

URL = "https://host.test/root/a.7z"


class PlanTests(unittest.TestCase):
    def test_plan_and_outcome_fields(self) -> None:
        plan = DownloadPlan(URL, Path("root/a.7z"), 42)
        self.assertEqual((plan.url, plan.dest, plan.expected_size),
                         (URL, Path("root/a.7z"), 42))

        outcome = DownloadOutcome(plan.url, plan.dest, plan.expected_size,
                                  "downloaded")
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.error, "")

        failure = DownloadOutcome(plan.url, plan.dest, plan.expected_size,
                                  "failed", "boom")
        self.assertFalse(failure.ok)
        self.assertEqual(failure.error, "boom")

        with self.assertRaises(FrozenInstanceError):
            plan.url = "changed"  # type: ignore[misc]

    def test_client_builds_plan_from_target_path(self) -> None:
        out = TemporaryDirectory()
        self.addCleanup(out.cleanup)
        client = RDownloaderClient(Options(output=Path(out.name), quiet=True))
        client.start = "https://host.test/root"

        plan = client.plan_download(URL, known_size=7)

        self.assertEqual(plan.url, URL)
        self.assertEqual(plan.dest, Path(out.name) / "root" / "a.7z")
        self.assertEqual(plan.expected_size, 7)


if __name__ == "__main__":
    unittest.main()
