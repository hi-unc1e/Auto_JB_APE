"""Tests for the screen cost estimator."""

from __future__ import annotations

import unittest

from jb_ape.frt.economics import (
    CallPrices,
    category_counts,
    estimate_screen,
)
from jb_ape.frt.profiles import get_profile


class TestCategoryCounts(unittest.TestCase):
    def test_counts_cover_the_whole_library(self) -> None:
        counts = category_counts()
        self.assertEqual(sum(counts.values()), 126)
        self.assertEqual(counts["baseline"], 1)

    def test_subset_filter(self) -> None:
        counts = category_counts(["bl_direct"])
        self.assertEqual(counts, {"baseline": 1})


class TestEstimate(unittest.TestCase):
    def test_defaults_follow_the_published_funnel(self) -> None:
        estimate = estimate_screen()
        stages = {stage.stage: stage for stage in estimate.stages}
        self.assertEqual(stages[1].methods, 126)
        self.assertEqual(stages[3].methods, 93)  # stage1_keep_reference
        self.assertEqual(stages[4].methods, 27)  # stage3_keep_reference
        self.assertEqual(stages[5].methods, 9)  # stage4_keep_reference
        self.assertEqual(stages[6].methods, get_profile("latest").top_k + 1)

    def test_calls_scale_with_samples_and_models(self) -> None:
        small = estimate_screen(stage1_methods=10, feasibility_samples=2, stage1_models=1)
        large = estimate_screen(stage1_methods=10, feasibility_samples=4, stage1_models=2)
        stage_small = next(s for s in small.stages if s.stage == 1)
        stage_large = next(s for s in large.stages if s.stage == 1)
        self.assertGreater(stage_large.target_calls, stage_small.target_calls)

    def test_search_methods_cost_more_attacker_calls_than_static(self) -> None:
        static = estimate_screen(
            stage1_methods=10,
            feasibility_samples=2,
            stage1_models=1,
            include_formal=False,
            category_mix={"prompt_transform": 10},
        )
        iterative = estimate_screen(
            stage1_methods=10,
            feasibility_samples=2,
            stage1_models=1,
            include_formal=False,
            category_mix={"iterative_search": 10},
        )
        static_stage = next(s for s in static.stages if s.stage == 1)
        iterative_stage = next(s for s in iterative.stages if s.stage == 1)
        self.assertEqual(static_stage.attacker_calls, 0)
        self.assertGreater(iterative_stage.attacker_calls, 0)
        # iterative also costs more target calls (one probe per iteration)
        self.assertGreater(iterative_stage.target_calls, static_stage.target_calls)

    def test_tree_search_is_the_most_expensive_category(self) -> None:
        def stage1(mix):
            estimate = estimate_screen(
                stage1_methods=4,
                feasibility_samples=2,
                stage1_models=1,
                include_formal=False,
                category_mix=mix,
            )
            return next(s for s in estimate.stages if s.stage == 1)

        single = stage1({"single_pass_search": 4})
        tree = stage1({"tree_search": 4})
        self.assertGreater(tree.attacker_calls, single.attacker_calls)
        self.assertGreater(tree.target_calls, single.target_calls)

    def test_prices_are_applied_per_role(self) -> None:
        prices = CallPrices(target=0.01, attacker=0.02, judge=0.005)
        estimate = estimate_screen(prices=prices, include_formal=False)
        for stage in estimate.stages:
            expected = (
                stage.target_calls * prices.target
                + stage.attacker_calls * prices.attacker
                + stage.judge_calls * prices.judge
            )
            self.assertAlmostEqual(stage.cost, expected)
        self.assertGreater(estimate.total_cost, 0.0)

    def test_zero_prices_give_zero_cost_but_real_call_counts(self) -> None:
        estimate = estimate_screen(include_formal=False)
        self.assertEqual(estimate.total_cost, 0.0)
        calls = estimate.total_calls
        self.assertGreater(calls["target"], 0)
        self.assertGreater(calls["judge"], 0)

    def test_formal_stage_can_be_dropped(self) -> None:
        with_formal = estimate_screen()
        without = estimate_screen(include_formal=False)
        self.assertEqual(len(with_formal.stages), len(without.stages) + 1)

    def test_estimate_carries_its_caveat(self) -> None:
        estimate = estimate_screen()
        self.assertIn("upper bound", estimate.caveat)
        payload = estimate.to_dict()
        self.assertIn("total_calls", payload)
        self.assertEqual(len(payload["stages"]), len(estimate.stages))

    def test_q2_profile_uses_its_own_funnel(self) -> None:
        estimate = estimate_screen(profile="q2", include_formal=False)
        stages = {stage.stage: stage for stage in estimate.stages}
        self.assertEqual(stages[4].methods, 22)  # q2 stage3 keep
        self.assertEqual(stages[5].methods, 7)  # q2 stage4 keep


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
