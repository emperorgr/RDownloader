"""Region and language tags in ROM file names.

ROM sets (No-Intro, GoodTools, Redump, ...) put metadata in parentheses and
brackets::

    Sonic (USA) (En,Fr,De) (Rev 1).md
    Akumajou Dracula (Japan) [T+Eng].nes
    Game (Europe, Australia) (En,Fr,Es).7z

This module extracts those tags and applies include/exclude filters. Files
without a recognised tag are treated as *unknown* and are kept: most untagged
ROMs have no language information at all, so dropping them would hide obvious
English titles. Use the region filter for a stricter policy.
"""

from __future__ import annotations

import re

_TAG_RE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")
_SPLIT_RE = re.compile(r"\s*[,/&+]\s*")

#: Recognised region names (canonical, lower-case) and their aliases.
_REGION_ALIASES = {
    "usa": "usa", "us": "usa", "u.s.a": "usa", "u.s.a.": "usa",
    "united states": "usa", "north america": "usa",
    "europe": "europe", "eur": "europe", "pal": "europe",
    "uk": "uk", "united kingdom": "uk", "england": "uk",
    "japan": "japan", "jp": "japan", "jpn": "japan",
    "world": "world", "wld": "world",
    "asia": "asia",
    "korea": "korea", "south korea": "korea", "kr": "korea",
    "china": "china", "cn": "china",
    "taiwan": "taiwan", "tw": "taiwan",
    "hong kong": "hong kong", "hk": "hong kong",
    "brazil": "brazil", "br": "brazil",
    "australia": "australia", "au": "australia",
    "germany": "germany", "deutschland": "germany",
    "france": "france",
    "spain": "spain",
    "italy": "italy",
    "netherlands": "netherlands", "holland": "netherlands",
    "sweden": "sweden",
    "norway": "norway",
    "denmark": "denmark",
    "finland": "finland",
    "poland": "poland",
    "russia": "russia",
    "canada": "canada",
    "mexico": "mexico",
    "latin america": "latin america",
    "new zealand": "new zealand",
    "india": "india",
    "argentina": "argentina",
    "portugal": "portugal",
    "greece": "greece",
    "turkey": "turkey",
    "israel": "israel",
    "south africa": "south africa",
}

#: GoodTools-style shorthand: (U), (E), (J), (W), (UE), (JU), ...
_REGION_SHORTHAND = {
    "u": "usa", "e": "europe", "j": "japan", "w": "world",
    "a": "asia", "k": "korea", "c": "china", "t": "taiwan",
}

#: Language aliases mapped to canonical ISO 639-1 codes.
_LANGUAGE_ALIASES = {
    "en": "en", "eng": "en", "english": "en",
    "fr": "fr", "fre": "fr", "fra": "fr", "french": "fr",
    "de": "de", "ger": "de", "deu": "de", "german": "de",
    "es": "es", "spa": "es", "spanish": "es",
    "it": "it", "ita": "it", "italian": "it",
    "nl": "nl", "dut": "nl", "nld": "nl", "dutch": "nl",
    "pt": "pt", "por": "pt", "portuguese": "pt",
    "sv": "sv", "swe": "sv", "swedish": "sv",
    "no": "no", "nor": "no", "norwegian": "no",
    "da": "da", "dan": "da", "danish": "da",
    "fi": "fi", "fin": "fi", "finnish": "fi",
    "pl": "pl", "pol": "pl", "polish": "pl",
    "ru": "ru", "rus": "ru", "russian": "ru",
    "ja": "ja", "jpn": "ja", "japanese": "ja",
    "ko": "ko", "kor": "ko", "korean": "ko",
    "zh": "zh", "chi": "zh", "zho": "zh", "chinese": "zh",
    "ca": "ca", "cat": "ca", "catalan": "ca",
    "cs": "cs", "cze": "cs", "ces": "cs", "czech": "cs",
    "hu": "hu", "hun": "hu", "hungarian": "hu",
    "tr": "tr", "tur": "tr", "turkish": "tr",
    "el": "el", "gre": "el", "greek": "el",
    "he": "he", "heb": "he", "hebrew": "he",
    "ar": "ar", "ara": "ar", "arabic": "ar",
}

ENGLISH = "en"


def _groups(name: str) -> list[str]:
    return [group.strip() for group in _TAG_RE.findall(name or "")]


def _region_aliases(values) -> list[str]:  # noqa: ANN001
    out: list[str] = []
    for value in values:
        for part in re.split(r"[,;]", str(value)):
            part = part.strip().lower().rstrip(".")
            if not part:
                continue
            canonical = _REGION_ALIASES.get(part, _REGION_ALIASES.get(part + "."))
            out.append(canonical or part)
    return out


def _language_aliases(values) -> list[str]:  # noqa: ANN001
    out: list[str] = []
    for value in values:
        for part in re.split(r"[,;]", str(value)):
            part = part.strip().lower()
            if not part:
                continue
            out.append(_LANGUAGE_ALIASES.get(part, part))
    return out


def normalize_regions(values) -> tuple[str, ...]:  # noqa: ANN001
    """Canonicalise a CSV/iterable of region names for comparison."""
    seen: list[str] = []
    for value in _region_aliases(values):
        if value and value not in seen:
            seen.append(value)
    return tuple(seen)


def normalize_languages(values) -> tuple[str, ...]:  # noqa: ANN001
    """Canonicalise a CSV/iterable of language codes for comparison."""
    seen: list[str] = []
    for value in _language_aliases(values):
        if value and value not in seen:
            seen.append(value)
    return tuple(seen)


def _regions_from_group(group: str) -> set[str]:
    text = group.strip().lower()
    if not text:
        return set()
    if text in _REGION_ALIASES:
        return {_REGION_ALIASES[text]}

    found: set[str] = set()
    matched = False
    for part in _SPLIT_RE.split(text):
        part = part.strip()
        if not part:
            continue
        canonical = _REGION_ALIASES.get(part)
        if canonical:
            found.add(canonical)
            matched = True
            continue
        if re.fullmatch(r"[uejwakct]{1,4}", part):
            found.update(_REGION_SHORTHAND[letter] for letter in part)
            matched = True

    if not matched:
        words = text.split()
        if len(words) > 1 and all(word in _REGION_ALIASES for word in words):
            found.update(_REGION_ALIASES[word] for word in words)
    return found


def regions_in(name: str) -> frozenset[str]:
    """Canonical regions mentioned in *name* (empty when untagged)."""
    found: set[str] = set()
    for group in _groups(name):
        found.update(_regions_from_group(group))
    return frozenset(found)


def languages_in(name: str) -> frozenset[str]:
    """Canonical languages mentioned in *name* (empty when untagged)."""
    found: set[str] = set()
    for group in _groups(name):
        for part in re.split(r"[,/&+\s]+", group.lower()):
            part = part.strip().rstrip(".")
            if part in _LANGUAGE_ALIASES:
                found.add(_LANGUAGE_ALIASES[part])
    return frozenset(found)


def matches_filters(name: str, regions=(), exclude_regions=(),  # noqa: ANN001
                    languages=(), exclude_languages=()) -> bool:
    """Whether *name* passes the region/language rules.

    Files without region/language tags are kept, because the tags are optional.
    An exclusion only drops a file when *all* of its tags are excluded, so a
    ``(Japan, USA)`` release survives ``exclude_regions=("Japan",)``.
    """
    file_regions = regions_in(name)
    file_languages = languages_in(name)

    include_regions = frozenset(normalize_regions(regions))
    if include_regions and file_regions and not (file_regions & include_regions):
        return False
    excluded_regions = frozenset(normalize_regions(exclude_regions))
    if excluded_regions and file_regions and file_regions <= excluded_regions:
        return False

    include_languages = frozenset(normalize_languages(languages))
    if include_languages and file_languages and not (file_languages & include_languages):
        return False
    excluded_languages = frozenset(normalize_languages(exclude_languages))
    if excluded_languages and file_languages and file_languages <= excluded_languages:
        return False

    return True


def format_tags(name: str) -> str:
    """Compact "USA, World · En, Fr" text for the tree's Tags column."""
    regions = sorted(regions_in(name))
    languages = sorted(languages_in(name))

    def region_label(value: str) -> str:
        return value.upper() if len(value) <= 4 else value.title()

    def language_label(value: str) -> str:
        return value.capitalize()

    parts = []
    if regions:
        parts.append(", ".join(region_label(value) for value in regions))
    if languages:
        parts.append(", ".join(language_label(value) for value in languages))
    return " \u00b7 ".join(parts)
