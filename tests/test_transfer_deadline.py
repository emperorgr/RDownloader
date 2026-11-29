"""Total-transfer deadline tests for slow transfers."""

from __future__ import annotations

import http.server
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.client import RDownloaderClient
from rdownloader.config import PART_SUFFIX, Options

BIG = b"0123456789abcdef" * (3 * 1024 * 128)  # 6 MiB


class _SlowSite:
    """Serves a file in slow slices so a transfer deadline can fire."""

    def __init__(self, content: bytes, etag: str = '"v1"',
                 chunk_delay: float = 0.01) -> None:
        self.content = content
        self.etag = etag
        self.chunk_delay = chunk_delay
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.lock = threading.Lock()

    def record(self, path: str, headers) -> None:  # noqa: ANN001
        with self.lock:
            self.requests.append((path, dict(headers)))

    def ranges(self) -> list[dict[str, str]]:
        with self.lock:
            return [headers for _, headers in self.requests if "Range" in headers]


def _handler(site: _SlowSite) -> type[http.server.BaseHTTPRequestHandler]:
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
            if head_only:
                return
            try:
                for offset in range(0, len(body), 256 * 1024):
                    self.wfile.write(body[offset:offset + 256 * 1024])
                    self.wfile.flush()
                    if site.chunk_delay:
                        time.sleep(site.chunk_delay)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


class _QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        """Interrupted transfers close their socket; that is expected here."""


class TransferDeadlineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.site = _SlowSite(BIG)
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

    def _client(self, **overrides) -> RDownloaderClient:
        client = RDownloaderClient(Options(output=Path(self.out.name), workers=1,
                                           live_bar=False, quiet=True, timeout=10,
                                           **overrides))
        client.start = self.base
        return client

    def test_deadline_aborts_and_keeps_partial(self) -> None:
        with mock.patch("rdownloader.client.MAX_ATTEMPTS", 1):
            with self.assertRaises(RuntimeError) as raised:
                self._client(max_transfer_time=0.08).download_file(
                    self.base + "big.bin")

        self.assertIn("deadline", str(raised.exception).lower())
        self.assertFalse(self.target.exists(), "final file must not appear early")
        self.assertTrue(self.part.exists())
        self.assertGreater(self.part.stat().st_size, 0)
        self.assertLess(self.part.stat().st_size, len(BIG))

    def test_partial_from_deadline_resumes(self) -> None:
        with mock.patch("rdownloader.client.MAX_ATTEMPTS", 1):
            with self.assertRaises(RuntimeError):
                self._client(max_transfer_time=0.08).download_file(
                    self.base + "big.bin")
        size = self.part.stat().st_size
        self.assertGreater(size, 0)

        self.site.chunk_delay = 0.0
        self.site.requests.clear()
        result = self._client().download_file(self.base + "big.bin")

        self.assertEqual(result.status, "resumed")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        ranged = self.site.ranges()
        self.assertTrue(ranged, "resume must send a Range request")
        self.assertEqual(ranged[0]["Range"], f"bytes={size}-")
        self.assertEqual(ranged[0]["If-Range"], '"v1"')


if __name__ == "__main__":
    unittest.main()
