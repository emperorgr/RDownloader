"""Thread-safe token-bucket rate limiting shared by all workers."""

from __future__ import annotations

import threading
import time


class RateLimitCancelled(Exception):
    """Raised when ``stop_check`` asks to abort a rate-limit wait."""


class _TokenBucket:
    """One token bucket with a one-second burst capacity."""

    def __init__(self, rate: float, clock, sleep) -> None:  # noqa: ANN001
        self.rate = max(0.0, float(rate))
        self.capacity = max(1.0, self.rate)
        self.tokens = self.capacity
        self.clock = clock
        self.sleep = sleep
        self.updated = clock()
        self.lock = threading.Lock()

    def charge(self, amount: float, stop_check=None) -> None:
        """Block until *amount* tokens are available, then take them."""
        if self.rate <= 0 or amount <= 0:
            return

        while True:
            with self.lock:
                now = self.clock()
                # A single charge may be larger than one second of throughput
                # (for example a 1 MiB chunk at 100 KiB/s); let the bucket fill
                # up to that amount instead of capping it below the request.
                capacity = max(self.capacity, amount)
                self.tokens = min(capacity,
                                  self.tokens + max(0.0, now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= amount:
                    self.tokens -= amount
                    return
                wait = (amount - self.tokens) / self.rate

            if stop_check is not None and stop_check():
                raise RateLimitCancelled()
            # Sleep outside the lock so other workers can make progress.
            self.sleep(min(wait, 0.2))


class RateLimiter:
    """Optional request-rate and bandwidth limits (0 means unlimited).

    Host limits are applied in addition to the global limits and use one bucket
    per URL host, created on first use.
    """

    def __init__(self, requests_per_second: float = 0.0,
                 bytes_per_second: float = 0.0,
                 clock=time.monotonic, sleep=time.sleep, *,
                 host_requests_per_second: float = 0.0,
                 host_bytes_per_second: float = 0.0) -> None:  # noqa: ANN001
        self._requests = (_TokenBucket(requests_per_second, clock, sleep)
                          if requests_per_second > 0 else None)
        self._bytes = (_TokenBucket(bytes_per_second, clock, sleep)
                       if bytes_per_second > 0 else None)
        self.bytes_per_second = max(0.0, float(bytes_per_second))
        self.host_requests_per_second = max(0.0, float(host_requests_per_second))
        self.host_bytes_per_second = max(0.0, float(host_bytes_per_second))
        self._clock = clock
        self._sleep = sleep
        self._host_requests: dict[str, _TokenBucket] = {}
        self._host_bytes: dict[str, _TokenBucket] = {}
        self._host_lock = threading.Lock()

    def _host_bucket(self, host: str | None, rate: float,
                     buckets: dict[str, _TokenBucket]) -> _TokenBucket | None:
        if rate <= 0 or not host:
            return None
        key = host.strip().lower()
        if not key:
            return None
        with self._host_lock:
            bucket = buckets.get(key)
            if bucket is None:
                bucket = _TokenBucket(rate, self._clock, self._sleep)
                buckets[key] = bucket
            return bucket

    def wait_request(self, stop_check=None, host: str | None = None) -> None:
        if self._requests is not None:
            self._requests.charge(1, stop_check)
        bucket = self._host_bucket(host, self.host_requests_per_second,
                                   self._host_requests)
        if bucket is not None:
            bucket.charge(1, stop_check)

    def wait_bytes(self, amount: int, stop_check=None,
                   host: str | None = None) -> None:
        if amount <= 0:
            return
        if self._bytes is not None:
            self._bytes.charge(float(amount), stop_check)
        bucket = self._host_bucket(host, self.host_bytes_per_second,
                                   self._host_bytes)
        if bucket is not None:
            bucket.charge(float(amount), stop_check)

    @property
    def request_limited(self) -> bool:
        return self._requests is not None

    @property
    def bandwidth_limited(self) -> bool:
        return self._bytes is not None

    @property
    def host_request_limited(self) -> bool:
        return self.host_requests_per_second > 0

    @property
    def host_bandwidth_limited(self) -> bool:
        return self.host_bytes_per_second > 0
