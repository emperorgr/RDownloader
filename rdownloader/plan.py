"""Typed download plans and outcomes shared by the engine and CLI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DownloadPlan:
    """One file queued for download."""

    url: str
    dest: Path
    expected_size: int | None = None


@dataclass(frozen=True, slots=True)
class DownloadOutcome:
    """The reported result for one :class:`DownloadPlan`."""

    url: str
    dest: Path
    expected_size: int | None = None
    status: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status != "failed"
