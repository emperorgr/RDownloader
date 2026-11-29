"""Content signatures for zip archives (headless, stdlib only)."""

from __future__ import annotations

import io
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from rdownloader import archive_sig as sig
from rdownloader.archive_sig import (BytesSource, DIFFERENT, IDENTICAL,
                                     SignatureCache, compare_pair,
                                     is_archive_pair, is_7z_pair,
                                     signature_from_file, signature_from_source,
                                     signature_from_url)
from rdownloader.client import RDownloaderClient
from rdownloader.config import Options

from .test_archive_sig import RangeServer

ALPHA = b"alpha line\n" * 40
BETA = bytes(range(256)) * 4
GAMMA = b"gamma\n"


def build_zip(entries, *, compression=zipfile.ZIP_DEFLATED,
              level: int | None = None) -> bytes:
    """Build a zip from ``(name, bytes)``; ``None`` data makes a directory."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=compression,
                         compresslevel=level) as archive:
        for name, data in entries:
            if data is None:
                archive.writestr(name.rstrip("/") + "/", b"")
            else:
                archive.writestr(name, data)
    return buffer.getvalue()


def _write(root: Path, name: str, data: bytes) -> Path:
    path = root / name
    path.write_bytes(data)
    return path


def _promote_first_entry_to_zip64(data: bytes) -> bytes:
    """Rewrite the first central entry to use a ZIP64 size extra field."""
    eocd = data.rfind(sig.ZIP_EOCD_SIGNATURE)
    cd_size, cd_offset = struct.unpack_from("<II", data, eocd + 12)
    directory = bytearray(data[cd_offset:cd_offset + cd_size])
    if directory[:4] != sig.ZIP_CENTRAL_SIGNATURE:
        raise AssertionError("no central directory")
    real_size = struct.unpack_from("<I", directory, 24)[0]
    name_len, extra_len = struct.unpack_from("<HH", directory, 28)
    extra_end = 46 + name_len + extra_len
    struct.pack_into("<I", directory, 24, 0xFFFFFFFF)
    extra = struct.pack("<HHQ", 0x0001, 8, real_size)
    directory[extra_end:extra_end] = extra
    struct.pack_into("<H", directory, 30, extra_len + len(extra))
    eocd_bytes = bytearray(data[eocd:eocd + sig.ZIP_EOCD_SIZE])
    struct.pack_into("<I", eocd_bytes, 12, len(directory))
    return data[:cd_offset] + bytes(directory) + bytes(eocd_bytes)


def _add_zip64_eocd(data: bytes) -> bytes:
    """Append a ZIP64 EOCD record/locator and sentinel the classic EOCD."""
    eocd = data.rfind(sig.ZIP_EOCD_SIGNATURE)
    body = data[:eocd]
    (_disk, _cd_disk, _entries_disk, count, cd_size,
     cd_offset, _comment_len) = struct.unpack_from("<4H2IH", data, eocd + 4)
    zip64_offset = len(body)
    record = (sig.ZIP64_EOCD_SIGNATURE
              + struct.pack("<QHHIIQQQQ", 44, 45, 45, 0, 0,
                            count, count, cd_size, cd_offset))
    locator = (sig.ZIP64_LOCATOR_SIGNATURE
               + struct.pack("<IQI", 0, zip64_offset, 1))
    classic = (sig.ZIP_EOCD_SIGNATURE
               + struct.pack("<4H2IH", 0, 0, 0xFFFF, 0xFFFF,
                             0xFFFFFFFF, 0xFFFFFFFF, 0))
    return body + record + locator + classic


def _client() -> RDownloaderClient:
    return RDownloaderClient(Options(quiet=True))


class _ZipRangeServer(RangeServer):
    @property
    def url(self) -> str:
        return super().url[:-3] + ".zip"


class ZipSignatureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_compression_and_entry_order_do_not_change_the_signature(self) -> None:
        stored = build_zip([("a.txt", ALPHA), ("b.bin", BETA), ("sub/c.txt", GAMMA)],
                           compression=zipfile.ZIP_STORED)
        deflated = build_zip([("sub/c.txt", GAMMA), ("b.bin", BETA), ("a.txt", ALPHA)],
                             compression=zipfile.ZIP_DEFLATED, level=1)
        self.assertNotEqual(stored, deflated)
        first = signature_from_source(BytesSource(stored))
        second = signature_from_source(BytesSource(deflated))
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertEqual([name for name, _size, _crc in first.members],
                         ["a.txt", "b.bin", "sub/c.txt"])
        crcs = {name: crc for name, _size, crc in first.members}
        self.assertEqual(crcs["a.txt"], zlib.crc32(ALPHA) & 0xFFFFFFFF)
        self.assertEqual(crcs["b.bin"], zlib.crc32(BETA) & 0xFFFFFFFF)
        self.assertTrue(all(crc is not None for _n, _s, crc in first.members))

    def test_different_contents_and_members_give_different_signatures(self) -> None:
        base = signature_from_source(BytesSource(build_zip(
            [("a.txt", ALPHA), ("b.bin", BETA)])))
        changed = signature_from_source(BytesSource(build_zip(
            [("a.txt", ALPHA + b"x"), ("b.bin", BETA)])))
        extra = signature_from_source(BytesSource(build_zip(
            [("a.txt", ALPHA), ("b.bin", BETA), ("c.txt", GAMMA)])))
        self.assertNotEqual(base.digest, changed.digest)
        self.assertNotEqual(base.digest, extra.digest)
        self.assertNotEqual(base.members[0][2], changed.members[0][2])

    def test_local_zip_uses_the_same_signature(self) -> None:
        data = build_zip([("a.txt", ALPHA), ("b.bin", BETA)])
        path = _write(self.root, "local.zip", data)
        self.assertEqual(signature_from_file(path),
                         signature_from_source(BytesSource(data)))

    def test_empty_zip_has_no_members(self) -> None:
        result = signature_from_source(BytesSource(build_zip([])))
        self.assertIsNotNone(result)
        self.assertEqual(result.members, ())

    def test_directories_are_skipped_and_empty_files_kept(self) -> None:
        data = build_zip([("dir", None), ("dir/a.txt", b""), ("real.txt", GAMMA)])
        result = signature_from_source(BytesSource(data))
        self.assertEqual([name for name, _size, _crc in result.members],
                         ["dir/a.txt", "real.txt"])
        self.assertEqual(result.members[0][1:], (0, 0))

    def test_utf8_names_are_decoded(self) -> None:
        data = build_zip([("caf\u00e9/\u00df.txt", b"hello")])
        result = signature_from_source(BytesSource(data))
        self.assertEqual(result.members[0][0], "caf\u00e9/\u00df.txt")

    def test_zip64_extra_field_for_uncompressed_size(self) -> None:
        data = build_zip([("a.txt", ALPHA), ("b.txt", GAMMA)])
        promoted = _promote_first_entry_to_zip64(data)
        self.assertNotEqual(promoted, data)
        self.assertEqual(signature_from_source(BytesSource(promoted)),
                         signature_from_source(BytesSource(data)))

    def test_zip64_end_of_central_directory_locator(self) -> None:
        data = build_zip([("a.txt", ALPHA), ("b.txt", GAMMA)])
        promoted = _add_zip64_eocd(data)
        self.assertNotEqual(promoted, data)
        self.assertEqual(signature_from_source(BytesSource(promoted)),
                         signature_from_source(BytesSource(data)))

    def test_unreadable_zip_returns_none(self) -> None:
        self.assertIsNone(signature_from_source(BytesSource(
            sig.ZIP_LOCAL_SIGNATURE + b"x" * 200)))
        self.assertIsNone(signature_from_source(BytesSource(b"PK")))

    def test_archive_pairs_never_cross_types(self) -> None:
        self.assertTrue(is_archive_pair("a/Game.WHATEVER.ZIP", "https://h/Game.zip"))
        self.assertTrue(is_archive_pair("a/Game.7z", "https://h/Game.7Z"))
        self.assertFalse(is_archive_pair("a/Game.zip", "https://h/Game.7z"))
        self.assertFalse(is_archive_pair("a/Game.7z", "https://h/Game.zip"))
        self.assertFalse(is_archive_pair("a/Game.rar", "https://h/Game.rar"))
        self.assertTrue(is_7z_pair("a/Game.7Z", "https://h/Game.7z"))


class RemoteZipTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_remote_zip_signature_matches_a_repacked_local_zip(self) -> None:
        local_data = build_zip([("a.txt", ALPHA), ("b.bin", BETA), ("c.txt", GAMMA)],
                               compression=zipfile.ZIP_STORED)
        remote_data = build_zip([("c.txt", GAMMA), ("a.txt", ALPHA), ("b.bin", BETA)],
                                compression=zipfile.ZIP_DEFLATED, level=9)
        local = _write(self.root, "game.zip", local_data)
        with _ZipRangeServer(remote_data) as server:
            result = signature_from_url(_client(), server.url, len(remote_data))
            self.assertLessEqual(len(server.requests), sig.MAX_RANGE_REQUESTS)
        self.assertEqual(result, signature_from_file(local))

    def test_compare_pair_treats_repacked_zip_as_identical(self) -> None:
        local = _write(self.root, "game.zip", build_zip(
            [("a.txt", ALPHA), ("b.bin", BETA)]))
        remote = build_zip([("b.bin", BETA), ("a.txt", ALPHA)],
                           compression=zipfile.ZIP_DEFLATED, level=1)
        cache = SignatureCache(self.root / "cache.json")
        with _ZipRangeServer(remote) as server:
            outcome = compare_pair(_client(), cache, remote_url=server.url,
                                   remote_size=len(remote), remote_date=None,
                                   local_path=local)
        self.assertEqual(outcome, IDENTICAL)

    def test_changed_remote_zip_is_different(self) -> None:
        local = _write(self.root, "game.zip", build_zip(
            [("a.txt", ALPHA), ("b.bin", BETA)]))
        remote = build_zip([("a.txt", ALPHA + b"changed"), ("b.bin", BETA)])
        cache = SignatureCache(self.root / "cache.json")
        with _ZipRangeServer(remote) as server:
            outcome = compare_pair(_client(), cache, remote_url=server.url,
                                   remote_size=len(remote), remote_date=None,
                                   local_path=local)
        self.assertEqual(outcome, DIFFERENT)


if __name__ == "__main__":
    unittest.main()
