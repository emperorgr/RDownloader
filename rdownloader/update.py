"""Update manifest handling and hash-verified downloads.

The manifest is JSON served over HTTPS::

    {
      "version": "1.1.0",
      "url": "https://example.com/RDownloader.exe",
      "sha256": "<64 hex characters>",
      "notes": "What changed",
      "page_url": "https://example.com/releases"
    }

Only HTTPS downloads are accepted (plain HTTP is allowed for localhost so the
tests and a local release mirror can run). The binary is always verified
against the manifest digest before it can replace the running executable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests

MAX_DOWNLOAD_BYTES = 250 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class UpdateError(Exception):
    """Raised when a manifest or update download cannot be trusted."""


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    version: str
    url: str
    sha256: str
    notes: str = ""
    page_url: str = ""


def version_key(version: str) -> tuple[int, ...]:
    """Comparable numeric key for a dotted version (``v1.2.3`` -> ``(1, 2, 3)``)."""
    text = str(version or "").strip().lstrip("vV")
    text = text.split("+", 1)[0].split("-", 1)[0]
    parts: list[int] = []
    for piece in text.split("."):
        match = re.match(r"\d+", piece.strip())
        parts.append(int(match.group(0)) if match else 0)
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def is_newer(current: str, candidate: str) -> bool:
    return version_key(candidate) > version_key(current)


def _allowed_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.netloc:
        return True
    return parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")


def parse_manifest(text: str) -> UpdateInfo:
    try:
        payload = json.loads(text)
    except ValueError as error:
        raise UpdateError(f"invalid update manifest: {error}") from error
    if not isinstance(payload, dict):
        raise UpdateError("invalid update manifest: expected a JSON object")

    version = str(payload.get("version") or "").strip()
    url = str(payload.get("url") or "").strip()
    digest = str(payload.get("sha256") or "").strip().lower()
    if not version:
        raise UpdateError("update manifest is missing 'version'")
    if not url or not _allowed_url(url):
        raise UpdateError("update manifest needs an HTTPS 'url' "
                          "(HTTP is only allowed for localhost)")
    if not _SHA256_RE.match(digest):
        raise UpdateError("update manifest needs a 64-character SHA-256 digest")
    return UpdateInfo(version, url, digest, str(payload.get("notes") or ""),
                      str(payload.get("page_url") or ""))


def fetch_manifest(url: str, timeout: float = 10.0) -> UpdateInfo:
    try:
        with requests.get(url, timeout=timeout) as response:
            response.raise_for_status()
            return parse_manifest(response.text)
    except requests.RequestException as error:
        raise UpdateError(f"could not check for updates: {error}") from error


def download_update(info: UpdateInfo, destination: Path, timeout: float = 60.0,
                    progress=None) -> Path:  # noqa: ANN001
    """Download and verify an update, returning the final path."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".part")
    hasher = hashlib.sha256()
    received = 0
    try:
        with requests.get(info.url, stream=True, timeout=timeout) as response:
            response.raise_for_status()
            with open(temporary, "wb") as handle:
                for chunk in response.iter_content(1024 * 1024):
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > MAX_DOWNLOAD_BYTES:
                        raise UpdateError("update download is larger than expected")
                    handle.write(chunk)
                    hasher.update(chunk)
                    if progress is not None:
                        progress(received)
        actual = hasher.hexdigest()
        if actual != info.sha256:
            raise UpdateError("update checksum mismatch: expected "
                              f"{info.sha256}, got {actual}")
        os.replace(temporary, destination)
        return destination
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass
