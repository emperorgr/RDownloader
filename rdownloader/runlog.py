"""Per-run audit manifests written into the output folder."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .util import write_atomic

RUN_DIR = ".rdownloader_runs"


@dataclass
class RunItem:
    url: str
    status: str
    path: str = ""
    size: int = 0
    error: str = ""


@dataclass
class RunManifest:
    """Collects the outcome of one download run and saves it as JSON."""

    output: Path
    base_url: str = ""
    started: datetime = field(default_factory=datetime.now)
    finished: datetime | None = None
    items: list[RunItem] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, url: str, status: str, path: str = "", size: int = 0,
            error: str = "") -> None:
        with self._lock:
            self.items.append(RunItem(url, status, path, int(size or 0), error))

    def finish(self) -> Path | None:
        self.finished = datetime.now()
        return self.save()

    def save(self) -> Path | None:
        payload = {
            "version": 1,
            "started": self.started.isoformat(timespec="seconds"),
            "finished": (self.finished or datetime.now()).isoformat(timespec="seconds"),
            "base_url": self.base_url,
            "output": str(self.output),
            "counts": self.counts(),
            "items": [asdict(item) for item in self.items],
        }
        folder = Path(self.output) / RUN_DIR
        stamp = self.started.strftime("%Y%m%d-%H%M%S-%f")
        path = folder / f"run-{stamp}.json"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            write_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))
        except OSError:
            return None
        return path

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        return counts
