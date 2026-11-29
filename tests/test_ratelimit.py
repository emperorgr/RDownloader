"""Token-bucket rate limiter tests (deterministic fake clock)."""

from __future__ import annotations

import threading
import unittest

from rdownloader.ratelimit import RateLimitCancelled, RateLimiter


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class RequestLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.time = FakeTime()
        self.limiter = RateLimiter(requests_per_second=2.0,
                                   clock=self.time.clock, sleep=self.time.sleep)

    def test_burst_is_allowed_then_paced(self) -> None:
        self.limiter.wait_request()
        self.limiter.wait_request()
        self.assertEqual(self.time.slept, [])

        self.limiter.wait_request()
        self.assertGreaterEqual(self.time.now, 0.5)
        self.assertLess(self.time.now, 0.7)

    def test_average_rate_is_respected(self) -> None:
        for _ in range(6):
            self.limiter.wait_request()
        # Six requests at two per second: four must wait, ~2 seconds total.
        self.assertGreaterEqual(self.time.now, 2.0)
        self.assertLess(self.time.now, 2.5)

    def test_unlimited_requests(self) -> None:
        limiter = RateLimiter(requests_per_second=0.0,
                              clock=self.time.clock, sleep=self.time.sleep)
        for _ in range(1000):
            limiter.wait_request()
        self.assertEqual(self.time.slept, [])
        self.assertFalse(limiter.request_limited)


class BandwidthLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.time = FakeTime()
        self.limiter = RateLimiter(bytes_per_second=1000.0,
                                   clock=self.time.clock, sleep=self.time.sleep)

    def test_large_charge_is_paced(self) -> None:
        self.limiter.wait_bytes(2500)
        self.assertGreaterEqual(self.time.now, 1.5)
        self.assertLess(self.time.now, 1.7)

    def test_small_charges_use_the_burst(self) -> None:
        self.limiter.wait_bytes(500)
        self.limiter.wait_bytes(500)
        self.assertEqual(self.time.slept, [])

    def test_zero_bytes_does_not_sleep(self) -> None:
        self.limiter.wait_bytes(0)
        self.assertEqual(self.time.slept, [])

    def test_unlimited_bandwidth(self) -> None:
        limiter = RateLimiter(bytes_per_second=0.0,
                              clock=self.time.clock, sleep=self.time.sleep)
        limiter.wait_bytes(10 * 1024 * 1024)
        self.assertEqual(self.time.slept, [])
        self.assertFalse(limiter.bandwidth_limited)


class HostRequestLimitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.time = FakeTime()
        self.limiter = RateLimiter(host_requests_per_second=2.0,
                                   clock=self.time.clock, sleep=self.time.sleep)

    def test_host_bursts_are_independent(self) -> None:
        self.assertTrue(self.limiter.host_request_limited)
        self.limiter.wait_request(host="a.example")
        self.limiter.wait_request(host="a.example")
        self.limiter.wait_request(host="b.example")
        self.limiter.wait_request(host="b.example")
        self.assertEqual(self.time.slept, [])

        self.limiter.wait_request(host="a.example")
        self.assertGreaterEqual(self.time.now, 0.5)
        self.assertLess(self.time.now, 0.7)

    def test_host_keys_are_case_insensitive(self) -> None:
        limiter = RateLimiter(host_requests_per_second=1.0,
                              clock=self.time.clock, sleep=self.time.sleep)
        limiter.wait_request(host="Example.COM")
        limiter.wait_request(host="example.com")
        self.assertGreaterEqual(self.time.now, 1.0)
        self.assertLess(self.time.now, 1.2)

    def test_missing_host_is_not_limited(self) -> None:
        limiter = RateLimiter(host_requests_per_second=1.0,
                              clock=self.time.clock, sleep=self.time.sleep)
        for _ in range(5):
            limiter.wait_request()
        self.assertEqual(self.time.slept, [])

    def test_global_and_host_limits_combine(self) -> None:
        limiter = RateLimiter(requests_per_second=10.0,
                              host_requests_per_second=1.0,
                              clock=self.time.clock, sleep=self.time.sleep)
        limiter.wait_request(host="example.com")
        limiter.wait_request(host="example.com")
        self.assertGreaterEqual(self.time.now, 1.0)
        self.assertLess(self.time.now, 1.2)

    def test_concurrent_hosts_share_one_bucket(self) -> None:
        limiter = RateLimiter(host_requests_per_second=1000.0)

        def worker() -> None:
            limiter.wait_request(host="example.com")

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(limiter._host_requests), 1)


class CancellationTests(unittest.TestCase):
    def test_stop_aborts_before_sleeping(self) -> None:
        time = FakeTime()
        limiter = RateLimiter(bytes_per_second=10.0,
                              clock=time.clock, sleep=time.sleep)
        with self.assertRaises(RateLimitCancelled):
            limiter.wait_bytes(1024, stop_check=lambda: True)
        self.assertEqual(time.slept, [])

    def test_stop_is_rechecked_after_a_slice(self) -> None:
        time = FakeTime()
        limiter = RateLimiter(bytes_per_second=1.0,
                              clock=time.clock, sleep=time.sleep)
        calls = {"count": 0}

        def stop_check() -> bool:
            calls["count"] += 1
            return calls["count"] >= 2

        with self.assertRaises(RateLimitCancelled):
            limiter.wait_bytes(100 * 1024, stop_check=stop_check)
        self.assertTrue(time.slept)


if __name__ == "__main__":
    unittest.main()
