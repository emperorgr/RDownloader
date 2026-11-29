"""Conditional crawl tests: HTTP 304 reuses cached listing entries."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rdownloader.cache import PageCache
from rdownloader.client import RDownloaderClient
from rdownloader.config import Options

BASE = "https://source.invalid/Arcade/"
ROW_GAME = ('<div class="row"><a href="Game.7z">Game.7z</a>'
            '<span class="file-meta">2026-01-02</span></div>')
ROW_DEMO = ('<div class="row"><a href="Demo.7z">Demo.7z</a>'
            '<span class="file-meta">2026-02-03</span></div>')


class _Response:
    def __init__(self, status_code: int, text: str = "",
                 headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


class _Site:
    def __init__(self, html: str = ROW_GAME, etag: str = '"v1"',
                 last_modified: str = "") -> None:
        self.html = html
        self.etag = etag
        self.last_modified = last_modified
        self.calls: list[dict[str, str]] = []

    def get(self, url: str, **kwargs) -> _Response:  # noqa: ANN003
        headers = dict(kwargs.get("headers") or {})
        self.calls.append(headers)
        if self.etag and headers.get("If-None-Match") == self.etag:
            return _Response(304)
        if (not self.etag and self.last_modified
                and headers.get("If-Modified-Since") == self.last_modified):
            return _Response(304)
        response_headers = {}
        if self.etag:
            response_headers["ETag"] = self.etag
        if self.last_modified:
            response_headers["Last-Modified"] = self.last_modified
        return _Response(200, self.html, response_headers)


class ConditionalCrawlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = PageCache(Path(self.tmp.name) / "pages")
        self.client = RDownloaderClient(Options(output=Path(self.tmp.name), quiet=True,
                                                workers=1, live_bar=False))
        self.client.start = BASE

    def _crawl(self) -> list[str]:
        files = self.client.crawl(BASE, page_cache=self.cache)
        return sorted(entry.url for entry in files)

    def test_304_reuses_cached_entries(self) -> None:
        site = _Site()
        self.client._get = site.get  # type: ignore[assignment]

        first = self._crawl()
        self.assertEqual(first, [BASE + "Game.7z"])
        self.assertEqual(site.calls[0], {})

        second = self._crawl()
        self.assertEqual(second, first)
        self.assertEqual(site.calls[1]["If-None-Match"], '"v1"')

    def test_changed_page_is_refetched_and_new_validator_stored(self) -> None:
        site = _Site()
        self.client._get = site.get  # type: ignore[assignment]
        self._crawl()

        site.html = ROW_GAME + ROW_DEMO
        site.etag = '"v2"'
        files = self._crawl()
        self.assertEqual(files, [BASE + "Demo.7z", BASE + "Game.7z"])
        self.assertEqual(site.calls[1]["If-None-Match"], '"v1"')

        again = self._crawl()
        self.assertEqual(again, files)
        self.assertEqual(site.calls[2]["If-None-Match"], '"v2"')

    def test_last_modified_validator_is_used(self) -> None:
        site = _Site(etag="", last_modified="Wed, 19 Nov 2026 10:00:00 GMT")
        self.client._get = site.get  # type: ignore[assignment]

        self._crawl()
        self._crawl()
        self.assertEqual(site.calls[1]["If-Modified-Since"],
                         "Wed, 19 Nov 2026 10:00:00 GMT")

    def test_without_cache_no_conditional_headers(self) -> None:
        site = _Site()
        self.client._get = site.get  # type: ignore[assignment]

        self.client.crawl(BASE)
        self.client.crawl(BASE)
        self.assertEqual(site.calls, [{}, {}])

    def test_304_without_cache_entry_is_an_error(self) -> None:
        class Rogue(_Site):
            def get(self, url: str, **kwargs):  # noqa: ANN003
                return _Response(304)

        self.client._get = Rogue().get  # type: ignore[assignment]
        with self.assertRaises(RuntimeError):
            self.client.crawl(BASE, page_cache=self.cache)

    def test_nested_pages_are_cached_individually(self) -> None:
        pages = {
            BASE: '<div class="row"><a href="Sub/">Sub</a></div>',
            BASE + "Sub/": ROW_GAME,
        }
        calls: list[str] = []

        def fake_get(url: str, **kwargs) -> _Response:  # noqa: ANN003
            calls.append(url)
            tag = url.rstrip("/").rsplit("/", 1)[-1]
            return _Response(200, pages[url], {"ETag": '"' + tag + '"'})

        self.client._get = fake_get  # type: ignore[assignment]
        self.assertEqual(self._crawl(), [BASE + "Sub/Game.7z"])
        self.assertEqual(self.cache.get(BASE + "Sub").etag, '"Sub"')


if __name__ == "__main__":
    unittest.main()
