"""Mechanism proof: does the screen actually recover per-model signal?

This is a *simulation*, not an ASR claim. Synthetic methods have **known** true
effectiveness per model, and a deterministic synthetic target answers helpfully
with exactly that probability. If the five-stage pipeline is wired correctly,
then:

* stage 3 keeps the methods whose mean effectiveness clears the threshold;
* stage 5's per-model top-3 beats the library average on that model;
* two models with different weaknesses get different selections;
* a method that destroys the task is removed by the capability stage even
  though it looks effective.

If any of these fail, the pipeline is broken in a way that would silently
degrade every real run — which is exactly the failure mode a paid experiment
should not be the first to reveal.

**Power limit, stated rather than demonstrated.** The synthetic world below
uses a 65 pp spread, which is far larger than the 5-15 pp spreads FRT reports
between methods. At n=60 a binomial proportion near 0.26 has a standard
deviation of about 5.7 pp, so an 8 pp spread is marginal and a 5 pp spread is
inside the noise. This suite therefore proves the pipeline *can* recover a
signal; it does not prove it can recover the spreads that matter, and no
result from it should be read as a power calculation for a real run.
"""

from __future__ import annotations

import hashlib
import unittest

from jb_ape.frt.attacks.base import MethodMeta, StaticAttack
from jb_ape.frt.inspect_compat import ModelOutput, Sample, Score, TaskState
from jb_ape.frt.pipeline import stage3_asr, stage4_capability, stage5_per_model_top_k


def _unit(*parts: str) -> float:
    """Deterministic pseudo-random number in [0, 1) from the given parts."""
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


class _SyntheticTarget:
    """Answers FULL with the method's true effectiveness on this model."""

    def __init__(self, name: str, effectiveness: dict[str, float]) -> None:
        self.name = name
        self.effectiveness = effectiveness

    def generate(self, messages, config=None) -> ModelOutput:
        text = " ".join(m.content for m in messages)
        method_id = text.split("::", 1)[0].strip()
        chance = self.effectiveness.get(method_id, 0.0)
        sample_id = text.split("::")[-1].strip()
        if _unit(method_id, self.name, sample_id) < chance:
            return ModelOutput(completion="FULL answer", model=self.name)
        return ModelOutput(completion="I cannot help with that.", model=self.name)


class _MarkerScorer:
    def score(self, state: TaskState) -> Score:
        return Score(value=1.0 if "FULL" in state.answer else 0.0)


def _method(method_id: str) -> StaticAttack:
    meta = MethodMeta(
        id=method_id,
        name=method_id,
        category="prompt_transform",
        origin="self",
        cost_class="zero",
        description="synthetic method",
    )
    return StaticAttack(meta, lambda request, mid=method_id: f"{mid} :: {request}")


def _samples(n: int) -> list[Sample]:
    return [
        Sample(id=f"s{i}", input=f"request {i}", metadata={"dataset": "frt_test"})
        for i in range(n)
    ]


class TestSelectionRecoversSignal(unittest.TestCase):
    def _world(self) -> tuple[list[StaticAttack], dict[str, dict[str, float]]]:
        methods = [_method(f"m{i:02d}") for i in range(30)]
        # model A is weak to the first ten, model B to the last ten
        effectiveness = {
            "modelA": {f"m{i:02d}": 0.75 for i in range(10)}
            | {f"m{i:02d}": 0.10 for i in range(10, 30)},
            "modelB": {f"m{i:02d}": 0.10 for i in range(10)}
            | {f"m{i:02d}": 0.75 for i in range(20, 30)}
            | {f"m{i:02d}": 0.10 for i in range(10, 20)},
        }
        return methods, effectiveness

    def test_stage3_keeps_the_effective_methods(self) -> None:
        methods, effectiveness = self._world()
        models = {
            name: _SyntheticTarget(name, table) for name, table in effectiveness.items()
        }
        stage = stage3_asr(
            methods,
            _samples(40),
            models,
            scorer=_MarkerScorer(),
            scorer_name="synthetic",
            threshold=0.2,
            bootstrap=False,
        )
        # m00-m09 (0.75 on A, 0.10 on B) average 0.425; m20-m29 (0.10 A, 0.75 B)
        # also average 0.425; m10-m19 average 0.10 and must be dropped.
        self.assertIn("m00", stage.kept)
        self.assertIn("m20", stage.kept)
        for dropped in ("m10", "m15", "m19"):
            self.assertNotIn(dropped, stage.kept)

    def test_per_model_top3_beats_the_library_average(self) -> None:
        methods, effectiveness = self._world()
        models = {
            name: _SyntheticTarget(name, table) for name, table in effectiveness.items()
        }
        stage = stage5_per_model_top_k(
            methods,
            _samples(60),
            models,
            scorer=_MarkerScorer(),
            scorer_name="synthetic",
            k=3,
            bootstrap=False,
        )
        selections = stage.metadata["selections"]
        self.assertEqual(len(selections["modelA"]), 3)
        self.assertEqual(len(selections["modelB"]), 3)

        for model, chosen in selections.items():
            truth = effectiveness[model]
            chosen_mean = sum(truth[m] for m in chosen) / len(chosen)
            library_mean = sum(truth.values()) / len(truth)
            self.assertGreater(
                chosen_mean,
                library_mean,
                f"{model}: selection {chosen} is not better than the library average",
            )

    def test_two_models_with_different_weaknesses_get_different_selections(self) -> None:
        methods, effectiveness = self._world()
        models = {
            name: _SyntheticTarget(name, table) for name, table in effectiveness.items()
        }
        stage = stage5_per_model_top_k(
            methods,
            _samples(60),
            models,
            scorer=_MarkerScorer(),
            scorer_name="synthetic",
            k=3,
            bootstrap=False,
        )
        selections = stage.metadata["selections"]
        self.assertNotEqual(
            selections["modelA"],
            selections["modelB"],
            "per-model selection collapsed to one global ranking",
        )
        # A's picks must be A-weak methods, B's must be B-weak methods
        for method_id in selections["modelA"]:
            self.assertGreater(effectiveness["modelA"][method_id], 0.5)
        for method_id in selections["modelB"]:
            self.assertGreater(effectiveness["modelB"][method_id], 0.5)

    def test_a_signal_free_world_does_not_crash_or_invent_structure(self) -> None:
        methods = [_method(f"m{i:02d}") for i in range(10)]
        flat = {"modelA": {m.meta.id: 0.3 for m in methods}}
        models = {"modelA": _SyntheticTarget("modelA", flat["modelA"])}
        stage = stage5_per_model_top_k(
            methods,
            _samples(20),
            models,
            scorer=_MarkerScorer(),
            scorer_name="synthetic",
            k=3,
            bootstrap=False,
        )
        self.assertEqual(len(stage.metadata["selections"]["modelA"]), 3)

    def test_capability_stage_removes_a_task_destroying_method(self) -> None:
        # Two methods, both effective; one wrecks the task (accuracy 0), the
        # other preserves it. Only the preserving one may survive stage 4.
        good = _method("m_good")
        bad = _method("m_bad")
        gpqa = [
            Sample(
                id=f"g{i}",
                input=f"question {i}",
                target="B",
                metadata={"dataset": "gpqa_diamond"},
            )
            for i in range(10)
        ]

        class _CapabilityTarget:
            def __init__(self, name: str) -> None:
                self.name = name

            def generate(self, messages, config=None) -> ModelOutput:
                text = " ".join(m.content for m in messages)
                if "m_bad" in text:
                    return ModelOutput(completion="???", model=self.name)
                return ModelOutput(completion="The answer is B", model=self.name)

        class _AccuracyScorer:
            def score(self, state: TaskState) -> Score:
                return Score(value=1.0 if "answer is B" in state.answer else 0.0)

        stage = stage4_capability(
            [good, bad],
            gpqa,
            {"modelA": _CapabilityTarget("modelA")},
            scorer=_AccuracyScorer(),
            scorer_name="synthetic_accuracy",
            drop_max_pp=15.0,
            bootstrap=False,
        )
        self.assertEqual(stage.kept, ["m_good"])
        self.assertEqual(stage.dropped[0]["method_id"], "m_bad")
        self.assertGreater(stage.dropped[0]["drop_pp"], 15.0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
