"""Persist the unfinished part of a download run between sessions."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .util import write_atomic

VERSION = 1


def save_queue(path: Path, urls, overwrite=(), targets=None,  # noqa: ANN001
               base_url: str = "", output: str = "",
               checksum_manifest: str = "", limit_rate: str = "",
               registry_dir: str = "") -> bool:
    payload = {
        "version": VERSION,
        "created": datetime.now().isoformat(timespec="seconds"),
        "urls": [str(url) for url in urls if url],
        "overwrite": [str(url) for url in overwrite],
        "targets": {str(url): (str(target) if target else None)
                    for url, target in (targets or {}).items()},
        "base_url": base_url,
        "output": output,
        "checksum_manifest": checksum_manifest,
        "limit_rate": limit_rate,
        "registry_dir": registry_dir,
    }
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        write_atomic(Path(path), json.dumps(payload, ensure_ascii=False, indent=2))
        return True
    except OSError:
        return False


def load_queue(path: Path) -> dict | None:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("version") != VERSION:
        return None
    urls = payload.get("urls")
    if not isinstance(urls, list) or not urls:
        return None
    targets = payload.get("targets")
    if not isinstance(targets, dict):
        targets = {}
    overwrite = payload.get("overwrite")
    if not isinstance(overwrite, list):
        overwrite = []
    return {
        "created": str(payload.get("created") or ""),
        "urls": [str(url) for url in urls if url],
        "overwrite": {str(url) for url in overwrite},
        "targets": {str(url): (str(target) if target else None)
                    for url, target in targets.items()},
        "base_url": str(payload.get("base_url") or ""),
        "output": str(payload.get("output") or ""),
        "checksum_manifest": str(payload.get("checksum_manifest") or ""),
        "limit_rate": str(payload.get("limit_rate") or ""),
        "registry_dir": str(payload.get("registry_dir") or ""),
    }


def clear_queue(path: Path) -> bool:
    try:
        Path(path).unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
