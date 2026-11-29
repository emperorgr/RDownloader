"""End-to-end client tests against the deterministic fake server."""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from rdownloader.client import RDownloaderClient
from rdownloader.config import PART_META_SUFFIX, PART_SUFFIX, Options
from tests.fake_server import FakeServer

BIG = b"0123456789abcdef" * (3 * 1024 * 128)  # 6 MiB


class FakeServerDownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = FakeServer(BIG).start()
        self.addCleanup(self.server.stop)
        self.file_url = self.server.url + "big.bin"

        self.out = TemporaryDirectory()
        self.addCleanup(self.out.cleanup)
        self.target = Path(self.out.name) / "big.bin"
        self.part = self.target.with_name(self.target.name + PART_SUFFIX)
        self.meta = self.target.with_name(self.target.name + PART_META_SUFFIX)

    def _client(self) -> RDownloaderClient:
        client = RDownloaderClient(Options(output=Path(self.out.name), workers=1,
                                           live_bar=False, quiet=True, timeout=10))
        client.start = self.server.url
        return client

    def _write_part(self, size: int) -> None:
        self.part.parent.mkdir(parents=True, exist_ok=True)
        self.part.write_bytes(BIG[:size])

    def _write_meta(self) -> None:
        payload = {
            "url": self.file_url,
            "etag": self.server.etag,
            "last_modified": self.server.last_modified,
            "total": len(BIG),
        }
        self.meta.write_text(json.dumps(payload), encoding="utf-8")

    def test_resume_uses_range_and_if_range(self) -> None:
        self._write_part(1000)
        self._write_meta()

        result = self._client().download_file(self.file_url)

        self.assertEqual(result.status, "resumed")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        self.assertFalse(self.meta.exists())
        ranged = self.server.ranges()
        self.assertTrue(ranged)
        self.assertEqual(ranged[0]["Range"], "bytes=1000-")
        self.assertEqual(ranged[0]["If-Range"], self.server.etag)

    def test_416_restarts_from_zero(self) -> None:
        self.part.parent.mkdir(parents=True, exist_ok=True)
        self.part.write_bytes(BIG + b"extra")

        result = self._client().download_file(self.file_url)

        self.assertEqual(result.status, "downloaded")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        self.assertTrue(any(headers["Range"] == f"bytes={len(BIG) + 5}-"
                            for headers in self.server.ranges()))

    def test_truncated_body_is_retried(self) -> None:
        self.server.truncate_count = 1

        with mock.patch("rdownloader.client._delay_for", return_value=0.01):
            result = self._client().download_file(self.file_url)

        self.assertIn(result.status, ("downloaded", "resumed"))
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        self.assertGreaterEqual(len(self.server.requests), 2)
        self.assertTrue(self.server.ranges())

    def test_mid_stream_disconnect_is_retried(self) -> None:
        self.server.disconnect_count = 1

        with mock.patch("rdownloader.client._delay_for", return_value=0.01):
            result = self._client().download_file(self.file_url)

        self.assertIn(result.status, ("downloaded", "resumed"))
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertFalse(self.part.exists())
        self.assertGreaterEqual(len(self.server.requests), 2)

    def test_retry_after_is_honoured(self) -> None:
        self.server.retry_count = 1
        self.server.retry_after = "1"

        started = time.monotonic()
        result = self._client().download_file(self.file_url)
        elapsed = time.monotonic() - started

        self.assertEqual(result.status, "downloaded")
        self.assertEqual(self.target.read_bytes(), BIG)
        self.assertGreaterEqual(elapsed, 0.9)
        self.assertGreaterEqual(len(self.server.requests), 2)


if __name__ == "__main__":
    unittest.main()
