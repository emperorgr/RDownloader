"""RetroRoms path mapping and legacy ``downloads/`` layout migration tests."""

from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.client import RDownloaderClient
from rdownloader.config import PART_META_SUFFIX, PART_SUFFIX, Options
from rdownloader.util import (LocalFileIndex, compare_stat, display_path_for,
                              local_path_for, path_in)

SITE_ROOT = "https://bda.retroroms.info/"
DOWNLOADS = "https://bda.retroroms.info/downloads/"
RAINE = "https://bda.retroroms.info/downloads/raine/"
FILE_RAINE = "https://bda.retroroms.info/downloads/raine/game.7z"
FILE_TOP = "https://bda.retroroms.info/downloads/top.7z"


class RetroRomsPathTests(unittest.TestCase):
    def test_site_root_scan_strips_downloads(self) -> None:
        self.assertEqual(local_path_for(FILE_RAINE, SITE_ROOT),
                         Path("raine", "game.7z"))
        self.assertEqual(local_path_for(FILE_TOP, SITE_ROOT), Path("top.7z"))
        self.assertEqual(display_path_for(FILE_RAINE, SITE_ROOT), "raine/game.7z")
        self.assertEqual(path_in(Path("out"), FILE_RAINE, SITE_ROOT),
                         Path("out", "raine", "game.7z"))

    def test_downloads_start_has_no_extra_root(self) -> None:
        self.assertEqual(local_path_for(FILE_RAINE, DOWNLOADS),
                         Path("raine", "game.7z"))
        self.assertEqual(display_path_for(FILE_RAINE, DOWNLOADS), "raine/game.7z")

    def test_nested_start_does_not_recreate_the_base_folder(self) -> None:
        self.assertEqual(local_path_for(FILE_RAINE, RAINE),
                         Path("game.7z"))
        self.assertEqual(display_path_for(FILE_RAINE, RAINE), "game.7z")

    def test_lolroms_mapping_is_unchanged(self) -> None:
        url = "https://lolroms.com/FLAC/Game.flac"
        self.assertEqual(local_path_for(url, "https://lolroms.com/"),
                         Path("FLAC", "Game.flac"))
        self.assertEqual(display_path_for(url, "https://lolroms.com/"),
                         "FLAC/Game.flac")


class LegacyLayoutMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.out = TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.output = Path(self.out.name)
        self.legacy = self.output / "downloads" / "raine" / "game.7z"
        self.target = self.output / "raine" / "game.7z"

    def _client(self, logs: list[str] | None = None) -> RDownloaderClient:
        client = RDownloaderClient(Options(output=self.output, workers=1,
                                           live_bar=False, quiet=True, timeout=10,
                                           log_cb=logs.append if logs is not None else None))
        client.start = SITE_ROOT
        return client

    def test_legacy_file_is_moved_and_not_downloaded_again(self) -> None:
        content = b"already-downloaded"
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_bytes(content)
        logs: list[str] = []

        result = self._client(logs).download_file(FILE_RAINE, known_size=len(content))

        self.assertEqual(result.status, "skipped")
        self.assertEqual(result.size, len(content))
        self.assertEqual(self.target.read_bytes(), content)
        self.assertFalse(self.legacy.exists())
        self.assertTrue(any("[migrate]" in line for line in logs), logs)

    def test_legacy_sidecars_are_moved(self) -> None:
        content = b"partial"
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_bytes(content)
        legacy_part = self.legacy.with_name(self.legacy.name + PART_SUFFIX)
        legacy_meta = self.legacy.with_name(self.legacy.name + PART_META_SUFFIX)
        legacy_part.write_bytes(b"part")
        legacy_meta.write_text("{}", encoding="utf-8")
        client = self._client()

        self.assertTrue(client._migrate_legacy_layout(FILE_RAINE, self.target))

        self.assertEqual(self.target.read_bytes(), content)
        self.assertEqual(self.target.with_name(self.target.name + PART_SUFFIX).read_bytes(),
                         b"part")
        self.assertTrue(self.target.with_name(self.target.name + PART_META_SUFFIX).exists())
        self.assertFalse(self.legacy.exists())
        self.assertFalse(legacy_part.exists())
        self.assertFalse(legacy_meta.exists())

    def test_legacy_layout_counts_as_existing_for_compare(self) -> None:
        content = b"x" * 10
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_bytes(content)
        client = self._client()

        legacy = client.legacy_layout_path(FILE_RAINE, self.target)
        self.assertEqual(legacy, self.legacy)
        info = LocalFileIndex().stat(legacy)
        self.assertIsNotNone(info)
        self.assertEqual(compare_stat(date(2030, 1, 1), len(content), info)[0],
                         "Current")
        self.assertEqual(compare_stat(date(2030, 1, 1), len(content) + 1, info)[0],
                         "Update")

    def test_existing_new_layout_is_not_overwritten(self) -> None:
        self.target.parent.mkdir(parents=True)
        self.target.write_bytes(b"new-file")
        self.legacy.parent.mkdir(parents=True)
        self.legacy.write_bytes(b"old-file")

        result = self._client().download_file(FILE_RAINE, known_size=len(b"new-file"))

        self.assertEqual(result.status, "skipped")
        self.assertEqual(self.target.read_bytes(), b"new-file")
        self.assertEqual(self.legacy.read_bytes(), b"old-file")


if __name__ == "__main__":
    unittest.main()
