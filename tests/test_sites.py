"""Multi-site detection and per-site header tests."""

from __future__ import annotations

import unittest

from rdownloader.sites import (
    DEFAULT_SITE,
    LOLROMS,
    RETROROMS,
    normalize_start_url,
    request_headers,
    site_for_url,
)


class SiteDetectionTests(unittest.TestCase):
    def test_lolroms(self) -> None:
        self.assertIs(site_for_url("https://lolroms.com/Acorn"), LOLROMS)
        self.assertIs(site_for_url("https://www.lolroms.com/"), LOLROMS)

    def test_retroroms_public_and_bda(self) -> None:
        self.assertIs(site_for_url("https://www.retroroms.info/bda"), RETROROMS)
        self.assertIs(site_for_url("https://retroroms.info/bda"), RETROROMS)
        self.assertIs(site_for_url("https://bda.retroroms.info/downloads/"), RETROROMS)

    def test_unknown(self) -> None:
        self.assertIsNone(site_for_url("https://example.com/"))
        self.assertIsNone(site_for_url(""))

    def test_default(self) -> None:
        self.assertIs(DEFAULT_SITE, LOLROMS)


class NormalisationTests(unittest.TestCase):
    def test_public_bda_url_uses_the_browse_host(self) -> None:
        self.assertEqual(normalize_start_url("https://www.retroroms.info/bda"),
                         "https://bda.retroroms.info/")

    def test_deep_bda_path_gets_a_trailing_slash(self) -> None:
        self.assertEqual(
            normalize_start_url("https://bda.retroroms.info/downloads/FBneo"),
            "https://bda.retroroms.info/downloads/FBneo/")

    def test_public_bda_subpath_is_preserved(self) -> None:
        self.assertEqual(
            normalize_start_url(
                "https://www.retroroms.info/bda/downloads/FBneo/ROMs_Nightly/32x"),
            "https://bda.retroroms.info/downloads/FBneo/ROMs_Nightly/32x/")

    def test_direct_file_url_is_not_slashed(self) -> None:
        url = "https://bda.retroroms.info/downloads/FBneo/ROMs_Nightly/32x/aburner.zip"
        self.assertEqual(normalize_start_url(url), url)

    def test_other_urls_are_unchanged(self) -> None:
        url = "https://lolroms.com/Acorn"
        self.assertEqual(normalize_start_url(url), url)


class HeaderTests(unittest.TestCase):
    def test_lolroms_token_header(self) -> None:
        headers = request_headers(LOLROMS, "custom")
        self.assertEqual(headers[LOLROMS.token_header], "custom")

    def test_retroroms_has_referer_and_no_token(self) -> None:
        headers = request_headers(RETROROMS)
        self.assertEqual(headers["Referer"], RETROROMS.referer)
        self.assertEqual(len(headers), 1)

    def test_daily_limits(self) -> None:
        self.assertEqual(RETROROMS.daily_limit, 100)
        self.assertEqual(LOLROMS.daily_limit, 0)


if __name__ == "__main__":
    unittest.main()
