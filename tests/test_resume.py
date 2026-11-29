"""Persisted download-queue tests."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.resume import clear_queue, load_queue, save_queue

URL_A = "https://source.invalid/A/a.7z"
URL_B = "https://source.invalid/B/b.7z"


class ResumeQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "queue.json"

    def test_round_trip(self) -> None:
        self.assertTrue(save_queue(
            self.path, urls=[URL_A, URL_B], overwrite=[URL_B],
            targets={URL_A: "D:/roms/a.7z", URL_B: None},
            base_url="https://source.invalid", output="D:/roms",
            checksum_manifest="sums.txt", limit_rate="512",
            registry_dir="D:/roms"))
        data = load_queue(self.path)
        assert data is not None
        self.assertEqual(data["urls"], [URL_A, URL_B])
        self.assertEqual(data["overwrite"], {URL_B})
        self.assertEqual(data["targets"][URL_A], "D:/roms/a.7z")
        self.assertIsNone(data["targets"][URL_B])
        self.assertEqual(data["checksum_manifest"], "sums.txt")
        self.assertEqual(data["limit_rate"], "512")
        self.assertEqual(data["registry_dir"], "D:/roms")
        self.assertTrue(data["created"])

    def test_clear(self) -> None:
        save_queue(self.path, urls=[URL_A])
        self.assertTrue(clear_queue(self.path))
        self.assertFalse(clear_queue(self.path))
        self.assertIsNone(load_queue(self.path))

    def test_invalid_json(self) -> None:
        self.path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(load_queue(self.path))

    def test_wrong_version(self) -> None:
        self.path.write_text(json.dumps({"version": 99, "urls": [URL_A]}),
                             encoding="utf-8")
        self.assertIsNone(load_queue(self.path))

    def test_empty_url_list(self) -> None:
        self.path.write_text(json.dumps({"version": 1, "urls": []}),
                             encoding="utf-8")
        self.assertIsNone(load_queue(self.path))


if __name__ == "__main__":
    unittest.main()
