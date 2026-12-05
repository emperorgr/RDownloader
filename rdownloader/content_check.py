"""Content check for Update rows: repacked 7z and zip archives count as current.

The size-first compare marks a file ``Update`` when its size differs. For a
``.7z`` or ``.zip`` whose site copy was merely repacked, the members inside are
identical but the container bytes differ. This module compares the member
signatures (see :mod:`archive_sig`) for rows that are already ``Update``, and
flips the identical ones to ``Current`` with the detail ``repacked``.

Nothing here touches Tk. :func:`check_update` is used inline while sizes are
fetched, so a repacked archive gets its final status in the same batch.
:func:`run_content_check` remains the fallback pass for rows whose size was
already known (for example from the scan cache); the GUI runs it in a worker
thread and applies the batches it reports on the GUI thread.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .archive_sig import (DIFFERENT, IDENTICAL, SignatureCache, compare_pair,
                          is_archive_pair)
from .util import CURRENT, UPDATE

#: Detail stored for a row that the content check flipped to Current.
REPACKED = "repacked"
#: Text shown in the Update column and the CSV report for such rows.
CURRENT_REPACKED_LABEL = "Current (repacked)"
#: Shown in the log sample only, for archives whose members really differ.
UPDATE_CHANGED_LABEL = "Update (content changed)"


@dataclass(frozen=True, slots=True)
class Candidate:
    """One ``Update`` row that is worth a content comparison."""

    url: str
    remote_size: int | None
    remote_date: str | None
    local_path: Path


@dataclass(slots=True)
class CheckTotals:
    compared: int = 0
    identical: int = 0
    different: int = 0
    unreadable: int = 0
    samples: list[str] = field(default_factory=list)

    def add(self, outcome: str) -> None:
        self.compared += 1
        if outcome == IDENTICAL:
            self.identical += 1
        elif outcome == DIFFERENT:
            self.different += 1
        else:
            self.unreadable += 1

    def line(self) -> str:
        return (f"Content check: {self.compared:,} archives compared, "
                f"{self.identical:,} identical (repacked, treated as current), "
                f"{self.different:,} different, {self.unreadable:,} unreadable")


def candidates_for(statuses: Mapping[str, str],
                   local_paths: Mapping[str, Path | None],
                   remote_sizes: Mapping[str, int | None],
                   remote_dates: Mapping[str, str | None] | None = None,
                   ) -> list[Candidate]:
    """``Update`` rows whose local and remote files are the same archive type.

    Only ``.7z``/``.7z`` and ``.zip``/``.zip`` pairs qualify. New rows never
    qualify. The order follows *statuses*.
    """
    dates = remote_dates or {}
    found: list[Candidate] = []
    for url, status in statuses.items():
        if status != UPDATE:
            continue
        local = local_paths.get(url)
        if local is None or not is_archive_pair(local, url):
            continue
        found.append(Candidate(url, remote_sizes.get(url), dates.get(url), Path(local)))
    return found


def apply_outcomes(statuses: dict[str, str], details: dict[str, str],
                   outcomes: Iterable[tuple[str, str]]) -> list[str]:
    """Flip identical ``Update`` rows to ``Current``; return the flipped URLs.

    Rows that are not ``Update`` (or whose archives differ or cannot be read)
    keep their status, so downloads and counts stay as they were.
    """
    flipped: list[str] = []
    for url, outcome in outcomes:
        if outcome != IDENTICAL or statuses.get(url) != UPDATE:
            continue
        statuses[url] = CURRENT
        details[url] = REPACKED
        flipped.append(url)
    return flipped


def check_update(client, cache: SignatureCache, *,  # noqa: ANN001
                 url: str, remote_size: int | None, remote_date: str | None,
                 local_path: Path, local_size: int | None) -> tuple[str, str | None]:
    """Content-check one ``Update`` row as soon as its remote size is known.

    Returns ``(CURRENT, REPACKED)`` when the sizes differ, both files are the
    same archive type and their members are identical. Anything else keeps
    ``(UPDATE, None)``. The signature cache is shared with the separate pass,
    so cached results are free.
    """
    if (remote_size is None or local_size is None
            or remote_size == local_size or not is_archive_pair(local_path, url)):
        return UPDATE, None
    outcome = compare_pair(client, cache, remote_url=url,
                           remote_size=remote_size, remote_date=remote_date,
                           local_path=local_path)
    if outcome == IDENTICAL:
        return CURRENT, REPACKED
    return UPDATE, None


def run_content_check(client, cache: SignatureCache,  # noqa: ANN001
                      candidates: Iterable[Candidate], *,
                      on_outcomes: Callable[[list[tuple[str, str]]], None] | None = None,
                      on_progress: Callable[[int, int, int], None] | None = None,
                      stop_check: Callable[[], bool] | None = None,
                      batch: int = 20,
                      progress_interval: float = 0.2) -> CheckTotals:
    """Compare every candidate, reporting outcomes in batches.

    *on_progress* receives ``(done, total, repacked_so_far)`` at most every
    *progress_interval* seconds (and once at the end), so a fast checker does
    not flood the GUI event queue. Stop is checked between archives: the
    archive in progress finishes, then the loop ends. The cache is flushed
    before returning.
    """
    items = list(candidates)
    totals = CheckTotals()
    pending: list[tuple[str, str]] = []
    last_progress = 0.0
    try:
        for index, candidate in enumerate(items, start=1):
            if stop_check is not None and stop_check():
                break
            outcome = compare_pair(client, cache, remote_url=candidate.url,
                                   remote_size=candidate.remote_size,
                                   remote_date=candidate.remote_date,
                                   local_path=candidate.local_path)
            totals.add(outcome)
            if outcome == DIFFERENT and len(totals.samples) < 5:
                totals.samples.append(candidate.url)
            pending.append((candidate.url, outcome))
            if len(pending) >= batch:
                if on_outcomes is not None:
                    on_outcomes(list(pending))
                pending.clear()
            if on_progress is not None:
                now = time.monotonic()
                if index == len(items) or now - last_progress >= progress_interval:
                    on_progress(index, len(items), totals.identical)
                    last_progress = now
        if pending and on_outcomes is not None:
            on_outcomes(list(pending))
    finally:
        cache.flush()
    return totals


__all__ = [
    "Candidate", "CheckTotals", "CURRENT_REPACKED_LABEL", "REPACKED",
    "UPDATE_CHANGED_LABEL", "apply_outcomes", "candidates_for", "check_update",
    "run_content_check",
]
