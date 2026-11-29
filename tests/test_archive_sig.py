"""Content signatures for 7z archives, the content check and its cache (headless)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import tempfile
import threading
import time
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from rdownloader import archive_sig as sig
from rdownloader import content_check as cc
from rdownloader.archive_sig import (BytesSource, DIFFERENT, IDENTICAL,
                                     SignatureCache, UNREADABLE, compare_pair,
                                     content_cache_path, is_7z_pair,
                                     same_content, signature_from_file,
                                     signature_from_source, signature_from_url)
from rdownloader.client import RDownloaderClient
from rdownloader.config import Options
from rdownloader.localmatch import resolve_local_file
from rdownloader.selection import ACTION_ALL, ACTION_UPDATES, urls_for_action
from rdownloader.util import CURRENT, NEW, UPDATE, LocalFileIndex, compare_stat

try:  # py7zr builds fixtures in the test environment; tests skip without it
    import py7zr
except ImportError:  # pragma: no cover - depends on the environment
    py7zr = None

DATA = Path(__file__).resolve().parent / "data"
BASE = DATA / "sample_base_lzma2.7z"
REPACKED = DATA / "sample_repacked_lzma1.7z"
CHANGED = DATA / "sample_changed_byte.7z"
EXTRA = DATA / "sample_extra_member.7z"

ALPHA = b"alpha line\n" * 40
BETA = bytes(range(256)) * 4
GAMMA = b"gamma\n"


# --------------------------------------------------------------------------- #
# Hand-built 7z archives (plain header, Copy coder).
# --------------------------------------------------------------------------- #
def _num(value: int) -> bytes:
    if value < 0x80:
        return bytes([value])
    return b"\xff" + struct.pack("<Q", value)  # eight-byte form


def _bits(flags: list[bool]) -> bytes:
    out = bytearray((len(flags) + 7) // 8)
    for index, flag in enumerate(flags):
        if flag:
            out[index // 8] |= 0x80 >> (index % 8)
    return bytes(out)


def build_plain_7z(entries, *, trailing: bytes = b"", after: bytes = b"") -> bytes:
    """Build a 7z with a plain header. Entries: (name, bytes | b"" | None).

    ``None`` is a directory, ``b""`` an empty file. *trailing* sits between the
    packed data and the header; *after* sits behind the header.
    """
    streams = [data for _name, data in entries if data]
    packed = b"".join(streams)
    header = bytearray([0x01])  # kHeader
    if streams:
        header += bytes([0x04, 0x06]) + _num(0) + _num(1)
        header += bytes([0x09]) + _num(len(packed)) + bytes([0x00])
        header += bytes([0x07, 0x0B]) + _num(1) + bytes([0x00])
        header += _num(1) + bytes([0x01, 0x00])          # one coder: Copy
        header += bytes([0x0C]) + _num(len(packed)) + bytes([0x00])
        header += bytes([0x08, 0x0D]) + _num(len(streams))
        if len(streams) > 1:
            header += bytes([0x09]) + b"".join(_num(len(d)) for d in streams[:-1])
        header += bytes([0x0A, 0x01])
        header += b"".join(struct.pack("<I", zlib.crc32(d) & 0xFFFFFFFF)
                           for d in streams)
        header += bytes([0x00, 0x00])                    # end substreams, streams
    header += bytes([0x05]) + _num(len(entries))
    empty = [not data for _name, data in entries]
    if any(empty):
        flags = _bits(empty)
        header += bytes([0x0E]) + _num(len(flags)) + flags
        empty_files = [data == b"" for _name, data in entries if not data]
        file_flags = _bits(empty_files)
        header += bytes([0x0F]) + _num(len(file_flags)) + file_flags
    names = b"".join(name.encode("utf-16-le") + b"\x00\x00" for name, _d in entries)
    header += bytes([0x11]) + _num(len(names) + 1) + b"\x00" + names
    header += bytes([0x00, 0x00])                        # end files, end header

    start = struct.pack("<QQI", len(packed) + len(trailing), len(header),
                        zlib.crc32(bytes(header)) & 0xFFFFFFFF)
    signature = (b"7z\xbc\xaf\x27\x1c\x00\x04"
                 + struct.pack("<I", zlib.crc32(start) & 0xFFFFFFFF) + start)
    return signature + packed + trailing + bytes(header) + after


SAMPLE_ENTRIES = [("a.txt", ALPHA), ("b.bin", BETA), ("sub/c.txt", GAMMA)]


def _sample_signature():
    return signature_from_file(BASE)


# --------------------------------------------------------------------------- #
# Range server: serves one payload, counts requests, can ignore Range.
# --------------------------------------------------------------------------- #
class _RangeHandler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: ANN002
        return

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.payload)))
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        server = self.server
        server.range_headers.append(self.headers.get("Range"))
        data = server.payload
        header = self.headers.get("Range") or ""
        if header.startswith("bytes=") and not server.ignore_range:
            first, _sep, last = header[len("bytes="):].partition("-")
            start = int(first)
            end = min(int(last) if last else len(data) - 1, len(data) - 1)
            body = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class RangeServer:
    def __init__(self, payload: bytes, *, ignore_range: bool = False) -> None:
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
        self._httpd.payload = payload
        self._httpd.ignore_range = ignore_range
        self._httpd.range_headers = []
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}/archive.7z"

    @property
    def requests(self) -> list[str | None]:
        return self._httpd.range_headers

    def __enter__(self) -> RangeServer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _client() -> RDownloaderClient:
    return RDownloaderClient(Options(quiet=True))


# --------------------------------------------------------------------------- #
class ReaderTests(unittest.TestCase):
    def test_number_eight_byte_form(self) -> None:
        reader = sig._Reader(b"\xff" + struct.pack("<Q", 5000))
        self.assertEqual(reader.number(), 5000)

    def test_number_two_byte_form(self) -> None:
        reader = sig._Reader(bytes([0x81, 0x23]))
        self.assertEqual(reader.number(), 0x123)

    def test_plain_copy_archive_lists_members(self) -> None:
        data = build_plain_7z([("a.txt", ALPHA), ("dir", None), ("empty.txt", b""),
                               ("x y/ß.txt", b"hello")])
        result = signature_from_source(BytesSource(data))
        self.assertIsNotNone(result)
        self.assertEqual(result.members, (
            ("a.txt", len(ALPHA), zlib.crc32(ALPHA) & 0xFFFFFFFF),
            ("empty.txt", 0, 0),
            ("x y/ß.txt", 5, zlib.crc32(b"hello") & 0xFFFFFFFF),
        ))

    def test_plain_copy_archive_matches_lzma_fixture(self) -> None:
        plain = signature_from_source(BytesSource(build_plain_7z(SAMPLE_ENTRIES)))
        self.assertIsNotNone(plain)
        self.assertTrue(same_content(plain, _sample_signature()))

    def test_digest_is_stable_and_short(self) -> None:
        first = _sample_signature()
        self.assertEqual(len(first.digest), sig.DIGEST_LENGTH)
        expected = hashlib.sha1("\n".join(
            f"{name}\t{size}\t{crc:08x}" for name, size, crc in first.members
        ).encode("utf-8")).hexdigest()[:sig.DIGEST_LENGTH]
        self.assertEqual(first.digest, expected)


@unittest.skipIf(py7zr is None, "py7zr is not installed")
class PyFixtureTests(unittest.TestCase):
    def test_members_agree_with_py7zr(self) -> None:
        for path in (BASE, REPACKED, CHANGED, EXTRA):
            with self.subTest(path=path.name):
                ours = signature_from_file(path)
                with py7zr.SevenZipFile(path) as archive:
                    theirs = sorted((item.filename, item.uncompressed, item.crc32)
                                    for item in archive.list() if not item.is_directory)
                self.assertEqual(sorted(ours.members), theirs)

    def test_generated_encrypted_archive_is_unreadable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, "src.txt")
            source.write_bytes(ALPHA)
            target = Path(tmp, "locked.7z")
            with py7zr.SevenZipFile(target, "w", password="secret",
                                    header_encryption=True) as archive:
                archive.write(source, "src.txt")
            self.assertIsNone(signature_from_file(target))


class RepackFixtureTests(unittest.TestCase):
    def test_repacked_container_differs_but_content_is_equal(self) -> None:
        self.assertNotEqual(BASE.stat().st_size, REPACKED.stat().st_size)
        base = signature_from_file(BASE)
        repacked = signature_from_file(REPACKED)
        self.assertIsNotNone(base)
        self.assertEqual(base.members, repacked.members)
        self.assertTrue(same_content(base, repacked))

    def test_one_changed_byte_is_different(self) -> None:
        base = signature_from_file(BASE)
        changed = signature_from_file(CHANGED)
        self.assertIsNotNone(changed)
        self.assertFalse(same_content(base, changed))
        self.assertNotEqual([m[2] for m in base.members], [m[2] for m in changed.members])

    def test_extra_member_is_different(self) -> None:
        base = signature_from_file(BASE)
        extra = signature_from_file(EXTRA)
        self.assertFalse(same_content(base, extra))
        self.assertIn("d.txt", [m[0] for m in extra.members])


class RejectionTests(unittest.TestCase):
    def test_not_a_7z_returns_none(self) -> None:
        self.assertIsNone(signature_from_source(BytesSource(b"PK\x03\x04" + b"x" * 200)))

    def test_too_small_returns_none(self) -> None:
        self.assertIsNone(signature_from_source(BytesSource(b"7z\xbc\xaf\x27\x1c")))

    def test_truncated_archive_returns_none(self) -> None:
        data = BASE.read_bytes()
        self.assertIsNone(signature_from_source(BytesSource(data[:-5])))
        self.assertIsNone(signature_from_source(BytesSource(data[:40])))

    def test_corrupt_header_crc_returns_none(self) -> None:
        data = bytearray(BASE.read_bytes())
        data[-3] ^= 0xFF
        self.assertIsNone(signature_from_source(BytesSource(bytes(data))))

    def test_corrupt_start_header_returns_none(self) -> None:
        data = bytearray(BASE.read_bytes())
        data[13] ^= 0x01
        self.assertIsNone(signature_from_source(BytesSource(bytes(data))))

    def test_corrupt_encoded_header_stream_returns_none(self) -> None:
        data = bytearray(BASE.read_bytes())
        next_offset = struct.unpack("<Q", bytes(data[12:20]))[0]
        data[32 + next_offset - 4] ^= 0xA5  # inside the packed (encoded) header
        self.assertIsNone(signature_from_source(BytesSource(bytes(data))))

    def test_bytes_source_refuses_reads_past_the_end(self) -> None:
        source = BytesSource(b"abc")
        with self.assertRaises(Exception):
            source.read_at(2, 5)

    def test_signature_from_file_missing_returns_none(self) -> None:
        self.assertIsNone(signature_from_file(Path(tempfile.gettempdir(),
                                                   "rd-missing-archive.7z")))

    def test_is_7z_pair_is_case_insensitive(self) -> None:
        self.assertTrue(is_7z_pair("C:/x/Game.7Z", "https://h/dir/Game.7z"))
        self.assertFalse(is_7z_pair("C:/x/Game.zip", "https://h/dir/Game.7z"))
        self.assertFalse(is_7z_pair("C:/x/Game.7z", "https://h/dir/Game.zip?x=.7z"))


class RemoteReaderTests(unittest.TestCase):
    def test_small_archive_needs_two_requests_and_matches_local(self) -> None:
        payload = BASE.read_bytes()
        with RangeServer(payload) as server:
            result = signature_from_url(_client(), server.url, len(payload))
            self.assertLessEqual(len(server.requests), 3)
        self.assertTrue(same_content(result, _sample_signature()))

    def test_header_in_tail_uses_two_requests(self) -> None:
        payload = build_plain_7z([("big.bin", bytes(range(256)) * 900)])
        self.assertGreater(len(payload), 200_000)
        with RangeServer(payload) as server:
            result = signature_from_url(_client(), server.url, len(payload))
            self.assertEqual(len(server.requests), 2)
        self.assertEqual(result, signature_from_source(BytesSource(payload)))

    def test_header_outside_tail_uses_third_request(self) -> None:
        payload = build_plain_7z(SAMPLE_ENTRIES, after=b"\x00" * (100 * 1024))
        with RangeServer(payload) as server:
            result = signature_from_url(_client(), server.url, len(payload))
            self.assertEqual(len(server.requests), 3)
        self.assertEqual(result, signature_from_source(BytesSource(payload)))

    def test_never_more_than_three_requests(self) -> None:
        payload = build_plain_7z(SAMPLE_ENTRIES, after=b"\x00" * (400 * 1024))
        with RangeServer(payload) as server:
            signature_from_url(_client(), server.url, len(payload))
            self.assertLessEqual(len(server.requests), sig.MAX_RANGE_REQUESTS)

    def test_server_ignoring_range_for_large_file_returns_none(self) -> None:
        payload = build_plain_7z([("big.bin", bytes(range(256)) * 2000)])
        self.assertGreater(len(payload), sig.SMALL_WHOLE_FILE)
        with RangeServer(payload, ignore_range=True) as server:
            self.assertIsNone(signature_from_url(_client(), server.url, len(payload)))
            self.assertEqual(len(server.requests), 1)

    def test_server_ignoring_range_for_small_file_still_works(self) -> None:
        payload = BASE.read_bytes()
        with RangeServer(payload, ignore_range=True) as server:
            result = signature_from_url(_client(), server.url, len(payload))
        self.assertTrue(same_content(result, _sample_signature()))

    def test_size_mismatch_with_remote_returns_none(self) -> None:
        payload = BASE.read_bytes()
        with RangeServer(payload) as server:
            self.assertIsNone(signature_from_url(_client(), server.url, len(payload) + 7))

    def test_unknown_remote_size_makes_no_request(self) -> None:
        with RangeServer(BASE.read_bytes()) as server:
            self.assertIsNone(signature_from_url(_client(), server.url, None))
            self.assertEqual(server.requests, [])


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_cache_path_is_hashed_start_url(self) -> None:
        path = content_cache_path(self.root, "https://example.invalid/fbneo/")
        digest = hashlib.sha1(b"https://example.invalid/fbneo/").hexdigest()
        self.assertEqual(path, self.root / "content" / f"{digest}.json")

    def test_round_trip_and_unreadable_marker(self) -> None:
        cache = SignatureCache(self.root / "c.json")
        cache.put("k1", _sample_signature())
        cache.put("k2", None)
        self.assertEqual(cache.get("k1"), (True, _sample_signature()))
        self.assertEqual(cache.get("k2"), (True, None))
        self.assertEqual(cache.get("missing"), (False, None))
        cache.flush()
        reloaded = SignatureCache(self.root / "c.json")
        self.assertEqual(reloaded.get("k1"), (True, _sample_signature()))
        self.assertEqual(reloaded.get("k2"), (True, None))

    def test_corrupt_file_is_ignored(self) -> None:
        path = self.root / "c.json"
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(len(SignatureCache(path)), 0)

    def test_wrong_version_is_ignored(self) -> None:
        path = self.root / "c.json"
        path.write_text(json.dumps({"version": 99, "entries": {"k": {"unreadable": True}}}),
                        encoding="utf-8")
        self.assertEqual(len(SignatureCache(path)), 0)

    def test_malformed_entry_is_treated_as_missing(self) -> None:
        path = self.root / "c.json"
        path.write_text(json.dumps({"version": 1, "entries": {"k": {"members": "x"}}}),
                        encoding="utf-8")
        self.assertEqual(SignatureCache(path).get("k"), (False, None))

    def test_writes_in_batches_of_500(self) -> None:
        path = self.root / "content" / "batch.json"
        cache = SignatureCache(path)
        for index in range(sig.CACHE_BATCH - 1):
            cache.put(f"k{index}", None)
        self.assertFalse(path.exists())
        cache.put("last", None)
        self.assertTrue(path.exists())
        self.assertEqual(len(json.loads(path.read_text(encoding="utf-8"))["entries"]),
                         sig.CACHE_BATCH)

    def test_flush_writes_pending_entries(self) -> None:
        path = self.root / "pending.json"
        cache = SignatureCache(path)
        cache.put("only", None)
        cache.flush()
        self.assertIn("only", json.loads(path.read_text(encoding="utf-8"))["entries"])

    def test_compare_pair_never_recomputes_cached_signatures(self) -> None:
        local = self.root / "local.7z"
        shutil.copyfile(REPACKED, local)
        cache = SignatureCache(self.root / "c.json")
        url = "https://example.invalid/archive.7z"
        remote_bytes = BASE.read_bytes()
        with mock.patch.object(sig, "signature_from_url",
                               wraps=lambda *a, **k: signature_from_source(
                                   BytesSource(remote_bytes))) as remote_mock, \
                mock.patch.object(sig, "signature_from_file",
                                  wraps=signature_from_file) as local_mock:
            first = compare_pair(None, cache, remote_url=url,
                                 remote_size=len(remote_bytes), remote_date="2025-01-02",
                                 local_path=local)
            second = compare_pair(None, cache, remote_url=url,
                                  remote_size=len(remote_bytes), remote_date="2025-01-02",
                                  local_path=local)
        self.assertEqual((first, second), (IDENTICAL, IDENTICAL))
        self.assertEqual(remote_mock.call_count, 1)
        self.assertEqual(local_mock.call_count, 1)

    def test_changed_local_mtime_is_recomputed(self) -> None:
        local = self.root / "local.7z"
        shutil.copyfile(REPACKED, local)
        cache = SignatureCache(self.root / "c.json")
        with mock.patch.object(sig, "signature_from_file", wraps=signature_from_file) as spy:
            compare_pair(None, cache, remote_url="https://e.invalid/a.7z", remote_size=None,
                         remote_date=None, local_path=local)
            later = time.time() + 100
            os.utime(local, (later, later))
            compare_pair(None, cache, remote_url="https://e.invalid/a.7z", remote_size=None,
                         remote_date=None, local_path=local)
        self.assertEqual(spy.call_count, 2)


class PairTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _compare(self, local_source: Path, remote_payload: bytes) -> str:
        local = self.root / "game.7z"
        shutil.copyfile(local_source, local)
        cache = SignatureCache(self.root / "c.json")
        with RangeServer(remote_payload) as server:
            return compare_pair(_client(), cache, remote_url=server.url,
                                remote_size=len(remote_payload), remote_date=None,
                                local_path=local)

    def test_repacked_pair_is_identical(self) -> None:
        self.assertEqual(self._compare(BASE, REPACKED.read_bytes()), IDENTICAL)

    def test_changed_pair_is_different(self) -> None:
        self.assertEqual(self._compare(BASE, CHANGED.read_bytes()), DIFFERENT)

    def test_unreadable_local_is_unreadable(self) -> None:
        corrupt = self.root / "bad.7z"
        corrupt.write_bytes(b"not an archive at all, just text")
        self.assertEqual(self._compare(corrupt, REPACKED.read_bytes()), UNREADABLE)

    def test_run_check_reports_batches_and_totals(self) -> None:
        local = self.root / "game.7z"
        shutil.copyfile(BASE, local)
        cache = SignatureCache(self.root / "c.json")
        remote_payload = REPACKED.read_bytes()
        batches: list[list[tuple[str, str]]] = []
        progress: list[tuple[int, int, int]] = []
        with RangeServer(remote_payload) as server:
            candidate = cc.Candidate(server.url, len(remote_payload), None, local)
            totals = cc.run_content_check(
                _client(), cache, [candidate], batch=1,
                on_outcomes=batches.append,
                on_progress=lambda *values: progress.append(values))
        self.assertEqual(totals.compared, 1)
        self.assertEqual(totals.identical, 1)
        self.assertEqual(batches, [[(server.url, IDENTICAL)]])
        self.assertEqual(progress, [(1, 1, 1)])
        self.assertEqual(totals.line(), "Content check: 1 archives compared, 1 identical "
                         "(repacked, treated as current), 0 different, 0 unreadable")

    def test_stop_before_start_compares_nothing(self) -> None:
        cache = SignatureCache(self.root / "c.json")
        candidate = cc.Candidate("https://e.invalid/a.7z", 10, None, BASE)
        totals = cc.run_content_check(None, cache, [candidate], stop_check=lambda: True)
        self.assertEqual(totals.compared, 0)


class StatusTests(unittest.TestCase):
    """The content check only flips Update rows; New and the rest never change."""

    def test_candidates_are_update_archive_pairs_only(self) -> None:
        statuses = {"https://h/game.7z": UPDATE, "https://h/new.7z": NEW,
                    "https://h/game.zip": UPDATE, "https://h/c.7z": CURRENT,
                    "https://h/mixed.7z": UPDATE}
        local = {"https://h/game.7z": Path("a/game.7z"),
                 "https://h/new.7z": Path("a/new.7z"),
                 "https://h/game.zip": Path("a/game.zip"),
                 "https://h/c.7z": Path("a/c.7z"),
                 "https://h/mixed.7z": Path("a/mixed.zip")}
        found = cc.candidates_for(statuses, local, {})
        self.assertEqual([item.url for item in found],
                         ["https://h/game.7z", "https://h/game.zip"])

    def test_identical_flips_to_current_and_others_keep_status(self) -> None:
        statuses = {"a": UPDATE, "b": UPDATE, "c": UPDATE, "n": NEW}
        details: dict[str, str] = {}
        flipped = cc.apply_outcomes(statuses, details, [
            ("a", IDENTICAL), ("b", DIFFERENT), ("c", UNREADABLE), ("n", IDENTICAL)])
        self.assertEqual(flipped, ["a"])
        self.assertEqual(statuses, {"a": CURRENT, "b": UPDATE, "c": UPDATE, "n": NEW})
        self.assertEqual(details, {"a": cc.REPACKED})

    def test_repacked_rows_are_excluded_from_update_downloads(self) -> None:
        urls = ["a", "b", "c"]
        statuses = {"a": UPDATE, "b": UPDATE, "c": NEW}
        cc.apply_outcomes(statuses, {}, [("a", IDENTICAL)])
        self.assertEqual(urls_for_action(ACTION_UPDATES, urls, statuses.get), ["b"])
        self.assertEqual(urls_for_action(ACTION_ALL, urls, statuses.get), ["b", "c"])

    def test_status_matches_localmatch_resolution(self) -> None:
        """Sizes differ -> the resolver and compare give Update; the check flips it."""
        for payload, expected in ((REPACKED.read_bytes(), CURRENT),
                                  (CHANGED.read_bytes(), UPDATE)):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                local = root / "fbneo" / "game.7z"
                local.parent.mkdir()
                shutil.copyfile(BASE, local)
                with RangeServer(payload) as server:
                    remote_url = server.url
                    remote_size = len(payload)
                    resolution = resolve_local_file(
                        remote_url, "http://127.0.0.1/", root, remote_size,
                        index=LocalFileIndex(), mapped=local)
                    self.assertTrue(resolution.found)
                    status, _date, _size = compare_stat(None, remote_size, resolution.stat)
                    self.assertEqual(status, UPDATE)

                    statuses = {remote_url: status}
                    candidates = cc.candidates_for(statuses, {remote_url: local},
                                                   {remote_url: remote_size})
                    outcomes: list[tuple[str, str]] = []
                    cc.run_content_check(_client(), SignatureCache(root / "c.json"),
                                         candidates, on_outcomes=outcomes.extend)
                details: dict[str, str] = {}
                cc.apply_outcomes(statuses, details, outcomes)
                self.assertEqual(statuses[remote_url], expected)

if __name__ == "__main__":
    unittest.main()
