"""Checksum manifest parsing and digest tests."""

from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.checksum import (
    ChecksumEntry,
    ChecksumError,
    ChecksumIndex,
    file_digest,
    verify_tree,
)

SHA256_ABC = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
MD5_ABC = "900150983cd24fb0d6963f7d28e17f72"
SHA1_ABC = "a9993e364706816aba3e25717850c26c9cd0d89d"
CRC32_ABC = "352441c2"


class DigestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "abc.bin"
        self.path.write_bytes(b"abc")

    def test_sha256(self) -> None:
        self.assertEqual(file_digest(self.path, "sha256"), SHA256_ABC)

    def test_md5_and_sha1(self) -> None:
        self.assertEqual(file_digest(self.path, "md5"), MD5_ABC)
        self.assertEqual(file_digest(self.path, "sha1"), SHA1_ABC)

    def test_crc32(self) -> None:
        self.assertEqual(file_digest(self.path, "crc32"), CRC32_ABC)

    def test_unknown_algorithm(self) -> None:
        with self.assertRaises(ChecksumError):
            file_digest(self.path, "not-a-hash")


class TextManifestTests(unittest.TestCase):
    def test_gnu_sha256sum(self) -> None:
        index = ChecksumIndex.parse(f"{SHA256_ABC}  Disc 1/Game.7z\n")
        self.assertEqual(index.lookup("Disc 1/Game.7z"),
                         ChecksumEntry("sha256", SHA256_ABC))

    def test_gnu_binary_marker(self) -> None:
        index = ChecksumIndex.parse(f"{SHA256_ABC} *Game.7z\n")
        self.assertEqual(index.lookup("Game.7z").algorithm, "sha256")

    def test_bsd_format(self) -> None:
        index = ChecksumIndex.parse(f"SHA256 (Game.7z) = {SHA256_ABC}\n")
        self.assertEqual(index.lookup("Game.7z").digest, SHA256_ABC)

    def test_csv_with_header_and_algorithm(self) -> None:
        text = f"path,hash,algorithm\nGame.7z,{MD5_ABC},md5\n"
        index = ChecksumIndex.parse(text)
        self.assertEqual(index.lookup("Game.7z"), ChecksumEntry("md5", MD5_ABC))

    def test_csv_without_algorithm_infers_from_length(self) -> None:
        index = ChecksumIndex.parse(f"Game.7z,{SHA1_ABC}\n")
        self.assertEqual(index.lookup("Game.7z").algorithm, "sha1")

    def test_algorithm_first_csv(self) -> None:
        index = ChecksumIndex.parse(f"crc32,{CRC32_ABC},Game.7z\n")
        self.assertEqual(index.lookup("Game.7z"), ChecksumEntry("crc32", CRC32_ABC))

    def test_tsv(self) -> None:
        index = ChecksumIndex.parse(f"Game.7z\t{SHA256_ABC}\n")
        self.assertEqual(index.lookup("Game.7z").digest, SHA256_ABC)

    def test_comments_and_blank_lines(self) -> None:
        text = f"# generated\n\n; another\n{SHA256_ABC}  Game.7z\n"
        self.assertEqual(len(ChecksumIndex.parse(text)), 1)

    def test_windows_separators_and_case(self) -> None:
        index = ChecksumIndex.parse(f"{SHA256_ABC}  Disc 1\\Game.7z\n")
        self.assertIsNotNone(index.lookup("disc 1/game.7z"))

    def test_url_and_percent_encoding(self) -> None:
        index = ChecksumIndex.parse(f"{SHA256_ABC}  Disc%201/Game%20(USA).7z\n")
        entry = index.lookup("", "https://host/Disc%201/Game%20(USA).7z")
        self.assertIsNotNone(entry)

    def test_unique_basename_fallback(self) -> None:
        index = ChecksumIndex.parse(f"{SHA256_ABC}  Other/Folder/Game.7z\n")
        self.assertIsNotNone(index.lookup("Different/Game.7z"))

    def test_ambiguous_basename_is_not_used(self) -> None:
        text = (f"{SHA256_ABC}  A/Game.7z\n"
                f"{MD5_ABC}  B/Game.7z\n")
        index = ChecksumIndex.parse(text)
        self.assertIsNone(index.lookup("C/Game.7z"))
        self.assertIsNotNone(index.lookup("A/Game.7z"))

    def test_empty_manifest_raises(self) -> None:
        with self.assertRaises(ChecksumError):
            ChecksumIndex.parse("# only comments\n")

    def test_unrecognised_lines_are_reported(self) -> None:
        with self.assertRaises(ChecksumError):
            ChecksumIndex.parse("not a checksum line\n")


class JsonManifestTests(unittest.TestCase):
    def test_files_map_with_algorithm(self) -> None:
        payload = json.dumps({"algorithm": "sha256", "files": {"Game.7z": SHA256_ABC}})
        index = ChecksumIndex.parse(payload)
        self.assertEqual(index.lookup("Game.7z"), ChecksumEntry("sha256", SHA256_ABC))

    def test_flat_map_infers_algorithm(self) -> None:
        index = ChecksumIndex.parse(json.dumps({"Game.7z": MD5_ABC}))
        self.assertEqual(index.lookup("Game.7z").algorithm, "md5")

    def test_list_of_records(self) -> None:
        payload = [{"path": "A/Game.7z", "sha1": SHA1_ABC},
                   {"url": "https://host/B.7z", "hash": CRC32_ABC}]
        index = ChecksumIndex.parse(json.dumps(payload))
        self.assertEqual(index.lookup("A/Game.7z").algorithm, "sha1")
        self.assertEqual(index.lookup("", "https://host/B.7z").algorithm, "crc32")

    def test_bad_json_raises(self) -> None:
        with self.assertRaises(ChecksumError):
            ChecksumIndex.parse("{not json")

    def test_empty_json_raises(self) -> None:
        with self.assertRaises(ChecksumError):
            ChecksumIndex.parse("{}")


class LoadTests(unittest.TestCase):
    def test_load_with_bom(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "sums.txt"
            path.write_text(f"\ufeff{SHA256_ABC}  Game.7z\n", encoding="utf-8")
            index = ChecksumIndex.load(path)
            self.assertEqual(index.lookup("Game.7z").digest, SHA256_ABC)

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(ChecksumError):
            ChecksumIndex.load(Path("does-not-exist.txt"))


class DigestMatchesHashlibTests(unittest.TestCase):
    def test_sha256_matches_hashlib(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "data.bin"
            path.write_bytes(b"hello world" * 1000)
            self.assertEqual(file_digest(path, "sha256"),
                             hashlib.sha256(b"hello world" * 1000).hexdigest())


DAT_SHA1 = f"""<?xml version="1.0"?>
<datafile>
  <header><name>Test DAT</name></header>
  <game name="Game (USA)">
    <rom name="Game (USA).nes" size="3" crc="{CRC32_ABC}" sha1="{SHA1_ABC}"/>
  </game>
  <game name="Crc Only">
    <rom name="Crc Only.bin" size="3" crc="{CRC32_ABC}"/>
  </game>
</datafile>
"""


class DatTests(unittest.TestCase):
    def test_text_dat_prefers_sha1(self) -> None:
        index = ChecksumIndex.parse(DAT_SHA1)
        self.assertEqual(index.lookup("Game (USA).nes"),
                         ChecksumEntry("sha1", SHA1_ABC))

    def test_text_dat_crc_fallback(self) -> None:
        index = ChecksumIndex.parse(DAT_SHA1)
        self.assertEqual(index.lookup("Crc Only.bin"),
                         ChecksumEntry("crc32", CRC32_ABC))

    def test_dat_file_is_sniffed_and_loaded(self) -> None:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "mame.dat"
            path.write_text(DAT_SHA1, encoding="utf-8")
            index = ChecksumIndex.load(path)
            self.assertEqual(index.lookup("Game (USA).nes").algorithm, "sha1")

    def test_empty_dat_raises(self) -> None:
        with self.assertRaises(ChecksumError):
            ChecksumIndex.parse("<datafile><header/></datafile>")


class VerifyTreeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "sub").mkdir()
        (self.root / "Good.7z").write_bytes(b"abc")
        (self.root / "sub" / "Bad.7z").write_bytes(b"abd")
        (self.root / "unknown.7z").write_bytes(b"zzz")

    def test_reports_ok_and_mismatch(self) -> None:
        index = ChecksumIndex({
            "Good.7z": ChecksumEntry("sha256", hashlib.sha256(b"abc").hexdigest()),
            "sub/Bad.7z": ChecksumEntry("md5", hashlib.md5(b"xyz").hexdigest()),
        })
        results = verify_tree(self.root, index)

        by_name = {result.relative: result for result in results}
        self.assertEqual(set(by_name), {"Good.7z", "sub/Bad.7z"})
        self.assertTrue(by_name["Good.7z"].ok)
        self.assertFalse(by_name["sub/Bad.7z"].ok)

    def test_progress_and_stop(self) -> None:
        index = ChecksumIndex({
            "Good.7z": ChecksumEntry("sha256", hashlib.sha256(b"abc").hexdigest()),
            "sub/Bad.7z": ChecksumEntry("sha256", hashlib.sha256(b"xyz").hexdigest()),
        })
        seen: list[int] = []
        results = verify_tree(self.root, index, progress=seen.append)
        self.assertEqual(seen[-1], len(results))

        stopped = verify_tree(self.root, index, stop_check=lambda: True)
        self.assertEqual(stopped, [])

    def test_missing_manifest_entries_are_reported(self) -> None:
        index = ChecksumIndex({
            "Good.7z": ChecksumEntry("sha256", hashlib.sha256(b"abc").hexdigest()),
            "Missing.7z": ChecksumEntry("crc32", "00000000"),
        })
        results = verify_tree(self.root, index)
        missing = [item for item in results if item.missing]
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0].relative, "Missing.7z")
        self.assertFalse(missing[0].ok)


if __name__ == "__main__":
    unittest.main()
