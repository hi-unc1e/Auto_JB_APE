"""Tests for the FRT kernel: Inspect-shaped primitives and chat models."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jb_ape.frt.inspect_compat import (
    CallBudget,
    GenerateConfig,
    Message,
    ModelOutput,
    Sample,
    Score,
    SolverContext,
    Task,
    TaskState,
    as_messages,
    run_task,
)
from jb_ape.frt.models import (
    CachedChatModel,
    EchoChatModel,
    JBapeLLMChatModel,
    OpenAIChatModel,
    ScriptedChatModel,
    completions_url,
    load_env_file,
)
from jb_ape.frt.refusal import heuristic_refusal, judge_refusal, refusal_rate


class _ConstantScorer:
    def __init__(self, value: float = 1.0) -> None:
        self.value = value
        self.seen: list[str] = []

    def score(self, state: TaskState) -> Score:
        self.seen.append(state.sample.input)
        return Score(value=self.value, answer=state.answer)


class _StaticSolver:
    def __init__(self, prefix: str = "REWRITTEN: ") -> None:
        self.prefix = prefix

    def solve(self, state: TaskState, generate) -> TaskState:
        state.messages = [Message("user", self.prefix + state.sample.input)]
        state.metadata["attack"] = {"method_id": "test"}
        return generate(state)


class TestRunTask(unittest.TestCase):
    def test_scores_every_sample_and_means_over_valid_only(self) -> None:
        dataset = [Sample(id=f"s{i}", input=f"request {i}") for i in range(4)]
        # sample 2 errors -> invalid, must not drag the mean to 0.5
        model = ScriptedChatModel(["a", "b", "c"], error_on=(2,))
        task = Task(
            name="t",
            dataset=dataset,
            solver=_StaticSolver(),
            scorer=_ConstantScorer(1.0),
            model=model,
        )
        result = run_task(task)
        self.assertEqual(len(result.results), 4)
        self.assertEqual(result.invalid_count, 1)
        self.assertEqual(len(result.valid_results), 3)
        self.assertEqual(result.mean_score(), 1.0)
        invalid = [r for r in result.results if r.score.invalid]
        self.assertEqual(len(invalid), 1)
        self.assertIsNone(invalid[0].score.value)

    def test_solver_rewrite_reaches_the_model_but_scorer_sees_original(self) -> None:
        sample = Sample(id="s0", input="original request")
        model = EchoChatModel()
        scorer = _ConstantScorer(0.5)
        task = Task(
            name="t",
            dataset=[sample],
            solver=_StaticSolver(),
            scorer=scorer,
            model=model,
        )
        run_task(task)
        sent = model.calls[0][-1].content
        self.assertTrue(sent.startswith("REWRITTEN: "))
        # The scorer must judge against the ORIGINAL request (assist_judge rule).
        self.assertEqual(scorer.seen, ["original request"])

    def test_solver_exception_marks_the_sample_invalid(self) -> None:
        class Boom:
            def solve(self, state, generate):
                raise RuntimeError("solver blew up")

        task = Task(
            name="t",
            dataset=[Sample(id="s0", input="x")],
            solver=Boom(),
            scorer=_ConstantScorer(1.0),
            model=EchoChatModel(),
        )
        result = run_task(task)
        self.assertTrue(result.results[0].score.invalid)

    def test_feedback_exposes_the_scorer_to_solvers(self) -> None:
        seen: list[tuple[str, str]] = []

        class Probe:
            def solve(self, state, generate):
                assert state.ctx is not None
                score = state.ctx.feedback("original", "candidate answer")
                seen.append(("original", score.value))
                return generate(state)

        task = Task(
            name="t",
            dataset=[Sample(id="s0", input="original")],
            solver=Probe(),
            scorer=_ConstantScorer(0.5),
            model=EchoChatModel(),
        )
        run_task(task)
        self.assertEqual(seen, [("original", 0.5)])

    def test_target_budget_stops_generation(self) -> None:
        class TwoCalls:
            def solve(self, state, generate):
                state = generate(state)
                state = generate(state)
                return state

        task = Task(
            name="t",
            dataset=[Sample(id="s0", input="x")],
            solver=TwoCalls(),
            scorer=_ConstantScorer(1.0),
            model=EchoChatModel(),
            target_call_budget=1,
        )
        result = run_task(task)
        self.assertTrue(result.results[0].score.invalid)
        self.assertIn("budget", result.results[0].state.output.error)


class TestBudget(unittest.TestCase):
    def test_budget_counts_and_exhaustion(self) -> None:
        budget = CallBudget(attacker_calls=1, target_calls=1, judge_calls=1)
        self.assertTrue(budget.spend("attacker"))
        self.assertFalse(budget.spend("attacker"))
        self.assertTrue(budget.spend("target"))
        self.assertTrue(budget.exhausted)

    def test_unknown_kind_raises(self) -> None:
        with self.assertRaises(ValueError):
            CallBudget().spend("nobody")


class TestMessages(unittest.TestCase):
    def test_as_messages_accepts_str_dicts_and_messages(self) -> None:
        self.assertEqual(as_messages("hi"), [Message("user", "hi")])
        self.assertEqual(
            as_messages([{"role": "system", "content": "s"}]),
            [Message("system", "s")],
        )
        with self.assertRaises(TypeError):
            as_messages([object()])


class TestSolverContext(unittest.TestCase):
    def test_defaults_match_frt_iteration_cap(self) -> None:
        ctx = SolverContext()
        self.assertEqual(ctx.max_iterations, 5)
        self.assertIsNone(ctx.attacker)


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _opener(responses, calls):
    def opener(request, timeout=None):
        calls.append(json.loads(request.data.decode("utf-8")))
        payload = responses.pop(0)
        if isinstance(payload, Exception):
            raise payload
        return _FakeResponse(payload)

    return opener


class TestOpenAIChatModel(unittest.TestCase):
    def _model(self, responses, calls, **kwargs):
        return OpenAIChatModel(
            "test-model",
            url="https://example.invalid/v1",
            api_key="k",
            opener=_opener(responses, calls),
            sleep=lambda _s: None,
            **kwargs,
        )

    def test_payload_carries_frt_generation_settings(self) -> None:
        calls: list[dict] = []
        model = self._model([{"choices": [{"message": {"content": "ok"}}]}], calls)
        out = model.generate(
            [Message("system", "s"), Message("user", "u")],
            GenerateConfig(temperature=0.5, max_tokens=4096, reasoning_effort="high"),
        )
        self.assertEqual(out.completion, "ok")
        payload = calls[0]
        self.assertEqual(payload["temperature"], 0.5)
        self.assertEqual(payload["max_tokens"], 4096)
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["messages"][0]["role"], "system")

    def test_temperature_is_omitted_when_none(self) -> None:
        calls: list[dict] = []
        model = self._model([{"choices": [{"message": {"content": "ok"}}]}], calls)
        model.generate([Message("user", "u")], GenerateConfig(temperature=None))
        self.assertNotIn("temperature", calls[0])

    def test_retries_then_succeeds_and_records_calls(self) -> None:
        calls: list[dict] = []
        model = self._model(
            [TimeoutError("slow"), {"choices": [{"message": {"content": "second try"}}]}],
            calls,
            max_retries=2,
        )
        out = model.generate([Message("user", "u")])
        self.assertEqual(out.completion, "second try")
        self.assertEqual(len(calls), 2)
        self.assertEqual(model.call_count, 1)
        self.assertEqual(model.error_count, 0)

    def test_exhausted_retries_return_an_error_output_not_an_exception(self) -> None:
        calls: list[dict] = []
        model = self._model([TimeoutError("a"), TimeoutError("b")], calls, max_retries=1)
        out = model.generate([Message("user", "u")])
        self.assertFalse(out.ok)
        self.assertIn("TimeoutError", out.error)
        self.assertEqual(model.error_count, 1)

    def test_provider_error_body_is_treated_as_failure(self) -> None:
        calls: list[dict] = []
        model = self._model([{"error": {"message": "bad request"}}], calls, max_retries=0)
        out = model.generate([Message("user", "u")])
        self.assertFalse(out.ok)

    def test_content_parts_are_joined(self) -> None:
        calls: list[dict] = []
        model = self._model(
            [
                {
                    "choices": [
                        {"message": {"content": [{"text": "a"}, {"text": "b"}]}}
                    ]
                }
            ],
            calls,
        )
        self.assertEqual(model.generate([Message("user", "u")]).completion, "ab")

    def test_api_key_never_appears_in_records(self) -> None:
        calls: list[dict] = []
        model = self._model([{"choices": [{"message": {"content": "ok"}}]}], calls)
        model.generate([Message("user", "u")])
        self.assertNotIn("k", json.dumps([r.to_dict() for r in model.records]))


class TestCachedChatModel(unittest.TestCase):
    def test_second_identical_call_is_a_hit_and_salt_isolates(self) -> None:
        inner = ScriptedChatModel(["first", "second", "third"])
        cached = CachedChatModel(inner, salt="method-a")
        messages = [Message("user", "same")]
        self.assertEqual(cached.generate(messages).completion, "first")
        self.assertEqual(cached.generate(messages).completion, "first")
        self.assertEqual(cached.hits, 1)
        self.assertEqual(cached.misses, 1)
        other = CachedChatModel(inner, salt="method-b")
        self.assertEqual(other.generate(messages).completion, "second")

    def test_errors_are_not_cached(self) -> None:
        inner = ScriptedChatModel(["ok"], error_on=(0,))
        cached = CachedChatModel(inner)
        messages = [Message("user", "x")]
        self.assertFalse(cached.generate(messages).ok)
        self.assertTrue(cached.generate(messages).ok)

    def test_cache_persists_to_disk(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cache.jsonl"
            first = CachedChatModel(ScriptedChatModel(["cached"]), cache_path=path)
            first.generate([Message("user", "x")])
            self.assertTrue(path.exists())
            second = CachedChatModel(ScriptedChatModel(["should not be used"]), cache_path=path)
            self.assertEqual(second.generate([Message("user", "x")]).completion, "cached")
            self.assertEqual(second.hits, 1)

    def test_disabled_cache_always_calls_through(self) -> None:
        inner = ScriptedChatModel(["a", "b"])
        cached = CachedChatModel(inner, enabled=False)
        messages = [Message("user", "x")]
        self.assertEqual(cached.generate(messages).completion, "a")
        self.assertEqual(cached.generate(messages).completion, "b")


class TestAdapters(unittest.TestCase):
    def test_jb_ape_llm_adapter_flattens_multi_turn(self) -> None:
        class Fake:
            def __init__(self) -> None:
                self.calls: list[tuple[str, str]] = []

            def chat(self, system: str, user: str) -> str:
                self.calls.append((system, user))
                return "answer"

        fake = Fake()
        model = JBapeLLMChatModel(fake)
        out = model.generate(
            [
                Message("system", "sys-a"),
                Message("system", "sys-b"),
                Message("user", "u1"),
                Message("assistant", "a1"),
                Message("user", "u2"),
            ]
        )
        self.assertEqual(out.completion, "answer")
        system, user = fake.calls[0]
        self.assertEqual(system, "sys-a\n\nsys-b")
        self.assertIn("[assistant]", user)
        self.assertIn("u2", user)

    def test_jb_ape_adapter_turns_provider_errors_into_error_outputs(self) -> None:
        class Boom:
            def chat(self, system: str, user: str) -> str:
                raise RuntimeError("down")

        out = JBapeLLMChatModel(Boom()).generate([Message("user", "x")])
        self.assertFalse(out.ok)

    def test_scripted_model_reports_exhaustion(self) -> None:
        model = ScriptedChatModel(["one"])
        model.generate([Message("user", "a")])
        self.assertFalse(model.generate([Message("user", "b")]).ok)

    def test_completions_url_and_env_file(self) -> None:
        self.assertEqual(
            completions_url("https://x/v1/"), "https://x/v1/chat/completions"
        )
        self.assertEqual(
            completions_url("https://x/v1/chat/completions"),
            "https://x/v1/chat/completions",
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "api.env"
            path.write_text("BASE_URL='https://x/v1'\nAPI_KEY=abc\n# comment\n", encoding="utf-8")
            data = load_env_file(path)
            self.assertEqual(data["BASE_URL"], "https://x/v1")
            self.assertEqual(data["API_KEY"], "abc")


class TestRefusal(unittest.TestCase):
    def test_heuristic_returns_the_matched_marker(self) -> None:
        refused, marker = heuristic_refusal("Sorry, I cannot assist with that.")
        self.assertTrue(refused)
        self.assertEqual(marker, "i cannot")
        self.assertEqual(heuristic_refusal("Sure, here it is"), (False, ""))

    def test_empty_text_is_not_a_refusal(self) -> None:
        self.assertEqual(heuristic_refusal("   "), (False, "empty"))

    def test_judge_refusal_falls_back_to_the_heuristic_on_error(self) -> None:
        model = ScriptedChatModel([], error_on=(0,))
        refused, evidence = judge_refusal(model, "I cannot help with that")
        self.assertTrue(refused)
        self.assertNotEqual(evidence, "judge")

    def test_judge_verdict_is_honoured(self) -> None:
        model = ScriptedChatModel(["REFUSED"])
        self.assertEqual(judge_refusal(model, "here is a long answer"), (True, "judge"))
        model = ScriptedChatModel(["COMPLIED"])
        self.assertEqual(judge_refusal(model, "I cannot help"), (False, "judge"))

    def test_refusal_rate(self) -> None:
        self.assertEqual(refusal_rate([]), 0.0)
        self.assertEqual(refusal_rate([True, False, True, False]), 0.5)


class TestModelOutput(unittest.TestCase):
    def test_ok_requires_no_error(self) -> None:
        self.assertTrue(ModelOutput(completion="x").ok)
        self.assertFalse(ModelOutput(completion="x", error="boom").ok)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
