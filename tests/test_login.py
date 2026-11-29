"""Login helper pure-helper tests (no WebView)."""

from __future__ import annotations

import unittest
from http.cookies import SimpleCookie

from rdownloader.login import cookies_to_header, write_netscape_cookies


class CookieHeaderTests(unittest.TestCase):
    def test_simple_cookies(self) -> None:
        cookie = SimpleCookie()
        cookie["session"] = "abc"
        cookie["pref"] = "dark"
        header = cookies_to_header([cookie])
        self.assertIn("session=abc", header)
        self.assertIn("pref=dark", header)

    def test_empty(self) -> None:
        self.assertEqual(cookies_to_header([]), "")
        self.assertEqual(cookies_to_header(None), "")


class NetscapeWriteTests(unittest.TestCase):
    def test_round_trip_with_mozilla_jar(self) -> None:
        from http.cookiejar import MozillaCookieJar
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as folder:
            path = Path(folder) / "cookies.txt"
            self.assertTrue(write_netscape_cookies(path, "session=abc; pref=dark"))
            jar = MozillaCookieJar(path)
            jar.load(ignore_discard=True, ignore_expires=True)
            cookies = {cookie.name: cookie for cookie in jar}
            self.assertEqual(cookies["session"].value, "abc")
            self.assertEqual(cookies["pref"].value, "dark")
            self.assertTrue(cookies["session"].secure)

    def test_empty_header_is_rejected(self) -> None:
        from tempfile import TemporaryDirectory
        from pathlib import Path

        with TemporaryDirectory() as folder:
            self.assertFalse(write_netscape_cookies(Path(folder) / "c.txt", ""))


if __name__ == "__main__":
    unittest.main()
