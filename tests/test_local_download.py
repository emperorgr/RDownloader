"""End-to-end crawl + download test against a local HTTP server."""

from __future__ import annotations

import functools
import hashlib
import http.server
import os
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote, urlparse

from rdownloader.checksum import ChecksumEntry, ChecksumIndex
from rdownloader.client import (
    DownloadStopped,
    RDownloaderClient,
    _delay_for,
    _retry_after,
    _sleep,
)
from rdownloader.config import PART_SUFFIX, Options
from rdownloader.util import ListingEntry, fs_path


def relative_path(url: str) -> str:
    """URL -> slash-separated path relative to the server root."""
    return unquote(urlparse(url).path.lstrip("/"))


def file_name(url: str) -> str:
    return relative_path(url).rsplit("/", 1)[-1]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):  # noqa: ANN002 - keep test output clean
        pass


class LocalDownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.site = TemporaryDirectory()
        root = Path(cls.site.name)
        (root / "Alpha.7z").write_bytes(b"a" * 2048)
        (root / "Beta.bin").write_bytes(b"b" * 512)
        disc = root / "Disc 1"
        disc.mkdir()
        (disc / "Gamma.bin").write_bytes(b"g" * 1024)
        (disc / "notes.txt").write_text("not a rom")

        handler = functools.partial(_QuietHandler, directory=str(root))
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.site.cleanup()

    def setUp(self) -> None:
        self.output = TemporaryDirectory()
        self.addCleanup(self.output.cleanup)
        self.downloads = Path(self.output.name)

    def _client(self, **overrides) -> RDownloaderClient:
        opts = Options(output=Path(self.output.name), workers=1, live_bar=False,
                       quiet=True, timeout=10, check_size=True, **overrides)
        client = RDownloaderClient(opts)
        client.start = self.url
        return client

    def test_crawl_finds_nested_files(self) -> None:
        files = self._client().crawl(self.url)
        self.assertEqual(sorted(relative_path(entry.url) for entry in files), [
            "Alpha.7z",
            "Beta.bin",
            "Disc 1/Gamma.bin",
            "Disc 1/notes.txt",
        ])

    def test_crawl_respects_extension_filter(self) -> None:
        files = self._client(filter_exts=(".7z",)).crawl(self.url)
        self.assertEqual([file_name(entry.url) for entry in files], ["Alpha.7z"])

    def test_crawl_can_skip_subfolders(self) -> None:
        files = self._client(recursive=False).crawl(self.url)
        self.assertEqual(sorted(file_name(entry.url) for entry in files),
                         ["Alpha.7z", "Beta.bin"])

    def test_crawl_uses_parallel_scanning(self) -> None:
        files = self._client(scan_workers=4).crawl(self.url, scan_workers=4)
        self.assertEqual(len(files), 4)

    def test_crawl_includes_extra_roots(self) -> None:
        client = self._client()
        pages = {
            "https://host/A": [ListingEntry("https://host/A/a.7z", "a.7z", None, "file")],
            "https://host/B": [ListingEntry("https://host/B/b.7z", "b.7z", None, "file")],
        }
        client.fetch_entries = lambda url: pages[url]  # type: ignore[assignment]
        files = client.crawl("https://host/A", extra_starts=("https://host/B",))
        self.assertEqual({entry.url for entry in files},
                         {"https://host/A/a.7z", "https://host/B/b.7z"})

    def test_downloads_files_and_skips_on_second_run(self) -> None:
        client = self._client()
        files = client.crawl(self.url)
        for entry in files:
            self.assertEqual(client.download_file(entry.url).status, "downloaded")

        self.assertEqual((self.downloads / "Alpha.7z").read_bytes(), b"a" * 2048)
        self.assertTrue((self.downloads / "Disc 1" / "Gamma.bin").exists())

        self.assertEqual(client.download_file(files[0].url).status, "skipped")

    def test_resumes_truncated_file(self) -> None:
        client = self._client()
        target = self.downloads / "Beta.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"b" * 100)  # simulate a broken transfer

        result = client.download_file(self.url + "Beta.bin")
        self.assertIn(result.status, ("resumed", "downloaded"))
        self.assertEqual(target.stat().st_size, 512)

    def test_overwrite_replaces_existing_file(self) -> None:
        client = self._client()
        target = self.downloads / "Beta.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"z" * 2000)
        self.assertEqual(client.download_file(self.url + "Beta.bin").status, "skipped")

        result = client.download_file(self.url + "Beta.bin", overwrite=True)
        self.assertEqual(result.status, "downloaded")
        self.assertEqual(target.read_bytes(), b"b" * 512)

    def test_target_override_writes_to_given_path(self) -> None:
        client = self._client()
        alt = Path(self.output.name) / "custom" / "renamed.bin"
        result = client.download_file(self.url + "Beta.bin", target_override=alt,
                                      overwrite=True)
        self.assertEqual(result.status, "downloaded")
        self.assertEqual(alt.read_bytes(), b"b" * 512)

    def test_stop_request_raises(self) -> None:
        client = self._client()
        with self.assertRaises(DownloadStopped):
            client.download_file(self.url + "Alpha.7z", stop_check=lambda: True)

    def test_remote_size_ignores_gzip_head_and_uses_range(self) -> None:
        client = self._client()
        head = SimpleNamespace(status_code=200,
                               headers={"Content-Length": "999",
                                        "Content-Encoding": "gzip"})
        ranged = SimpleNamespace(status_code=206,
                                 headers={"Content-Range": "bytes 0-0/12345",
                                          "Content-Length": "1"})
        with mock.patch.object(client, "_head", return_value=head), \
                mock.patch.object(client, "_get", return_value=ranged):
            self.assertEqual(client.remote_size("https://host/file.dat"), 12345)

    def test_unknown_remote_size_resumes_instead_of_skipping(self) -> None:
        """A failed HEAD must not make an existing partial file look complete."""
        client = self._client()
        target = self.downloads / "Beta.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"b" * 100)

        client.remote_size = lambda url: None  # type: ignore[assignment]
        result = client.download_file(self.url + "Beta.bin")

        self.assertNotEqual(result.status, "skipped")
        self.assertEqual(target.read_bytes(), b"b" * 512)

    def test_blocking_file_is_not_deleted(self) -> None:
        client = self._client()
        blocker = self.downloads / "Disc 1"
        blocker.parent.mkdir(parents=True, exist_ok=True)
        blocker.write_bytes(b"keep me")

        with self.assertRaises(OSError):
            client.download_file(self.url + "Disc%201/Gamma.bin")

        self.assertEqual(blocker.read_bytes(), b"keep me")

    # -- checksum verification -------------------------------------------- #
    @staticmethod
    def _index(name: str, data: bytes) -> ChecksumIndex:
        return ChecksumIndex({name: ChecksumEntry("sha256",
                                                  hashlib.sha256(data).hexdigest())})

    def test_checksum_match_is_verified(self) -> None:
        client = self._client(checksum_index=self._index("Beta.bin", b"b" * 512))
        logs: list[str] = []
        client.opts.log_cb = logs.append

        result = client.download_file(self.url + "Beta.bin")

        self.assertEqual(result.status, "downloaded")
        self.assertTrue(any("sha256 ok" in line for line in logs), logs)

    def test_checksum_mismatch_leaves_no_final_or_part_file(self) -> None:
        index = ChecksumIndex({"Beta.bin": ChecksumEntry("sha256", "0" * 64)})
        client = self._client(checksum_index=index)

        with self.assertRaises(RuntimeError):
            client.download_file(self.url + "Beta.bin")

        target = self.downloads / "Beta.bin"
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(target.name + PART_SUFFIX).exists())

    def test_matching_existing_file_is_skipped(self) -> None:
        target = self.downloads / "Beta.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"b" * 512)
        client = self._client(checksum_index=self._index("Beta.bin", b"b" * 512))

        self.assertEqual(client.download_file(self.url + "Beta.bin").status, "skipped")

    def test_mismatching_existing_file_is_downloaded_again(self) -> None:
        target = self.downloads / "Beta.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"z" * 512)  # same size as the remote file
        client = self._client(checksum_index=self._index("Beta.bin", b"b" * 512))

        result = client.download_file(self.url + "Beta.bin")

        self.assertEqual(result.status, "downloaded")
        self.assertEqual(target.read_bytes(), b"b" * 512)

    # -- throttling -------------------------------------------------------- #
    def test_stream_chunk_size_follows_bandwidth_limit(self) -> None:
        self.assertEqual(self._client()._stream_chunk_size(), 1024 * 1024)
        self.assertEqual(self._client(bandwidth_limit=256 * 1024)._stream_chunk_size(),
                         64 * 1024)
        self.assertEqual(
            self._client(bandwidth_limit=100 * 1024 * 1024)._stream_chunk_size(),
            1024 * 1024)

    def test_stop_during_bandwidth_wait(self) -> None:
        client = self._client(bandwidth_limit=1.0)
        calls = {"count": 0}

        def stop_check() -> bool:
            calls["count"] += 1
            return calls["count"] >= 3

        with self.assertRaises(DownloadStopped):
            client.download_file(self.url + "Beta.bin", stop_check=stop_check)

    def test_known_size_skips_without_head(self) -> None:
        client = self._client()
        target = self.downloads / "Beta.bin"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"b" * 512)

        def fail(url):  # noqa: ANN001
            raise AssertionError("remote_size should not be called")

        client.remote_size = fail  # type: ignore[assignment]
        result = client.download_file(self.url + "Beta.bin", known_size=512)
        self.assertEqual(result.status, "skipped")

    def test_missing_file_fails_without_retrying_4xx(self) -> None:
        client = self._client()
        logs: list[str] = []
        client.opts.log_cb = logs.append
        with self.assertRaises(RuntimeError):
            client.download_file(self.url + "does-not-exist.7z")
        self.assertFalse(any("retry in" in line for line in logs), logs)

    def test_insufficient_space_fails_before_writing(self) -> None:
        client = self._client()
        target = self.downloads / "Beta.bin"
        with mock.patch("rdownloader.client.shutil.disk_usage",
                        return_value=SimpleNamespace(total=1, used=1, free=10)):
            with self.assertRaises(RuntimeError):
                client.download_file(self.url + "Beta.bin")

        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(target.name + PART_SUFFIX).exists())

    def test_proxy_is_applied_to_sessions(self) -> None:
        client = self._client(proxy="http://127.0.0.1:3128")
        self.assertEqual(client.session.proxies["http"], "http://127.0.0.1:3128")
        self.assertEqual(client.session.proxies["https"], "http://127.0.0.1:3128")

    def test_netscape_cookies_are_loaded(self) -> None:
        path = Path(self.output.name) / "cookies.txt"
        path.write_text(
            "# Netscape HTTP Cookie File\n"
            "127.0.0.1\tFALSE\t/\tFALSE\t0\tsession\tok\n",
            encoding="utf-8")
        client = self._client(cookies_path=str(path))
        client.start = "https://bda.retroroms.info/"
        self.assertEqual(client.session.cookies.get("session"), "ok")

    def test_cookies_file_is_ignored_for_lolroms(self) -> None:
        path = Path(self.output.name) / "cookies.txt"
        path.write_text(
            "# Netscape HTTP Cookie File\n"
            "127.0.0.1\tFALSE\t/\tFALSE\t0\tsession\tok\n",
            encoding="utf-8")
        logs: list[str] = []
        client = self._client(cookies_path=str(path))
        client.start = "https://lolroms.com/"
        client.opts.log_cb = logs.append

        self.assertIsNone(client.session.cookies.get("session"))
        self.assertFalse(any("[cookies]" in line for line in logs), logs)

    def test_cookie_file_load_is_logged_once_across_threads(self) -> None:
        path = Path(self.output.name) / "cookies.txt"
        path.write_text(
            "# Netscape HTTP Cookie File\n"
            "127.0.0.1\tFALSE\t/\tFALSE\t0\tsession\tok\n",
            encoding="utf-8")
        logs: list[str] = []
        client = self._client(cookies_path=str(path))
        client.start = "https://bda.retroroms.info/"
        client.opts.log_cb = logs.append
        sessions: list[tuple[str | None, object]] = []
        lock = threading.Lock()

        def worker() -> None:
            session = client.session
            with lock:
                sessions.append((session.cookies.get("session"), session))

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(len(sessions), 3)
        self.assertTrue(all(value == "ok" for value, _ in sessions))
        self.assertEqual(
            sum("[cookies] loaded" in line for line in logs), 1, logs)

    def test_raw_cookie_environment_header(self) -> None:
        with mock.patch.dict(os.environ, {"RDOWNLOADER_COOKIE": "session=env"}):
            client = self._client()
            client.start = "https://bda.retroroms.info/"
            self.assertEqual(client.session.headers.get("Cookie"), "session=env")

    def test_embedded_login_cookie_header(self) -> None:
        client = self._client(cookie_header="session=login")
        client.start = "https://bda.retroroms.info/"
        self.assertEqual(client.session.headers.get("Cookie"), "session=login")

    def test_fetch_sizes_during_scan(self) -> None:
        files = self._client(fetch_sizes=True).crawl(self.url)
        sizes = {file_name(entry.url): entry.size for entry in files}
        self.assertEqual(sizes["Alpha.7z"], 2048)
        self.assertEqual(sizes["Beta.bin"], 512)
        self.assertEqual(sizes["Gamma.bin"], 1024)

    def test_fill_sizes_for_cached_entries(self) -> None:
        client = self._client()
        entries = [
            ListingEntry(self.url + "Beta.bin", "Beta.bin"),
            ListingEntry(self.url + "Alpha.7z", "Alpha.7z", size=999),
        ]
        filled = client.fill_sizes(entries)
        self.assertEqual(filled[0].size, 512)
        self.assertEqual(filled[1].size, 999)

    def test_case_collision_is_skipped(self) -> None:
        client = self._client()
        pages = {"https://host/A": [
            ListingEntry("https://host/A/Game.7z", "Game.7z", None, "file"),
            ListingEntry("https://host/A/game.7z", "game.7z", None, "file"),
        ]}
        client.fetch_entries = lambda url: pages[url]  # type: ignore[assignment]
        logs: list[str] = []
        client.opts.log_cb = logs.append

        files = client.crawl("https://host/A")

        self.assertEqual([file_name(entry.url) for entry in files], ["Game.7z"])
        self.assertTrue(any("case collision" in line for line in logs), logs)

    def test_crawl_keeps_listing_sizes(self) -> None:
        client = self._client()
        client.fetch_entries = lambda url: [  # type: ignore[assignment]
            ListingEntry("https://host/A/Game.7z", "Game.7z", None, "file", 12345)
        ]
        files = client.crawl("https://host/A")
        self.assertEqual(files[0].size, 12345)

    def test_long_target_path(self) -> None:
        client = self._client()
        deep = Path(self.output.name).joinpath(*(["d" * 60] * 4))
        target = deep / "Beta.bin"

        result = client.download_file(self.url + "Beta.bin", target_override=target)

        self.assertEqual(result.status, "downloaded")
        self.assertEqual(result.size, 512)
        self.assertEqual(fs_path(target).read_bytes(), b"b" * 512)


class RetryDelayTests(unittest.TestCase):
    class _Error(Exception):
        def __init__(self, headers: dict[str, str]) -> None:
            super().__init__("boom")
            self.response = SimpleNamespace(headers=headers)

    def test_retry_after_seconds_is_honoured(self) -> None:
        error = self._Error({"Retry-After": "7"})
        self.assertEqual(_retry_after(error), 7.0)
        self.assertEqual(_delay_for(1, error), 7.0)

    def test_retry_after_is_capped(self) -> None:
        self.assertEqual(_delay_for(1, self._Error({"Retry-After": "9999"})), 120.0)

    def test_missing_header_falls_back_to_backoff(self) -> None:
        delay = _delay_for(2, self._Error({}))
        self.assertGreaterEqual(delay, 4.0)
        self.assertLess(delay, 5.0)

    def test_retry_after_http_date(self) -> None:
        from datetime import datetime, timedelta, timezone
        from email.utils import format_datetime

        when = datetime.now(timezone.utc) + timedelta(seconds=5)
        error = self._Error({"Retry-After": format_datetime(when, usegmt=True)})
        self.assertGreaterEqual(_retry_after(error) or 0.0, 3.0)

    def test_sleep_aborts_on_stop(self) -> None:
        with self.assertRaises(DownloadStopped):
            _sleep(10, lambda: True)


if __name__ == "__main__":
    unittest.main()
