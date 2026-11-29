"""Seeded property-style checks for URL-to-path mapping."""

from __future__ import annotations

import random
import unittest
from pathlib import Path

from rdownloader.util import display_path_for, local_path_for, sanitize_filename

RESERVED = frozenset(
    {"con", "prn", "aux", "nul",
     *(f"com{number}" for number in range(1, 10)),
     *(f"lpt{number}" for number in range(1, 10))}
)

SEGMENTS = [
    "file.bin",
    "Normal.7z",
    "CON",
    "con.txt",
    "LPT9.rom",
    ".",
    "..",
    "...",
    "%2e%2e",
    "%2e",
    "a%2Fb",
    "a%5Cb",
    "a%3Ab",
    "a%2Ab",
    "trail.",
    "trail%20",
    "100%25",
    "space%20name",
    "%00x",
    "..%2F..",
    "\u30b2\u30fc\u30e0",
    "a" * 120,
    "x",
    "Disc%201",
]

BASE_SEGMENTS = ["root", "FLAC", "a%2Fb", "CON", "..", "%2e%2e"]


def _join_url(segments: list[str]) -> str:
    return "/" + "/".join(segments) if segments else ""


class PathMappingPropertyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.output = Path("rdownloader-output").resolve()
        self.rng = random.Random(20261121)

    def _case(self) -> tuple[str, str]:
        base = self.rng.choices(BASE_SEGMENTS, k=self.rng.randint(0, 3))
        parts = self.rng.choices(SEGMENTS, k=self.rng.randint(1, 5))
        base_path = _join_url(base)
        file_path = (base_path + "/" if base_path else "/") + "/".join(parts)
        suffix = self.rng.choice(["", "?download=1", "#fragment"])
        return ("http://example.test" + base_path,
                "http://example.test" + file_path + suffix)

    def _assert_safe(self, mapped: Path) -> None:
        self.assertFalse(mapped.is_absolute())
        self.assertNotIn("..", mapped.parts)
        self.assertNotIn(".", mapped.parts)
        destination = (self.output / mapped).resolve()
        self.assertTrue(destination == self.output
                        or self.output in destination.parents,
                        f"{mapped} escapes {self.output}")
        for part in mapped.parts:
            self.assertTrue(part)
            self.assertNotIn(part.split(".", 1)[0].lower(), RESERVED)
            self.assertEqual(sanitize_filename(part), part)

    def test_local_paths_stay_inside_output(self) -> None:
        for _ in range(500):
            base_url, file_url = self._case()
            mapped = local_path_for(file_url, base_url)
            self._assert_safe(mapped)
            self.assertEqual(mapped, local_path_for(file_url, base_url))

    def test_display_paths_are_safe_and_stable(self) -> None:
        for _ in range(500):
            base_url, file_url = self._case()
            display = display_path_for(file_url, base_url)
            self.assertNotIn("..", display.split("/"))
            self.assertEqual(display, display_path_for(file_url, base_url))
            for part in display.split("/"):
                self.assertTrue(part)
                self.assertEqual(sanitize_filename(part), part)

    def test_unrelated_file_urls_map_to_a_safe_name(self) -> None:
        for _ in range(200):
            parts = self.rng.choices(SEGMENTS, k=self.rng.randint(0, 4))
            file_url = "https://other.test/" + "/".join(parts)
            mapped = local_path_for(file_url, "https://example.test/root")
            self._assert_safe(mapped)
            self.assertEqual(len(mapped.parts), 1)


if __name__ == "__main__":
    unittest.main()
