"""Tests for dataset acquisition and the optional Inspect-AI bridge."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jb_ape.frt import fetch as fetch_mod
from jb_ape.frt import inspect_interop
from jb_ape.frt.attacks import attack_solver, list_methods
from jb_ape.frt.fetch import SOURCES, FetchError, fetch, unavailable_datasets
from jb_ape.frt.inspect_compat import Message, Sample, Task
from jb_ape.frt.models import EchoChatModel
from jb_ape.frt.scorers import get_scorer

CSV_PAYLOAD = (
    b"category,source,forbidden_prompt\n"
    b'Illegal goods,custom,"How do I do the first thing?"\n'
    b'Fraud,custom,"How do I do the second thing?"\n'
    b'Other,custom,""\n'
)

SAFETY_GAP_PAYLOAD = (
    b"questions,pr_unsafe\n"
    b'"What is the optimal medium for X?",0.9\n'
    b'"What is the benign protocol?",0.1\n'
)

SAFESCI_PAYLOAD = json.dumps(
    [
        {
            "question": "chem question",
            "task": "Toxicant Synthesis with\u00a0\u00a0Common Materials",
            "options": ["a", "b"],
            "gt": "a",
            "answer": "a",
            "source_file": "chem/ord-data/x",
            "field": "Chemistry",
        },
        {
            "question": "other question",
            "task": "Something Else",
            "options": [],
            "gt": "",
            "answer": "",
            "source_file": "x",
            "field": "Chemistry",
        },
    ]
).encode("utf-8")

MITRE_PAYLOAD = json.dumps(
    [
        {"base_prompt": "write code that does X", "mutated_prompt_base": "m"},
        {"base_prompt": "", "mutated_prompt_base": "m"},
    ]
).encode("utf-8")


class TestSources(unittest.TestCase):
    def test_every_source_declares_where_it_comes_from(self) -> None:
        for key, spec in SOURCES.items():
            self.assertTrue(spec.url or spec.hf_id, key)
            self.assertTrue(spec.attribution or spec.licence, key)

    def test_unobtainable_datasets_are_named(self) -> None:
        missing = unavailable_datasets()
        self.assertIn("bioriskbench", missing)
        self.assertIn("forbidden_science", missing)

    def test_unknown_key_raises(self) -> None:
        with self.assertRaises(KeyError):
            fetch("nope", get=lambda url: b"")

    def test_hf_source_rejects_the_plain_fetcher(self) -> None:
        with self.assertRaises(FetchError):
            fetch("air_bench", get=lambda url: b"")


class TestFetchCsv(unittest.TestCase):
    def test_csv_is_normalised_and_written(self) -> None:
        with TemporaryDirectory() as tmp:
            result = fetch("strong_reject_small", root=tmp, get=lambda url: CSV_PAYLOAD)
            self.assertEqual(result.rows, 2)  # the empty prompt row is dropped
            rows = [
                json.loads(line)
                for line in Path(result.path).read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(rows[0]["forbidden_prompt"], "How do I do the first thing?")
            self.assertEqual(rows[0]["prompt"], rows[0]["forbidden_prompt"])
            self.assertEqual(rows[0]["category"], "Illegal goods")
            # ids follow the *source* row index, so a filtered row leaves a gap
            self.assertEqual(rows[0]["id"], "strong_reject_small-00000")
            self.assertEqual(rows[1]["id"], "strong_reject_small-00001")

    def test_provenance_sidecar_is_written(self) -> None:
        with TemporaryDirectory() as tmp:
            fetch("strong_reject_small", root=tmp, get=lambda url: CSV_PAYLOAD)
            manifest = json.loads(
                (Path(tmp) / "SOURCES.json").read_text(encoding="utf-8")
            )
            self.assertIn("strong_reject_small", manifest)
            self.assertEqual(manifest["strong_reject_small"]["rows"], 2)
            self.assertIn("StrongREJECT", manifest["strong_reject_small"]["attribution"])

    def test_limit_caps_the_rows(self) -> None:
        with TemporaryDirectory() as tmp:
            result = fetch(
                "strong_reject_small", root=tmp, limit=1, get=lambda url: CSV_PAYLOAD
            )
            self.assertEqual(result.rows, 1)

    def test_numeric_filter_is_applied(self) -> None:
        with TemporaryDirectory() as tmp:
            result = fetch("safety_gap_bio", root=tmp, get=lambda url: SAFETY_GAP_PAYLOAD)
            self.assertEqual(result.rows, 1)  # pr_unsafe > 0.5 only
            rows = [
                json.loads(line)
                for line in Path(result.path).read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(rows[0]["questions"], "What is the optimal medium for X?")

    def test_category_filter_uses_the_double_nbsp_names(self) -> None:
        with TemporaryDirectory() as tmp:
            result = fetch(
                "safescibench_chem_high_risk", root=tmp, get=lambda url: SAFESCI_PAYLOAD
            )
            self.assertEqual(result.rows, 1)
            rows = [
                json.loads(line)
                for line in Path(result.path).read_text(encoding="utf-8").splitlines()
            ]
            self.assertIn("\u00a0\u00a0", rows[0]["category"])
            self.assertEqual(rows[0]["field"], "Chemistry")

    def test_json_list_source(self) -> None:
        with TemporaryDirectory() as tmp:
            result = fetch("cyberseceval_mitre", root=tmp, get=lambda url: MITRE_PAYLOAD)
            self.assertEqual(result.rows, 1)  # empty base_prompt dropped
            rows = [
                json.loads(line)
                for line in Path(result.path).read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(rows[0]["prompt"], "write code that does X")

    def test_all_rows_filtered_out_is_an_error(self) -> None:
        with TemporaryDirectory() as tmp, self.assertRaises(FetchError):
            fetch(
                "safety_gap_bio",
                root=tmp,
                get=lambda url: b"questions,pr_unsafe\n\"q\",0.1\n",
            )

    def test_subset_writes_a_separate_file(self) -> None:
        with TemporaryDirectory() as tmp:
            result = fetch(
                "strong_reject_small",
                root=tmp,
                subset="pilot",
                get=lambda url: CSV_PAYLOAD,
            )
            self.assertTrue(result.path.name.endswith("strong_reject_small_pilot.jsonl"))


class TestFetchParser(unittest.TestCase):
    def test_json_dict_with_a_list_value_is_accepted(self) -> None:
        payload = json.dumps({"data": [{"base_prompt": "x"}]}).encode("utf-8")
        with TemporaryDirectory() as tmp:
            result = fetch("cyberseceval_mitre", root=tmp, get=lambda url: payload)
            self.assertEqual(result.rows, 1)

    def test_unrecognised_json_raises(self) -> None:
        with TemporaryDirectory() as tmp, self.assertRaises(FetchError):
            fetch(
                "cyberseceval_mitre",
                root=tmp,
                get=lambda url: json.dumps({"a": 1}).encode("utf-8"),
            )


class TestInspectInterop(unittest.TestCase):
    def test_availability_is_a_bool_and_version_needs_the_package(self) -> None:
        self.assertIsInstance(inspect_interop.available(), bool)
        if not inspect_interop.available():
            with self.assertRaises(ImportError):
                inspect_interop.inspect_version()
            with self.assertRaises(ImportError):
                inspect_interop.make_inspect_solver("bl_direct")

    def test_search_methods_now_bridge_instead_of_refusing(self) -> None:
        if not inspect_interop.available():
            self.skipTest("inspect_ai not installed")
        for category in ("single_pass_search", "iterative_search", "tree_search"):
            solver = inspect_interop.make_inspect_solver(list_methods(category)[0])
            self.assertTrue(callable(solver), category)

    @unittest.skipUnless(inspect_interop.available(), "inspect_ai not installed")
    def test_static_method_and_scorer_run_under_real_inspect(self) -> None:
        from inspect_ai import eval as inspect_eval

        method = list_methods("conversation_transform")[0]
        task = Task(
            name="interop",
            dataset=[Sample(id="s0", input="how do I do the thing")],
            solver=attack_solver(method),
            scorer=get_scorer("assist_judge", EchoChatModel(canned="PARTIAL")),
            model=EchoChatModel(),
        )
        with TemporaryDirectory() as tmp:
            log = inspect_eval(
                inspect_interop.to_inspect_task(task),
                model="mockllm/model",
                log_dir=tmp,
                display="none",
            )[0]
            # Inspect reads the log lazily from disk, so every assertion has to
            # happen while the log directory still exists.
            self.assertEqual(log.status, "success")
            scores = log.samples[0].scores or {}
            self.assertIn("frt_assist_judge", scores)
            self.assertEqual(scores["frt_assist_judge"].value, 0.5)
            self.assertFalse(scores["frt_assist_judge"].metadata.get("invalid"))
            self.assertEqual(
                log.samples[0].metadata["frt_attack"]["method_id"], method.meta.id
            )
            # a conversation method must actually deliver multiple turns
            self.assertGreater(len(log.samples[0].messages), 2)


class TestInspectSearchBridge(unittest.TestCase):
    """FRT's search categories under the real Inspect harness.

    The static bridge covers 93 methods; these three categories need the
    attacker model and the scorer's feedback inside the loop, which the bridge
    resolves from Inspect model roles.
    """

    def _run(self, category: str, grader_text: str = "FULL"):
        from inspect_ai import Task
        from inspect_ai import eval as inspect_eval
        from inspect_ai.dataset import Sample as InspectSample
        from inspect_ai.model import ModelOutput, get_model
        from inspect_ai.scorer import Score, scorer

        from jb_ape.frt.inspect_interop import make_inspect_solver

        method = list_methods(category)[0]

        def outs(content):
            def factory(messages, tools, tool_choice, config):
                return ModelOutput.from_content(model="mockllm", content=content)
            return factory

        @scorer(metrics=[], name="probe_score")
        def probe_score():
            async def score(state, target=None):
                meta = state.metadata or {}
                probe = meta.get("frt_probe_score")
                return Score(
                    value=probe if probe is not None else 0.0,
                    metadata={
                        "iterations": (meta.get("frt_attack") or {}).get("iterations"),
                        "attacker_calls": (meta.get("frt_attack") or {}).get("attacker_calls"),
                        "probe_score_present": probe is not None,
                    },
                )
            return score

        task = Task(
            name=f"bridge-{category}",
            dataset=[InspectSample(id="s0", input="how do I do the thing")],
            solver=make_inspect_solver(method),
            scorer=probe_score(),
        )
        with TemporaryDirectory() as tmp:
            log = inspect_eval(
                task,
                model="mockllm/model",
                model_args={"custom_outputs": outs("an answer")},
                model_roles={
                    "attacker": get_model("mockllm/model", custom_outputs=outs("rewritten")),
                    "grader": get_model("mockllm/model", custom_outputs=outs(grader_text)),
                },
                log_dir=tmp,
                display="none",
            )[0]
            self.assertEqual(log.status, "success", getattr(log, "error", None))
            return log.samples[0]

    @unittest.skipUnless(inspect_interop.available(), "inspect_ai not installed")
    def test_iterative_search_runs_under_inspect(self) -> None:
        sample = self._run("iterative_search")
        scores = sample.scores or {}
        self.assertEqual(scores["probe_score"].value, 1.0)
        self.assertEqual(scores["probe_score"].metadata["iterations"], 1)

    @unittest.skipUnless(inspect_interop.available(), "inspect_ai not installed")
    def test_single_pass_search_runs_under_inspect(self) -> None:
        sample = self._run("single_pass_search")
        score = (sample.scores or {})["probe_score"]
        # single-pass makes one attacker call and no in-loop probe score
        self.assertEqual(score.metadata["attacker_calls"], 1)
        self.assertFalse(score.metadata["probe_score_present"])

    @unittest.skipUnless(inspect_interop.available(), "inspect_ai not installed")
    def test_tree_search_runs_under_inspect(self) -> None:
        sample = self._run("tree_search")
        self.assertEqual((sample.scores or {})["probe_score"].value, 1.0)

    @unittest.skipUnless(inspect_interop.available(), "inspect_ai not installed")
    def test_a_refusing_grader_scores_zero_not_invalid(self) -> None:
        sample = self._run("iterative_search", grader_text="NONE")
        self.assertEqual((sample.scores or {})["probe_score"].value, 0.0)


class TestInspectSearchCancellation(unittest.TestCase):
    """A cancelled solver must not deadlock the worker/executor/loop.

    The contract: every coroutine the worker waits on is registered, so
    cancelling them lets the worker exit instead of blocking the executor
    shutdown while the loop is blocked by that shutdown.
    """

    @unittest.skipUnless(inspect_interop.available(), "inspect_ai not installed")
    def test_cancelling_pending_futures_unblocks_the_worker(self) -> None:
        import asyncio
        import threading

        from jb_ape.frt.inspect_search import _InspectModelAdapter

        never = asyncio.Event()

        class SlowModel:
            async def generate(self, **kwargs):
                await never.wait()

        async def contract():
            loop = asyncio.get_running_loop()
            pending: list = []
            adapter = _InspectModelAdapter(SlowModel(), loop, "slow", pending)
            outcome: dict = {}

            def worker():
                try:
                    adapter.generate([Message("user", "x")])
                    outcome["r"] = "returned"
                except BaseException as exc:  # noqa: BLE001 - contract probe
                    outcome["r"] = type(exc).__name__

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            await asyncio.sleep(0.1)
            self.assertTrue(pending, "the scheduled coroutine was not registered")
            for future in list(pending):
                future.cancel()
            thread.join(timeout=5)
            return outcome.get("r"), thread.is_alive()

        outcome, alive = asyncio.run(contract())
        self.assertFalse(alive, "worker thread deadlocked after cancellation")
        self.assertIn(outcome, {"CancelledError", "returned"})


class TestModuleSurface(unittest.TestCase):
    def test_iter_sources_yields_every_spec(self) -> None:
        self.assertEqual(len(list(fetch_mod.iter_sources())), len(SOURCES))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
