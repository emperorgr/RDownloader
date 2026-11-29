"""Update manifest and verified-download tests."""

from __future__ import annotations

import hashlib
import http.server
import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.update import (
    UpdateError,
    download_update,
    fetch_manifest,
    is_newer,
    parse_manifest,
    version_key,
)

BINARY = b"new RDownloader build" * 100


class _Handler(http.server.BaseHTTPRequestHandler):
    binary = BINARY
    manifest = b"{}"

    def log_message(self, *args) -> None:  # noqa: ANN002
        pass

    def do_GET(self) -> None:
        body = self.manifest if self.path.startswith("/manifest") else self.binary
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class VersionTests(unittest.TestCase):
    def test_numeric_comparison(self) -> None:
        self.assertTrue(is_newer("1.0.0", "1.1.0"))
        self.assertTrue(is_newer("1.9", "1.10"))
        self.assertFalse(is_newer("2.0", "2.0.0"))
        self.assertFalse(is_newer("2.0", "1.9.9"))

    def test_prefixes_and_suffixes(self) -> None:
        self.assertEqual(version_key("v1.2.3"), (1, 2, 3))
        self.assertEqual(version_key("1.2.3-beta1"), (1, 2, 3))
        self.assertEqual(version_key("1.0.0"), (1,))


class ManifestTests(unittest.TestCase):
    def test_valid_manifest(self) -> None:
        digest = hashlib.sha256(BINARY).hexdigest()
        info = parse_manifest(json.dumps({
            "version": "1.1.0",
            "url": "https://example.com/RDownloader.exe",
            "sha256": digest,
            "notes": "Faster scans",
        }))
        self.assertEqual(info.version, "1.1.0")
        self.assertEqual(info.sha256, digest)
        self.assertEqual(info.notes, "Faster scans")

    def test_localhost_http_is_allowed(self) -> None:
        info = parse_manifest(json.dumps({
            "version": "1.1.0", "url": "http://127.0.0.1:8000/app.exe",
            "sha256": "a" * 64,
        }))
        self.assertEqual(info.version, "1.1.0")

    def test_remote_http_is_rejected(self) -> None:
        with self.assertRaises(UpdateError):
            parse_manifest(json.dumps({
                "version": "1.1.0", "url": "http://example.com/app.exe",
                "sha256": "a" * 64,
            }))

    def test_missing_fields(self) -> None:
        for payload in ({"url": "https://x/y", "sha256": "a" * 64},
                        {"version": "1", "sha256": "a" * 64},
                        {"version": "1", "url": "https://x/y"}):
            with self.assertRaises(UpdateError):
                parse_manifest(json.dumps(payload))

    def test_bad_digest(self) -> None:
        with self.assertRaises(UpdateError):
            parse_manifest(json.dumps({
                "version": "1", "url": "https://x/y", "sha256": "nope",
            }))

    def test_invalid_json(self) -> None:
        with self.assertRaises(UpdateError):
            parse_manifest("{not json")


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.destination = Path(self.tmp.name) / "updates" / "RDownloader.exe"

    def _manifest(self, digest: str) -> bytes:
        return json.dumps({
            "version": "1.1.0",
            "url": self.base + "RDownloader.exe",
            "sha256": digest,
        }).encode()

    def test_fetch_manifest(self) -> None:
        digest = hashlib.sha256(BINARY).hexdigest()
        _Handler.manifest = self._manifest(digest)
        info = fetch_manifest(self.base + "manifest.json")
        self.assertEqual(info.version, "1.1.0")
        self.assertEqual(info.sha256, digest)

    def test_download_verifies_and_moves_into_place(self) -> None:
        _Handler.binary = BINARY
        _Handler.manifest = self._manifest(hashlib.sha256(BINARY).hexdigest())
        info = fetch_manifest(self.base + "manifest.json")
        reported: list[int] = []

        path = download_update(info, self.destination, progress=reported.append)

        self.assertEqual(path, self.destination)
        self.assertEqual(path.read_bytes(), BINARY)
        self.assertFalse(path.with_name(path.name + ".part").exists())
        self.assertTrue(reported)
        self.assertEqual(reported[-1], len(BINARY))

    def test_checksum_mismatch_leaves_nothing_behind(self) -> None:
        _Handler.binary = BINARY
        _Handler.manifest = self._manifest("0" * 64)
        info = fetch_manifest(self.base + "manifest.json")

        with self.assertRaises(UpdateError):
            download_update(info, self.destination)

        self.assertFalse(self.destination.exists())
        self.assertFalse(self.destination.with_name(
            self.destination.name + ".part").exists())


if __name__ == "__main__":
    unittest.main()
