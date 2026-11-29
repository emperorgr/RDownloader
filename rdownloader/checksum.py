"""Checksum manifests and file digests.

Accepted manifest formats:

* GNU/BSD ``sha256sum`` output::

    <hex>  Game.7z
    SHA256 (Game.7z) = <hex>

* CSV/TSV with ``path,hash[,algorithm]`` (a header row is optional)
* JSON: ``{"algorithm": "sha256", "files": {"Game.7z": "<hex>"}}``,
  a flat ``{"Game.7z": "<hex>"}`` map, or a list of records with a
  ``path``/``file`` key and a hash field.

The algorithm is inferred from the digest length when it is not given:
8 = CRC32, 32 = MD5, 40 = SHA-1, 64 = SHA-256, 128 = SHA-512.
Paths are matched case-insensitively with ``/`` or ``\\`` separators, and a
basename fallback is used only when that name is unique in the manifest.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree

from .util import fs_path

_HASH_LENGTHS = {8: "crc32", 32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
_BSD_RE = re.compile(r"^(?P<algorithm>[A-Za-z0-9-]+)\s*\((?P<path>.+)\)\s*=\s*(?P<digest>\S+)")
_GNU_RE = re.compile(r"^(?P<digest>[0-9a-fA-F]+)\s+[* ]?(?P<path>.+)$")
_PATH_KEYS = ("path", "file", "name", "url", "relative")
_HASH_KEYS = ("hash", "checksum", "digest", "sha256", "sha1", "md5", "sha512", "crc32")


class ChecksumError(ValueError):
    """Raised when a manifest cannot be read or contains no usable entries."""


@dataclass(frozen=True, slots=True)
class ChecksumEntry:
    algorithm: str
    digest: str


def _normalise_path(value: str) -> str:
    value = unquote(str(value or "")).replace("\\", "/")
    value = re.sub(r"^\./+", "", value.strip())
    while value.startswith("./"):
        value = value[2:]
    return value.strip("/").lower()


def _algorithm_for(digest: str, declared: str = "") -> str | None:
    declared = declared.strip().lower()
    if declared == "crc":
        declared = "crc32"
    if declared:
        return declared if declared in _HASH_LENGTHS.values() else None
    return _HASH_LENGTHS.get(len(digest))


def _entry(digest: str, declared: str = "") -> ChecksumEntry | None:
    digest = str(digest or "").strip()
    if digest.lower().startswith(("sha256:", "sha1:", "md5:", "sha512:", "crc32:")):
        prefix, digest = digest.split(":", 1)
        declared = declared or prefix
        digest = digest.strip()
    if not digest or not _HEX_RE.match(digest):
        return None
    algorithm = _algorithm_for(digest, declared)
    if algorithm is None:
        return None
    return ChecksumEntry(algorithm, digest.lower())


class ChecksumIndex:
    """Lookup table from a relative path (or unique file name) to a digest."""

    def __init__(self, entries: dict[str, ChecksumEntry] | None = None) -> None:
        self._by_path: dict[str, ChecksumEntry] = {}
        self._by_name: dict[str, ChecksumEntry | None] = {}
        self._display: dict[str, str] = {}
        for path, entry in (entries or {}).items():
            self._add(path, entry)

    def _add(self, path: str, entry: ChecksumEntry) -> None:
        key = _normalise_path(path)
        if not key:
            return
        self._by_path.setdefault(key, entry)
        self._display.setdefault(key, str(path))
        name = key.rsplit("/", 1)[-1]
        if name in self._by_name and self._by_name[name] != entry:
            self._by_name[name] = None  # ambiguous
        else:
            self._by_name.setdefault(name, entry)

    @staticmethod
    def key(path: str) -> str:
        return _normalise_path(path)

    def items(self) -> list[tuple[str, ChecksumEntry]]:
        """Original paths and entries, normalized for comparison."""
        return [(self._display[key], entry) for key, entry in self._by_path.items()]

    def __len__(self) -> int:
        return len(self._by_path)

    @classmethod
    def load(cls, path: Path) -> ChecksumIndex:
        path = Path(path)
        try:
            with open(path, "rb") as handle:
                head = handle.read(4096).lstrip()
        except OSError as error:
            raise ChecksumError(f"cannot read {path}: {error}") from error
        if head.startswith(b"<"):
            return cls._parse_dat_file(path)
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError as error:
            raise ChecksumError(f"cannot read {path}: {error}") from error
        return cls.parse(text, source=str(path))

    @classmethod
    def parse(cls, text: str, source: str = "manifest") -> ChecksumIndex:
        stripped = text.lstrip()
        if stripped.startswith(("{", "[")):
            return cls._parse_json(text, source)
        if stripped.startswith("<"):
            return cls._parse_dat_text(text, source)
        return cls._parse_text(text, source)

    # -- JSON --------------------------------------------------------------- #
    @classmethod
    def _parse_json(cls, text: str, source: str) -> ChecksumIndex:
        try:
            payload = json.loads(text)
        except ValueError as error:
            raise ChecksumError(f"{source}: invalid JSON ({error})") from error

        default_algorithm = ""
        records: dict[str, ChecksumEntry] = {}
        if isinstance(payload, dict):
            default_algorithm = str(payload.get("algorithm") or "")
            files = payload.get("files")
            if isinstance(files, dict):
                items: list[dict] = [{"path": key, "hash": value}
                                     for key, value in files.items()]
            elif isinstance(files, list):
                items = files  # type: ignore[assignment]
            else:
                items = [{"path": key, "hash": value} for key, value in payload.items()
                         if isinstance(value, str)]
        elif isinstance(payload, list):
            items = payload
        else:
            raise ChecksumError(f"{source}: unsupported JSON root")

        for item in items:
            if not isinstance(item, dict):
                continue
            path = next((str(item[key]) for key in _PATH_KEYS if item.get(key)), "")
            digest = ""
            algorithm = ""
            for key in _HASH_KEYS:
                if item.get(key):
                    digest = str(item[key])
                    algorithm = str(item.get("algorithm") or (key if key in
                                                              _HASH_LENGTHS.values()
                                                              else ""))
                    break
            entry = _entry(digest, algorithm or default_algorithm)
            if path and entry:
                records[path] = entry

        if not records:
            raise ChecksumError(f"{source}: no checksum records found")
        return cls(records)

    # -- DAT / XML ---------------------------------------------------------- #
    @staticmethod
    def _rom_record(element) -> tuple[str, ChecksumEntry] | None:  # noqa: ANN001
        name = (element.get("name") or "").strip()
        if not name:
            return None
        for algorithm in ("sha1", "sha256", "md5", "crc"):
            value = element.get(algorithm)
            if value:
                entry = _entry(value, algorithm)
                if entry is not None:
                    return name, entry
        return None

    @classmethod
    def _parse_dat_file(cls, path: Path) -> ChecksumIndex:
        records: dict[str, ChecksumEntry] = {}
        try:
            for _, element in ElementTree.iterparse(path, events=("end",)):
                if element.tag.rsplit("}", 1)[-1] == "rom":
                    parsed = cls._rom_record(element)
                    if parsed is not None:
                        records[parsed[0]] = parsed[1]
                element.clear()
        except (ElementTree.ParseError, OSError) as error:
            raise ChecksumError(f"{path}: invalid DAT/XML ({error})") from error
        if not records:
            raise ChecksumError(f"{path}: no <rom> entries found")
        return cls(records)

    @classmethod
    def _parse_dat_text(cls, text: str, source: str) -> ChecksumIndex:
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as error:
            raise ChecksumError(f"{source}: invalid DAT/XML ({error})") from error
        records = {}
        for element in root.iter():
            if element.tag.rsplit("}", 1)[-1] != "rom":
                continue
            parsed = cls._rom_record(element)
            if parsed is not None:
                records[parsed[0]] = parsed[1]
        if not records:
            raise ChecksumError(f"{source}: no <rom> entries found")
        return cls(records)

    # -- text formats ------------------------------------------------------- #
    @classmethod
    def _parse_text(cls, text: str, source: str) -> ChecksumIndex:
        records: dict[str, ChecksumEntry] = {}
        for raw in text.splitlines():
            line = raw.strip().lstrip("\ufeff")
            if not line or line.startswith(("#", ";")):
                continue

            match = _BSD_RE.match(line)
            if match:
                entry = _entry(match.group("digest"), match.group("algorithm"))
                if entry:
                    records[match.group("path").strip()] = entry
                continue

            if "," in line or "\t" in line:
                parsed = cls._parse_delimited(line)
                if parsed is not None:
                    path, entry = parsed
                    records[path] = entry
                    continue

            match = _GNU_RE.match(line)
            if match:
                entry = _entry(match.group("digest"))
                if entry:
                    records[match.group("path").strip()] = entry

        if not records:
            raise ChecksumError(f"{source}: no checksum lines found")
        return cls(records)

    @staticmethod
    def _parse_delimited(line: str) -> tuple[str, ChecksumEntry] | None:
        separator = "\t" if "\t" in line else ","
        parts = [part.strip() for part in line.split(separator)]
        if len(parts) < 2:
            return None
        lowered = [part.lower() for part in parts]
        if lowered[0] in ("path", "file", "name") and any(
                key in lowered[1] for key in ("hash", "checksum", "digest")):
            return None  # header row

        path, digest = parts[0], parts[1]
        declared = parts[2] if len(parts) > 2 else ""
        entry = _entry(digest, declared)
        if entry is None and len(parts) >= 3:
            # Some exports put the algorithm first: "sha256,<hash>,<path>".
            entry = _entry(parts[1], parts[0])
            path = parts[2]
        if entry is None or not path:
            return None
        return path, entry

    # -- lookup ------------------------------------------------------------- #
    def lookup(self, relative_path: str = "", file_url: str = "") -> ChecksumEntry | None:
        candidates: list[str] = []
        if relative_path:
            candidates.append(_normalise_path(relative_path))
        if file_url:
            candidates.append(_normalise_path(urlparse(file_url).path))
            candidates.append(_normalise_path(urlparse(file_url).path.rsplit("/", 1)[-1]))
        for key in candidates:
            if key in self._by_path:
                return self._by_path[key]
        for key in candidates:
            name = key.rsplit("/", 1)[-1]
            if name and self._by_name.get(name):
                return self._by_name[name]
        return None


def file_digest(path: Path, algorithm: str, chunk_size: int = 1024 * 1024) -> str:
    """Digest of *path* as a lowercase hex string."""
    algorithm = algorithm.lower()
    if algorithm == "crc32":
        value = 0
        with open(fs_path(path), "rb") as handle:
            for block in iter(lambda: handle.read(chunk_size), b""):
                value = zlib.crc32(block, value)
        return f"{value & 0xFFFFFFFF:08x}"
    try:
        hasher = hashlib.new(algorithm)
    except (ValueError, TypeError) as error:
        raise ChecksumError(f"unsupported algorithm: {algorithm}") from error
    with open(fs_path(path), "rb") as handle:
        for block in iter(lambda: handle.read(chunk_size), b""):
            hasher.update(block)
    return hasher.hexdigest()


@dataclass(frozen=True, slots=True)
class VerifyResult:
    path: Path
    relative: str
    algorithm: str
    expected: str
    actual: str
    missing: bool = False

    @property
    def ok(self) -> bool:
        return not self.missing and self.actual == self.expected


def verify_tree(root: Path, index: ChecksumIndex, stop_check=None,  # noqa: ANN001
                progress=None) -> list[VerifyResult]:  # noqa: ANN001
    """Hash the files under *root* and report missing manifest entries too."""
    root = Path(root)
    results: list[VerifyResult] = []
    verified: set[str] = set()
    stopped = False
    for directory, _subdirs, filenames in os.walk(root):
        for filename in filenames:
            path = Path(directory) / filename
            relative = path.relative_to(root).as_posix()
            entry = index.lookup(relative)
            if entry is None:
                continue
            if stop_check is not None and stop_check():
                stopped = True
                break
            actual = file_digest(path, entry.algorithm)
            results.append(VerifyResult(path, relative, entry.algorithm,
                                        entry.digest, actual))
            verified.add(ChecksumIndex.key(relative))
            if progress is not None:
                progress(len(results))
        if stopped:
            break

    if not stopped and (stop_check is None or not stop_check()):
        for original, entry in index.items():
            if ChecksumIndex.key(original) in verified:
                continue
            relative = original.replace("\\", "/")
            path = root.joinpath(*relative.split("/"))
            results.append(VerifyResult(path, original, entry.algorithm,
                                        entry.digest, "", missing=True))
    return results
