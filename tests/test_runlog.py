"""Run-manifest and diagnostics tests."""

from __future__ import annotations

import json
import logging
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.diagnostics import setup_logging
from rdownloader.runlog import RUN_DIR, RunManifest


class RunManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "roms"

    def test_items_and_counts_are_saved(self) -> None:
        manifest = RunManifest(self.output, "https://source.invalid/A")
        manifest.add("https://x/a.7z", "downloaded", str(self.output / "a.7z"), 10)
        manifest.add("https://x/b.7z", "failed", error="timeout")
        path = manifest.finish()

        self.assertIsNotNone(path)
        assert path is not None
        self.assertEqual(path.parent, self.output / RUN_DIR)
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["base_url"], "https://source.invalid/A")
        self.assertEqual(payload["counts"], {"downloaded": 1, "failed": 1})
        self.assertEqual(len(payload["items"]), 2)
        self.assertEqual(payload["items"][1]["error"], "timeout")

    def test_unwritable_output_returns_none(self) -> None:
        blocker = Path(self.tmp.name) / "blocked"
        blocker.write_text("file, not folder", encoding="utf-8")
        manifest = RunManifest(blocker)
        self.assertIsNone(manifest.finish())


class DiagnosticsTests(unittest.TestCase):
    def test_logging_writes_to_rotating_file(self) -> None:
        logger = logging.getLogger("rdownloader")
        existing = list(logger.handlers)
        folder = TemporaryDirectory()
        try:
            path = setup_logging(Path(folder.name))
            logger.info("diagnostics test line")
            for handler in logger.handlers:
                handler.flush()
            self.assertTrue(path.exists())
            self.assertIn("diagnostics test line",
                          path.read_text(encoding="utf-8"))
            for handler in list(logger.handlers):
                if handler not in existing:
                    logger.removeHandler(handler)
                    handler.close()
        finally:
            folder.cleanup()


if __name__ == "__main__":
    unittest.main()
