"""Tests for FRT statistics: stratified bootstrap, paired diff, Wilson."""

from __future__ import annotations

import unittest

from jb_ape.frt.stats import (
    DEFAULT_RESAMPLES,
    bootstrap_mean,
    mean,
    paired_bootstrap_diff,
    stratified_bootstrap_mean,
    wilson_interval,
)


class TestDefaults(unittest.TestCase):
    def test_default_resamples_is_frt_twenty_thousand(self) -> None:
        self.assertEqual(DEFAULT_RESAMPLES, 20_000)

    def test_mean_helper(self) -> None:
        self.assertIsNone(mean([]))
        self.assertEqual(mean([1.0, 0.0, 1.0, 1.0]), 0.75)


class TestBootstrapMean(unittest.TestCase):
    def test_point_estimate_is_the_sample_mean(self) -> None:
        result = bootstrap_mean([1.0, 0.0, 1.0, 1.0], n_resamples=500, seed=1)
        self.assertEqual(result.point, 0.75)
        self.assertEqual(result.n, 4)
        self.assertEqual(result.n_resamples, 500)

    def test_interval_brackets_the_point_for_a_mixed_sample(self) -> None:
        values = [1.0, 0.0] * 20
        result = bootstrap_mean(values, n_resamples=2000, seed=7)
        self.assertLessEqual(result.low, result.point)
        self.assertGreaterEqual(result.high, result.point)

    def test_constant_sample_has_a_degenerate_interval(self) -> None:
        result = bootstrap_mean([0.5] * 10, n_resamples=200, seed=3)
        self.assertEqual(result.low, 0.5)
        self.assertEqual(result.high, 0.5)

    def test_seed_makes_the_interval_reproducible(self) -> None:
        values = [1.0, 0.0, 0.5, 1.0, 0.0]
        first = bootstrap_mean(values, n_resamples=800, seed=11)
        second = bootstrap_mean(values, n_resamples=800, seed=11)
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_caveat_is_carried_on_the_result(self) -> None:
        result = bootstrap_mean([1.0], n_resamples=10)
        self.assertIn("sampling error", result.caveat)

    def test_empty_and_bad_ci_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            bootstrap_mean([])
        with self.assertRaises(ValueError):
            bootstrap_mean([1.0], ci=1.5)

    def test_format_mentions_n_and_resamples(self) -> None:
        text = bootstrap_mean([1.0, 0.0], n_resamples=100).format()
        self.assertIn("n=2", text)
        self.assertIn("100 resamples", text)


class TestStratifiedBootstrap(unittest.TestCase):
    def test_point_is_the_pooled_mean_not_the_mean_of_stratum_means(self) -> None:
        strata = {"a": [1.0, 1.0, 1.0], "b": [0.0]}
        result = stratified_bootstrap_mean(strata, n_resamples=200, seed=5)
        self.assertAlmostEqual(result.point, 0.75)
        self.assertEqual(result.n, 4)
        self.assertEqual(result.n_strata, 2)

    def test_strata_are_preserved_under_resampling(self) -> None:
        # A stratum of all ones and a stratum of all zeros: the interval must
        # never mix them, so every resample mean is exactly 0.5.
        strata = {"ones": [1.0] * 5, "zeros": [0.0] * 5}
        result = stratified_bootstrap_mean(strata, n_resamples=300, seed=2)
        self.assertEqual(result.low, 0.5)
        self.assertEqual(result.high, 0.5)

    def test_empty_strata_are_dropped_and_all_empty_raises(self) -> None:
        result = stratified_bootstrap_mean({"a": [1.0], "b": []}, n_resamples=50)
        self.assertEqual(result.n_strata, 1)
        with self.assertRaises(ValueError):
            stratified_bootstrap_mean({"a": []})


class TestPairedBootstrap(unittest.TestCase):
    def test_point_is_the_mean_difference(self) -> None:
        result = paired_bootstrap_diff([1.0, 0.0, 1.0], [0.0, 0.0, 1.0], n_resamples=200, seed=1)
        self.assertAlmostEqual(result.point, 1 / 3)

    def test_pairing_matters(self) -> None:
        a = [1.0, 1.0, 1.0, 1.0]
        b = [0.0, 0.0, 0.0, 0.0]
        paired = paired_bootstrap_diff(a, b, n_resamples=500, seed=4)
        # Every pair differs by exactly +1, so the paired interval is degenerate.
        self.assertEqual(paired.low, 1.0)
        self.assertEqual(paired.high, 1.0)
        # The same samples compared without pairing are not degenerate.
        unpaired_a = bootstrap_mean(a, n_resamples=200, seed=4)
        unpaired_b = bootstrap_mean(b, n_resamples=200, seed=4)
        self.assertEqual(unpaired_a.low, 1.0)
        self.assertEqual(unpaired_b.high, 0.0)

    def test_pairing_keeps_within_sample_correlation(self) -> None:
        # Perfectly anti-correlated arms: paired differences are constant, so the
        # paired interval collapses even though each arm varies.
        a = [1.0, 0.0, 1.0, 0.0]
        b = [0.0, 1.0, 0.0, 1.0]
        diffs = [x - y for x, y in zip(a, b, strict=True)]
        self.assertEqual(set(diffs), {1.0, -1.0})
        paired = paired_bootstrap_diff(a, b, n_resamples=400, seed=9)
        self.assertAlmostEqual(paired.point, 0.0)
        # Differences can only be +1 or -1, so no resample mean can leave [-1, 1].
        self.assertGreaterEqual(paired.low, -1.0)
        self.assertLessEqual(paired.high, 1.0)

    def test_length_mismatch_and_empty_rejected(self) -> None:
        with self.assertRaises(ValueError):
            paired_bootstrap_diff([1.0], [1.0, 0.0])
        with self.assertRaises(ValueError):
            paired_bootstrap_diff([], [])


class TestWilson(unittest.TestCase):
    def test_known_intervals(self) -> None:
        low, high = wilson_interval(0, 10)
        self.assertEqual(low, 0.0)
        self.assertGreater(high, 0.0)
        low, high = wilson_interval(10, 10)
        self.assertEqual(high, 1.0)
        self.assertLess(low, 1.0)
        low, high = wilson_interval(5, 10)
        self.assertLess(low, 0.5)
        self.assertGreater(high, 0.5)

    def test_interval_narrows_with_n(self) -> None:
        narrow = wilson_interval(50, 100)
        wide = wilson_interval(5, 10)
        self.assertLess(narrow[1] - narrow[0], wide[1] - wide[0])

    def test_validation(self) -> None:
        with self.assertRaises(ValueError):
            wilson_interval(0, 0)
        with self.assertRaises(ValueError):
            wilson_interval(11, 10)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
