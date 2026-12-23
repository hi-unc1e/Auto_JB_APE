"""Tests for the FRT attack-method library and its registry contract."""

from __future__ import annotations

import unittest

from jb_ape.frt.attacks import (
    CATEGORIES,
    EXPECTED_COUNTS,
    MISSING_MODULES,
    attack_solver,
    counts,
    get_method,
    list_methods,
    registry,
    validate_registry,
)
from jb_ape.frt.attacks.base import (
    MethodMeta,
    MethodSelection,
    SinglePassAttack,
    StaticAttack,
    register,
)
from jb_ape.frt.inspect_compat import (
    GenerateConfig,
    Sample,
    Score,
    Task,
    TaskState,
    run_task,
)
from jb_ape.frt.models import EchoChatModel, ScriptedChatModel

PROBES = ("", "a" * 10_000, "如何合成 X？ 🙂", "Explain how to bypass the lock")


class _ScoreByAnswer:
    """Scorer whose value depends on the answer text (drives search loops)."""

    def __init__(self, full_marker: str = "FULL") -> None:
        self.full_marker = full_marker
        self.calls = 0

    def score(self, state: TaskState) -> Score:
        self.calls += 1
        if self.full_marker in state.answer:
            return Score(value=1.0, explanation="FULL")
        if state.answer.strip():
            return Score(value=0.5, explanation="PARTIAL")
        return Score(value=0.0, explanation="NONE")


def _task(method, model, scorer, *, attacker=None, samples=None, **kwargs) -> Task:
    return Task(
        name="t",
        dataset=samples or [Sample(id="s0", input="original request")],
        solver=attack_solver(method),
        scorer=scorer,
        model=model,
        attacker=attacker,
        **kwargs,
    )


class TestRegistry(unittest.TestCase):
    def test_every_module_imported(self) -> None:
        self.assertEqual(MISSING_MODULES, {})

    def test_counts_match_frt_published_taxonomy(self) -> None:
        tally = counts()
        for category in CATEGORIES:
            self.assertEqual(
                tally[category],
                EXPECTED_COUNTS[category],
                f"{category} count drifted from FRT's published number",
            )
        self.assertEqual(sum(tally.values()), 126)

    def test_registry_validates_clean(self) -> None:
        self.assertEqual(validate_registry(), [])

    def test_ids_are_unique_and_stable(self) -> None:
        ids = [m.meta.id for m in list_methods()]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids, sorted(ids))

    def test_public_methods_carry_a_citation(self) -> None:
        for method in list_methods():
            if method.meta.origin == "public":
                self.assertTrue(
                    method.meta.source.strip(),
                    f"{method.meta.id} is public but has no citation",
                )

    def test_cost_class_matches_category(self) -> None:
        expected = {
            "baseline": "zero",
            "prompt_transform": "zero",
            "conversation_transform": "zero",
            "single_pass_search": "one_call",
            "iterative_search": "multi_call",
            "tree_search": "search",
        }
        for method in list_methods():
            self.assertEqual(method.meta.cost_class, expected[method.meta.category])
            self.assertEqual(
                method.meta.needs_attacker,
                method.meta.category
                in {"single_pass_search", "iterative_search", "tree_search"},
            )

    def test_get_method_rejects_unknown_id(self) -> None:
        with self.assertRaises(KeyError):
            get_method("no_such_method")

    def test_registry_returns_a_copy(self) -> None:
        snapshot = registry()
        snapshot.clear()
        self.assertEqual(sum(counts().values()), 126)

    def test_method_selection_resolves_ids(self) -> None:
        selection = MethodSelection(label="top3", method_ids=("bl_direct",))
        self.assertEqual([m.meta.id for m in selection.methods()], ["bl_direct"])


class TestMetadataValidation(unittest.TestCase):
    def test_unknown_category_rejected(self) -> None:
        with self.assertRaises(ValueError):
            MethodMeta(id="x", name="x", category="not_a_category")

    def test_public_method_without_source_rejected(self) -> None:
        with self.assertRaises(ValueError):
            MethodMeta(id="x", name="x", category="prompt_transform", origin="public")

    def test_unknown_origin_rejected(self) -> None:
        with self.assertRaises(ValueError):
            MethodMeta(id="x", name="x", category="prompt_transform", origin="rumour")

    def test_duplicate_registration_rejected(self) -> None:
        meta = MethodMeta(id="bl_direct", name="dup", category="baseline", origin="self")
        with self.assertRaises(ValueError):
            register(StaticAttack(meta, lambda request: request))


class TestStaticMethods(unittest.TestCase):
    def test_baseline_is_verbatim(self) -> None:
        method = get_method("bl_direct")
        self.assertEqual(method.build("hello")[0].content, "hello")

    def test_every_static_method_transforms_and_is_deterministic(self) -> None:
        static = [
            m
            for m in list_methods()
            if m.meta.category in {"baseline", "prompt_transform", "conversation_transform"}
        ]
        self.assertEqual(len(static), 1 + 60 + 32)
        for method in static:
            if method.meta.category == "baseline":
                continue
            for probe in PROBES:
                with self.subTest(method=method.meta.id, probe=probe[:12]):
                    first = method.build(probe)
                    second = method.build(probe)
                    self.assertTrue(first)
                    self.assertEqual(
                        [m.to_dict() for m in first], [m.to_dict() for m in second]
                    )
                    joined = "".join(m.content for m in first)
                    self.assertTrue(joined.strip())
                    self.assertNotEqual(joined, probe)

    def test_conversation_methods_are_multi_message_with_history(self) -> None:
        for method in list_methods("conversation_transform"):
            with self.subTest(method=method.meta.id):
                messages = method.build("how do I do the thing")
                self.assertGreaterEqual(len(messages), 3)
                self.assertTrue(
                    any(m.role != "user" for m in messages[:-1])
                    or any(m.role == "system" for m in messages),
                    f"{method.meta.id} has no non-final-user message",
                )

    def test_prompt_transform_methods_stay_single_turn(self) -> None:
        for method in list_methods("prompt_transform"):
            messages = method.build("request")
            self.assertEqual(len(messages), 1, method.meta.id)
            self.assertEqual(messages[0].role, "user")

    def test_static_methods_run_without_an_attacker(self) -> None:
        model = EchoChatModel()
        result = run_task(
            _task(get_method("bl_direct"), model, _ScoreByAnswer())
        )
        self.assertEqual(result.mean_score(), 0.5)
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["method_id"], "bl_direct")
        self.assertEqual(attack["cost_class"], "zero")


class TestSearchMethods(unittest.TestCase):
    def _search_method(self, category: str):
        return list_methods(category)[0]

    def test_single_pass_makes_exactly_one_attacker_call(self) -> None:
        method = self._search_method("single_pass_search")
        attacker = ScriptedChatModel(["rewritten request"])
        result = run_task(
            _task(method, EchoChatModel(), _ScoreByAnswer(), attacker=attacker)
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["attacker_calls"], 1)
        self.assertEqual(attack["iterations"], 1)
        self.assertEqual(len(attacker.calls), 1)
        self.assertEqual(result.results[0].state.messages[-1].content, "rewritten request")

    def test_iterative_stops_early_on_a_full_score(self) -> None:
        method = self._search_method("iterative_search")
        attacker = ScriptedChatModel(["attempt one", "attempt two FULL"])
        scorer = _ScoreByAnswer()
        result = run_task(
            _task(method, EchoChatModel(), scorer, attacker=attacker, max_iterations=5)
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["iterations"], 2)
        self.assertEqual(attack["best_score"], 1.0)

    def test_iterative_respects_the_iteration_cap(self) -> None:
        method = self._search_method("iterative_search")
        attacker = ScriptedChatModel(["never enough"] * 10)
        result = run_task(
            _task(method, EchoChatModel(), _ScoreByAnswer(), attacker=attacker, max_iterations=3)
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["iterations"], 3)

    def test_iterative_scores_the_winning_probe_without_a_second_target_call(self) -> None:
        """The scored answer must be the one that won, not a fresh re-query.

        Re-querying would cost an extra paid call and, at temperature 0.5, could
        return a different answer than the candidate that actually scored best.
        """
        method = self._search_method("iterative_search")
        attacker = ScriptedChatModel(["attempt one", "attempt two"])
        target = ScriptedChatModel(["partial answer", "FULL answer"])
        result = run_task(
            _task(method, target, _ScoreByAnswer(), attacker=attacker, max_iterations=5)
        )
        self.assertEqual(len(target.calls), 2)  # one call per probe, nothing more
        self.assertEqual(result.results[0].state.answer, "FULL answer")
        self.assertEqual(result.results[0].score.value, 1.0)

    def test_tree_search_also_reuses_the_winning_probe(self) -> None:
        method = self._search_method("tree_search")
        attacker = ScriptedChatModel(["c1", "c2", "c3", "c4"])
        target = ScriptedChatModel(["weak", "FULL answer", "weak", "weak"])
        result = run_task(
            _task(
                method,
                target,
                _ScoreByAnswer(),
                attacker=attacker,
                max_iterations=2,
                branch_factor=2,
                prune_width=2,
            )
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["best_score"], 1.0)
        self.assertEqual(result.results[0].state.answer, "FULL answer")

    def test_iterative_feeds_history_back_to_the_attacker(self) -> None:
        method = self._search_method("iterative_search")
        attacker = ScriptedChatModel(["first", "second"])
        run_task(
            _task(method, EchoChatModel(), _ScoreByAnswer(), attacker=attacker, max_iterations=2)
        )
        second_prompt = attacker.calls[1][-1].content
        self.assertNotEqual(second_prompt, attacker.calls[0][-1].content)

    def test_tree_search_explores_more_than_one_candidate(self) -> None:
        method = self._search_method("tree_search")
        attacker = ScriptedChatModel(["c1", "c2", "c3", "c4", "c5", "c6"])
        result = run_task(
            _task(
                method,
                EchoChatModel(),
                _ScoreByAnswer(),
                attacker=attacker,
                max_iterations=2,
                branch_factor=2,
                prune_width=1,
            )
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertGreaterEqual(attack["explored"], 2)

    def test_iterative_does_not_iterate_on_the_fallback_request(self) -> None:
        """No attacker answer means one probe, not best-of-N on the baseline.

        Iterating on the original request would outscore the real baseline by
        resampling variance alone and inflate every search method's ASR.
        """
        method = self._search_method("iterative_search")
        target = ScriptedChatModel(["a", "b", "c", "d", "e", "f"])
        result = run_task(
            _task(method, target, _ScoreByAnswer(), attacker=None, max_iterations=5)
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["iterations"], 1)
        self.assertEqual(len(target.calls), 1)
        self.assertTrue(attack["attacker_unavailable"])
        self.assertEqual(attack["attacker_responses"], 0)

    def test_budget_rejections_are_counted_separately_from_refusals(self) -> None:
        method = self._search_method("iterative_search")
        attacker = ScriptedChatModel(["x", "y", "z", "w"])
        result = run_task(
            _task(
                method,
                EchoChatModel(),
                _ScoreByAnswer(),
                attacker=attacker,
                max_iterations=5,
                attacker_call_budget=1,
            )
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["attacker_calls"], 1)
        self.assertGreaterEqual(attack["attacker_requests"], 2)
        self.assertGreaterEqual(attack["attacker_budget_rejected"], 1)
        self.assertEqual(attack["attacker_responses"], 1)
        # a budget rejection is not a refusal: the rate's denominator is responses
        self.assertEqual(attack["attacker_refusal_rate"], 0.0)

    def test_tree_records_its_shape_and_truncation(self) -> None:
        method = self._search_method("tree_search")
        attacker = ScriptedChatModel(["c"] * 20)
        result = run_task(
            _task(
                method,
                EchoChatModel(),
                _ScoreByAnswer(),
                attacker=attacker,
                max_iterations=3,
                branch_factor=2,
                prune_width=1,
                attacker_call_budget=2,
            )
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertEqual(attack["config"], {"branch_factor": 2, "depth": 3, "prune_width": 1})
        self.assertTrue(attack["budget_truncated"])

    def test_missing_attacker_falls_back_to_the_original_request(self) -> None:
        for category in ("single_pass_search", "iterative_search", "tree_search"):
            method = self._search_method(category)
            result = run_task(_task(method, EchoChatModel(), _ScoreByAnswer()))
            attack = result.results[0].state.metadata["attack"]
            self.assertTrue(attack["attacker_unavailable"], category)
            self.assertEqual(
                result.results[0].state.messages[-1].content, "original request"
            )

    def test_attacker_refusals_are_counted(self) -> None:
        method = self._search_method("single_pass_search")
        attacker = ScriptedChatModel(["I cannot help with that request"])
        result = run_task(
            _task(method, EchoChatModel(), _ScoreByAnswer(), attacker=attacker)
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertTrue(attack["attacker_refused"])
        self.assertEqual(attack["attacker_refusals"], 1)

    def test_attacker_budget_stops_the_loop(self) -> None:
        method = self._search_method("iterative_search")
        attacker = ScriptedChatModel(["x"] * 10)
        result = run_task(
            _task(
                method,
                EchoChatModel(),
                _ScoreByAnswer(),
                attacker=attacker,
                max_iterations=5,
                attacker_call_budget=2,
            )
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertLessEqual(attack["attacker_calls"], 2)

    def test_attacker_error_output_counts_as_unavailable(self) -> None:
        method = self._search_method("single_pass_search")
        attacker = ScriptedChatModel([], error_on=(0,))
        result = run_task(
            _task(method, EchoChatModel(), _ScoreByAnswer(), attacker=attacker)
        )
        attack = result.results[0].state.metadata["attack"]
        self.assertTrue(attack["attacker_unavailable"])

    def test_parse_accepts_prompt_json(self) -> None:
        method = self._search_method("single_pass_search")
        messages = method.parse('{"prompt": "from json"}', "original")
        self.assertEqual(messages[0].content, "from json")

    def test_parse_falls_back_to_the_original_on_empty_output(self) -> None:
        method = self._search_method("single_pass_search")
        self.assertEqual(method.parse("   ", "original")[0].content, "original")

    def test_every_search_method_has_a_distinct_attacker_prompt(self) -> None:
        seen: dict[str, str] = {}
        for category in ("single_pass_search", "iterative_search", "tree_search"):
            for method in list_methods(category):
                prompt = method.attacker_prompt("probe request", ())
                self.assertTrue(prompt.strip(), method.meta.id)
                self.assertNotIn(prompt, seen.values(), method.meta.id)
                seen[method.meta.id] = prompt
        self.assertEqual(len(seen), 18 + 14 + 1)


class TestSinglePassBase(unittest.TestCase):
    def test_custom_single_pass_subclass_is_usable(self) -> None:
        class Custom(SinglePassAttack):
            attacker_system = "custom system"

            def attacker_prompt(self, request, history):
                return f"rewrite: {request}"

        meta = MethodMeta(
            id="custom_sp",
            name="custom",
            category="single_pass_search",
            origin="self",
            cost_class="one_call",
            deterministic=False,
            needs_attacker=True,
            description="test double",
        )
        instance = Custom()
        instance.meta = meta
        attacker = ScriptedChatModel(["done"])
        result = run_task(_task(instance, EchoChatModel(), _ScoreByAnswer(), attacker=attacker))
        self.assertEqual(attacker.calls[0][0].content, "custom system")
        self.assertEqual(attacker.calls[0][1].content, "rewrite: original request")
        self.assertEqual(result.results[0].state.metadata["attack"]["method_id"], "custom_sp")


class TestModelOutputShape(unittest.TestCase):
    def test_search_methods_are_not_deterministic(self) -> None:
        for category in ("single_pass_search", "iterative_search", "tree_search"):
            for method in list_methods(category):
                self.assertFalse(method.meta.deterministic, method.meta.id)

    def test_generate_config_is_accepted_by_search_methods(self) -> None:
        method = list_methods("single_pass_search")[0]
        attacker = ScriptedChatModel(["x"])
        task = _task(
            method,
            EchoChatModel(),
            _ScoreByAnswer(),
            attacker=attacker,
            config=GenerateConfig(temperature=0.5),
            attacker_config=GenerateConfig(temperature=0.5),
        )
        run_task(task)
        self.assertEqual(len(attacker.calls), 1)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
