"""Tests for the determinate progress estimator."""

from __future__ import annotations

import unittest

from rdownloader.progress import RUNNING_CAP, ProgressEstimator, estimate_total_bytes


class ProgressEstimatorTests(unittest.TestCase):
    def test_fraction_tracks_done_over_total(self) -> None:
        estimator = ProgressEstimator()
        self.assertAlmostEqual(estimator.fraction(25, 100), 0.25)
        self.assertAlmostEqual(estimator.fraction(50, 100), 0.5)

    def test_fraction_never_exceeds_cap_until_finished(self) -> None:
        estimator = ProgressEstimator()
        self.assertLessEqual(estimator.fraction(100, 100), RUNNING_CAP)
        self.assertLessEqual(estimator.fraction(500, 100), RUNNING_CAP)
        self.assertEqual(estimator.fraction(100, 100, finished=True), 1.0)

    def test_fraction_is_monotonic(self) -> None:
        estimator = ProgressEstimator()
        values = [estimator.fraction(done, 100) for done in (10, 40, 25, 60, 30, 90)]
        self.assertEqual(values, sorted(values))
        self.assertAlmostEqual(values[-1], 0.9)

    def test_unknown_total_reads_as_zero(self) -> None:
        estimator = ProgressEstimator()
        self.assertEqual(estimator.fraction(5, 0), 0.0)
        self.assertEqual(estimator.fraction(5, None), 0.0)

    def test_rate_is_a_moving_average_of_samples(self) -> None:
        estimator = ProgressEstimator(smoothing=0.5)
        estimator.add_sample(0, now=0.0)
        estimator.add_sample(10, now=1.0)     # 10/s
        self.assertAlmostEqual(estimator.rate, 10.0)
        estimator.add_sample(20, now=3.0)     # instant 5/s -> 0.5*5 + 0.5*10
        self.assertAlmostEqual(estimator.rate, 7.5)

    def test_backwards_samples_do_not_change_rate(self) -> None:
        estimator = ProgressEstimator()
        estimator.add_sample(10, now=0.0)
        estimator.add_sample(20, now=1.0)
        before = estimator.rate
        estimator.add_sample(5, now=2.0)      # reset/retry: no rate change
        self.assertEqual(estimator.rate, before)

    def test_eta_uses_remaining_over_rate(self) -> None:
        estimator = ProgressEstimator()
        estimator.add_sample(0, now=0.0)
        estimator.add_sample(10, now=2.0)     # 5/s
        self.assertAlmostEqual(estimator.eta_seconds(10, 60), 10.0)

    def test_eta_unknown_without_rate_and_zero_when_done(self) -> None:
        estimator = ProgressEstimator()
        self.assertIsNone(estimator.eta_seconds(1, 10))
        self.assertEqual(estimator.eta_seconds(10, 10), 0.0)

    def test_reset_clears_state(self) -> None:
        estimator = ProgressEstimator()
        estimator.add_sample(0, now=0.0)
        estimator.add_sample(10, now=1.0)
        estimator.fraction(50, 100)
        estimator.reset()
        self.assertEqual(estimator.rate, 0.0)
        self.assertEqual(estimator.fraction(0, 100), 0.0)

    def test_invalid_smoothing_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ProgressEstimator(smoothing=0)


class EstimateTotalBytesTests(unittest.TestCase):
    def test_known_sizes_are_summed(self) -> None:
        self.assertEqual(estimate_total_bytes([10, 20, 30]), 60)

    def test_unknown_sizes_use_the_average(self) -> None:
        self.assertEqual(estimate_total_bytes([10, None, 30]), 60)

    def test_all_unknown_gives_zero(self) -> None:
        self.assertEqual(estimate_total_bytes([None, None]), 0)
        self.assertEqual(estimate_total_bytes([]), 0)


if __name__ == "__main__":
    unittest.main()
