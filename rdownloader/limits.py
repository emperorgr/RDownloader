"""Rolling 24-hour download allowance, tracked locally per site."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from .util import write_atomic

WINDOW_SECONDS = 24 * 60 * 60
_USAGE_PATTERNS = (
    re.compile(r"(\d+)\s*(?:of|/|out\s+of)\s*(\d+)\s*(?:files?|downloads?)",
               re.IGNORECASE),
    re.compile(r"(\d+)\s*(?:files?|downloads?)\s*(?:of|/|out\s+of)\s*(\d+)",
               re.IGNORECASE),
)


def parse_usage_text(text: str) -> tuple[int, int] | None:
    """Find ``10 of 100 files in the last 24 hours`` in page text."""
    flat = re.sub(r"\s+", " ", str(text or ""))
    for pattern in _USAGE_PATTERNS:
        for match in pattern.finditer(flat):
            used, limit = int(match.group(1)), int(match.group(2))
            if limit <= 0 or used < 0:
                continue
            window = flat[max(0, match.start() - 120):match.end() + 120].lower()
            if "24" in window and ("hour" in window or "hr" in window):
                return used, limit
    return None



class DailyLimits:
    """Counts successful downloads per site in a rolling 24-hour window.

    The remote server enforces its own allowance; this ledger keeps the app from
    wasting requests on files that would be rejected, and shows what remains.
    """

    def __init__(self, path: Path, clock=time.time) -> None:  # noqa: ANN001
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.Lock()

    def _read(self) -> dict[str, list[float]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        events = payload.get("events") if isinstance(payload, dict) else None
        if not isinstance(events, dict):
            return {}
        result: dict[str, list[float]] = {}
        for site, values in events.items():
            if not isinstance(values, list):
                continue
            stamps: list[float] = []
            for value in values:
                try:
                    stamps.append(float(value))
                except (TypeError, ValueError):
                    continue
            result[str(site)] = stamps
        return result

    def _pruned(self, events: dict[str, list[float]], now: float) -> dict[str, list[float]]:
        cutoff = now - WINDOW_SECONDS
        return {site: [stamp for stamp in stamps if stamp > cutoff]
                for site, stamps in events.items() if any(stamp > cutoff for stamp in stamps)}

    def used(self, site_id: str) -> int:
        with self._lock:
            now = self.clock()
            return len(self._pruned(self._read(), now).get(site_id, ()))

    def remaining(self, site_id: str, limit: int) -> int:
        if limit <= 0:
            return 0
        return max(0, limit - self.used(site_id))

    def record(self, site_id: str, count: int = 1) -> None:
        if count <= 0:
            return
        with self._lock:
            now = self.clock()
            events = self._pruned(self._read(), now)
            events.setdefault(site_id, []).extend([now] * count)
            self._write(events)

    def set_used(self, site_id: str, count: int) -> None:
        """Replace the local count with an authoritative server-reported value."""
        with self._lock:
            now = self.clock()
            events = self._pruned(self._read(), now)
            events[site_id] = [now] * max(0, int(count))
            self._write(events)

    def _write(self, events: dict[str, list[float]]) -> None:
        payload = {"version": 1, "events": events}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.path, json.dumps(payload))
        except OSError:
            pass

    def clear(self, site_id: str | None = None) -> None:
        with self._lock:
            if site_id is None:
                events: dict[str, list[float]] = {}
            else:
                events = self._read()
                events.pop(site_id, None)
            self._write(events)
