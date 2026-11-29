"""Partial-transfer (.rdpart) and validator-aware resume tests."""

from __future__ import annotations

import http.server
import json
import threading
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.client import DownloadStopped, RDownloaderClient
from rdownloader.config import PART_META_SUFFIX, PART_SUFFIX, Options

BIG = b"0123456789abcdef" * (3 * 1024 * 128)  # 6 MiB: several 1 MiB chunks


class _Site:
    """Mutable file served with ETag and byte-range support."""

    def __init__(self, content: bytes, etag: str = '"v1"') -> None:
        self.content = content
        self.etag = etag
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.lock = threading.Lock()

    def record(self, path: str, headers) -> None:  # noqa: ANN001
        with self.lock:
            self.requests.append((path, dict(headers)))

    def ranges(self) -> list[dict[str, str]]:
        with self.lock:
            return [headers for _, headers in self.requests if "Range" in headers]


def _handler(site: _Site) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # noqa: ANN002
            pass

        def do_HEAD(self) -> None:
            self._serve(head_only=True)

        def do_GET(self) -> None:
            self._serve(head_only=False)

        def _serve(self, head_only: bool) -> None:
            site.record(self.path, self.headers)
            content = site.content
            start = 0
            ranged = False
            range_header = self.headers.get("Range") or ""
            if_range = self.headers.get("If-Range")
            if range_header.startswith("bytes=") and (not if_range or if_range == site.etag):
                try:
                    start = int(range_header[6:].split("-", 1)[0] or 0)
                except ValueError:
                    start = 0
                ranged = True

            if ranged and start >= len(content):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(content)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            body = content[start:] if ranged else content
            self.send_response(206 if ranged else 200)
            if ranged:
                self.send_header("Content-Range",
                                 f"bytes {start}-{len(content) - 1}/{len(content)}")
            self.send_header("ETag", site.etag)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

    return Handler


class _QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        """Interrupted transfers close their socket; that is expected here."""


class PartialDownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.site = _Site(BIG)
        self.server = _QuietServer(("127.0.0.1", 0), _handler(self.site))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"

        self.out = TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.target = Path(self.out.name) / "big.bin"
        self.part = self.target.with_name(self.target.name + PART_SUFFIX)
        self.meta = self.target.with_name(self.target.name + PART_META_SUFFIX)

    def _client(self) -> RDownloaderClient:
        client = RDownloaderClient(Options(output=Path(self.out.name), workers=1,
                                           live_bar=False, quiet=True, timeout=10))
        client.start = self.base
        return client

    def _interrupt_after(self, chunks: int):
        calls = {"count": 0}

        def stop_check() -> bool:
            calls["count"] += 1
            # Two calls happen before the first chunk (attempt guard + loop guard).
            return calls["count"] > chunks + 1

        return stop_check

    def test_new_transfer_writes_part_then_renames(self) -> None:
        result = self._client().download_file(self.base + "big.bin")

        self.assertEqual(result.status, "downloaded")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        self.assertFalse(self.meta.exists())

    def test_interrupted_transfer_leaves_part_and_metadata(self) -> None:
        client = self._client()
        with self.assertRaises(DownloadStopped):
            client.download_file(self.base + "big.bin",
                                 stop_check=self._interrupt_after(1))

        self.assertFalse(self.target.exists(), "final file must not appear early")
        self.assertTrue(self.part.exists())
        self.assertGreater(self.part.stat().st_size, 0)
        payload = json.loads(self.meta.read_text(encoding="utf-8"))
        self.assertEqual(payload["etag"], '"v1"')

    def test_resume_sends_range_and_if_range(self) -> None:
        client = self._client()
        with self.assertRaises(DownloadStopped):
            client.download_file(self.base + "big.bin",
                                 stop_check=self._interrupt_after(1))
        size = self.part.stat().st_size

        self.site.requests.clear()
        result = client.download_file(self.base + "big.bin")

        self.assertEqual(result.status, "resumed")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        self.assertFalse(self.meta.exists())
        ranged = self.site.ranges()
        self.assertTrue(ranged, "resume must send a Range request")
        self.assertEqual(ranged[0]["Range"], f"bytes={size}-")
        self.assertEqual(ranged[0]["If-Range"], '"v1"')
        self.assertEqual(ranged[0].get("Accept-Encoding"), "identity")

    def test_changed_remote_restarts_from_zero(self) -> None:
        client = self._client()
        with self.assertRaises(DownloadStopped):
            client.download_file(self.base + "big.bin",
                                 stop_check=self._interrupt_after(1))

        replacement = b"new content " * 100_000
        self.site.content = replacement
        self.site.etag = '"v2"'
        result = client.download_file(self.base + "big.bin")

        self.assertEqual(result.status, "downloaded")
        self.assertEqual(self.target.read_bytes(), replacement)
        self.assertFalse(self.part.exists())

    def test_legacy_partial_at_final_path_is_resumed(self) -> None:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_bytes(BIG[:1000])

        result = self._client().download_file(self.base + "big.bin")

        self.assertEqual(result.status, "resumed")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.meta.exists())

    def test_full_size_part_is_finalised_on_416(self) -> None:
        self.part.parent.mkdir(parents=True, exist_ok=True)
        self.part.write_bytes(BIG)

        result = self._client().download_file(self.base + "big.bin")

        self.assertEqual(result.status, "complete")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())

    def test_skip_removes_stale_part_files(self) -> None:
        self.target.parent.mkdir(parents=True, exist_ok=True)
        self.target.write_bytes(BIG)
        self.part.write_bytes(b"stale")
        self.meta.write_text(json.dumps({"etag": '"old"'}), encoding="utf-8")

        result = self._client().download_file(self.base + "big.bin")

        self.assertEqual(result.status, "skipped")
        self.assertFalse(self.part.exists())
        self.assertFalse(self.meta.exists())

    def test_metadata_records_total_and_time(self) -> None:
        client = self._client()
        with self.assertRaises(DownloadStopped):
            client.download_file(self.base + "big.bin",
                                 stop_check=self._interrupt_after(1))

        payload = json.loads(self.meta.read_text(encoding="utf-8"))
        self.assertEqual(payload["total"], len(BIG))
        self.assertEqual(payload["url"], self.base + "big.bin")
        datetime.fromisoformat(payload["updated"])  # must be valid ISO-8601


if __name__ == "__main__":
    unittest.main()
