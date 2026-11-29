"""Determinate progress and ETA estimation for scans, size checks and downloads.

The GUI never shows an indeterminate (marquee) bar: every phase reports how
much work is done out of how much is known. :class:`ProgressEstimator` turns
those counts into a display fraction that never goes backwards, never reaches
100% before the phase has really finished, and an ETA based on a moving
average of the observed rate.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Largest fraction shown while a phase is still running.
RUNNING_CAP = 0.99


@dataclass
class ProgressEstimator:
    """Tracks samples of ``(time, done)`` and derives a fraction and an ETA.

    *smoothing* is the weight of the newest rate sample in the moving average
    (0 < smoothing <= 1). Samples are cumulative counts; *now* values are
    seconds on any monotonic clock.
    """

    smoothing: float = 0.3
    _fraction: float = field(default=0.0, init=False)
    _rate: float = field(default=0.0, init=False)
    _last_done: float | None = field(default=None, init=False)
    _last_time: float | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if not 0 < self.smoothing <= 1:
            raise ValueError("smoothing must be in (0, 1]")

    # -- sampling ---------------------------------------------------------- #
    def add_sample(self, done: float, now: float) -> None:
        """Record that *done* units were finished at time *now*.

        Samples that go backwards (a retry or a reset) do not change the rate;
        they only restart the baseline.
        """
        if self._last_done is not None and self._last_time is not None:
            elapsed = now - self._last_time
            advanced = done - self._last_done
            if elapsed > 0 and advanced > 0:
                instant = advanced / elapsed
                if self._rate <= 0:
                    self._rate = instant
                else:
                    self._rate = (self.smoothing * instant
                                  + (1 - self.smoothing) * self._rate)
        self._last_done = done
        self._last_time = now

    @property
    def rate(self) -> float:
        """Smoothed throughput in units per second (0 when unknown)."""
        return self._rate

    # -- outputs ----------------------------------------------------------- #
    def fraction(self, done: float, total: float, finished: bool = False) -> float:
        """Display fraction in ``[0, 1]``; monotonic across calls.

        While running the value is capped at :data:`RUNNING_CAP`. It becomes
        exactly 1.0 only when *finished* is true.
        """
        if finished:
            self._fraction = 1.0
            return 1.0
        if total and total > 0:
            raw = max(0.0, min(1.0, done / total))
        else:
            raw = 0.0
        raw = min(raw, RUNNING_CAP)
        if raw > self._fraction:
            self._fraction = raw
        return self._fraction

    def eta_seconds(self, done: float, total: float) -> float | None:
        """Seconds left at the smoothed rate, or ``None`` when unknown."""
        remaining = (total or 0) - done
        if remaining <= 0:
            return 0.0 if total else None
        if self._rate <= 0:
            return None
        return remaining / self._rate

    def reset(self) -> None:
        self._fraction = 0.0
        self._rate = 0.0
        self._last_done = None
        self._last_time = None


def estimate_total_bytes(sizes: list[int | None]) -> int:
    """Total size of a download run, using the average for unknown sizes.

    Known sizes are summed exactly. Each unknown file counts as the average of
    the known ones, so the bar does not jump to the end when sizes are missing.
    """
    known = [size for size in sizes if size is not None and size >= 0]
    unknown = len(sizes) - len(known)
    total = sum(known)
    if unknown and known:
        total += int(round(unknown * (total / len(known))))
    return total
