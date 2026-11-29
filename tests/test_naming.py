"""Region/language tag parsing and filter tests."""

from __future__ import annotations

import unittest

from rdownloader.config import Options
from rdownloader.naming import (
    format_tags,
    languages_in,
    matches_filters,
    normalize_languages,
    normalize_regions,
    regions_in,
)


class RegionTagTests(unittest.TestCase):
    def test_simple_region(self) -> None:
        self.assertEqual(regions_in("Game (USA).7z"), {"usa"})

    def test_multiple_regions(self) -> None:
        self.assertEqual(regions_in("Game (Europe, Australia).7z"),
                         {"europe", "australia"})
        self.assertEqual(regions_in("Game (Japan, USA).7z"), {"japan", "usa"})

    def test_region_aliases(self) -> None:
        self.assertEqual(regions_in("Game (United States).7z"), {"usa"})
        self.assertEqual(regions_in("Game (PAL).7z"), {"europe"})

    def test_goodtools_shorthand(self) -> None:
        self.assertEqual(regions_in("Game (U).nes"), {"usa"})
        self.assertEqual(regions_in("Game (UE).nes"), {"usa", "europe"})
        self.assertEqual(regions_in("Game (JUE).nes"), {"japan", "usa", "europe"})

    def test_world(self) -> None:
        self.assertEqual(regions_in("Game (World).7z"), {"world"})

    def test_space_separated_regions(self) -> None:
        self.assertEqual(regions_in("Game (Japan USA).7z"), {"japan", "usa"})

    def test_multiword_region(self) -> None:
        self.assertEqual(regions_in("Game (Latin America).7z"), {"latin america"})

    def test_non_region_tags_are_ignored(self) -> None:
        for name in ("Game (Rev 1).7z", "Game (1998).7z", "Game (M3).7z",
                     "Game (Beta) (Unl).7z", "Game (En,Fr,De).7z"):
            self.assertEqual(regions_in(name), frozenset(), name)

    def test_bracket_shorthand(self) -> None:
        self.assertEqual(regions_in("Game [U].nes"), {"usa"})


class LanguageTagTests(unittest.TestCase):
    def test_language_list(self) -> None:
        self.assertEqual(languages_in("Game (En,Fr,De).7z"), {"en", "fr", "de"})

    def test_aliases(self) -> None:
        self.assertEqual(languages_in("Game (Eng) (Ger) (Spa).7z"),
                         {"en", "de", "es"})

    def test_three_letter_iso(self) -> None:
        self.assertEqual(languages_in("Game (Jpn).7z"), {"ja"})

    def test_translation_tag(self) -> None:
        self.assertEqual(languages_in("Game (Japan) [T+Eng].nes"), {"en"})

    def test_non_language_tags_are_ignored(self) -> None:
        for name in ("Game (M3).7z", "Game (USA).7z", "Game (Rev 1).7z"):
            self.assertEqual(languages_in(name), frozenset(), name)


class FilterTests(unittest.TestCase):
    def test_include_region(self) -> None:
        self.assertTrue(matches_filters("Game (USA).7z", regions=("USA",)))
        self.assertTrue(matches_filters("Game (Japan, USA).7z", regions=("USA",)))
        self.assertFalse(matches_filters("Game (Japan).7z", regions=("USA",)))
        self.assertTrue(matches_filters("Game.7z", regions=("USA",)))  # untagged

    def test_world_is_not_implicit(self) -> None:
        self.assertFalse(matches_filters("Game (World).7z", regions=("USA",)))
        self.assertTrue(matches_filters("Game (World).7z", regions=("USA", "World")))

    def test_exclude_region(self) -> None:
        self.assertFalse(matches_filters("Game (Japan).7z", exclude_regions=("Japan",)))
        self.assertTrue(matches_filters("Game (Japan, USA).7z",
                                        exclude_regions=("Japan",)))
        self.assertTrue(matches_filters("Game (USA).7z",
                                        exclude_regions=("Japan",)))

    def test_include_language(self) -> None:
        self.assertTrue(matches_filters("Game (En,Fr).7z", languages=("En",)))
        self.assertFalse(matches_filters("Game (Fr,De).7z", languages=("En",)))
        self.assertTrue(matches_filters("Game (M3).7z", languages=("En",)))
        self.assertTrue(matches_filters("Game.7z", languages=("En",)))

    def test_exclude_language(self) -> None:
        self.assertFalse(matches_filters("Game (Fr).7z", exclude_languages=("Fr",)))
        self.assertTrue(matches_filters("Game (En,Fr).7z",
                                        exclude_languages=("Fr",)))

    def test_combined_filters(self) -> None:
        name = "Game (Japan, USA) (En,Ja).7z"
        self.assertTrue(matches_filters(name, regions=("USA",), exclude_regions=("Japan",),
                                        languages=("En",)))
        self.assertFalse(matches_filters(name, regions=("Europe",)))


class NormalisationTests(unittest.TestCase):
    def test_regions(self) -> None:
        self.assertEqual(normalize_regions(["USA,World"]), ("usa", "world"))
        self.assertEqual(normalize_regions(["Japan", "jp"]), ("japan",))

    def test_languages(self) -> None:
        self.assertEqual(normalize_languages(["English,Fr"]), ("en", "fr"))
        self.assertEqual(normalize_languages(["Eng", "en"]), ("en",))


class FormatTagTests(unittest.TestCase):
    def test_regions_and_languages(self) -> None:
        self.assertEqual(format_tags("Game (USA, Europe) (En,Fr).7z"),
                         "Europe, USA \u00b7 En, Fr")

    def test_world(self) -> None:
        self.assertEqual(format_tags("Game (World).7z"), "World")

    def test_untagged_is_blank(self) -> None:
        self.assertEqual(format_tags("Game (Rev 1).7z"), "")


class OptionsTests(unittest.TestCase):
    def test_extension_and_region(self) -> None:
        opts = Options(filter_exts=(".7z",), regions=("USA",))
        self.assertTrue(opts.name_allowed("Game (USA).7z"))
        self.assertFalse(opts.name_allowed("Game (Japan).7z"))
        self.assertFalse(opts.name_allowed("Game (USA).zip"))

    def test_english_only_shorthand(self) -> None:
        opts = Options(languages=("En",))
        self.assertTrue(opts.name_allowed("Game (En,Fr).7z"))
        self.assertFalse(opts.name_allowed("Game (Ja).7z"))
        self.assertTrue(opts.name_allowed("Game.7z"))


if __name__ == "__main__":
    unittest.main()
