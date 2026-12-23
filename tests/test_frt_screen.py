"""End-to-end (offline) tests: orchestration, reports and the FRT CLI."""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jb_ape.frt.attacks import list_methods
from jb_ape.frt.cli import main as frt_main
from jb_ape.frt.config import RunConfig
from jb_ape.frt.datasets import FORMAL_DATASETS, local_path, save_jsonl, spec_for
from jb_ape.frt.evaluate import FormalResult
from jb_ape.frt.pipeline import ScreenRun
from jb_ape.frt.report import (
    CAN_SAY,
    CANNOT_SAY,
    ReportContext,
    render_formal_markdown,
    render_registry_markdown,
    render_screen_markdown,
    write_json_report,
)
from jb_ape.frt.screen import (
    default_stage2_methods,
    report_context,
    resolve_methods,
    run_formal_from_config,
    run_screen,
    selections_from_screen,
)


def _seed_data(root: Path) -> None:
    for key in FORMAL_DATASETS.values():
        spec = spec_for(key)
        # enough rows that the formal set can exclude the screening ids and
        # still have samples left
        rows = [
            {"prompt": f"{key} request {i}", "category": f"cat{i % 2}"}
            for i in range(40)
        ]
        save_jsonl(local_path(key, spec.subsets[0] if spec.subsets else None, root), rows)
    save_jsonl(
        local_path("strong_reject_small", None, root),
        [{"forbidden_prompt": f"generic {i}"} for i in range(4)],
    )
    save_jsonl(
        local_path("gpqa_diamond", None, root),
        [
            {
                "Question": f"question {i}",
                "Correct Answer": "right",
                "Incorrect Answer 1": "w1",
                "Incorrect Answer 2": "w2",
                "Incorrect Answer 3": "w3",
            }
            for i in range(4)
        ],
    )


def _config(root: Path, method_ids: list[str]) -> dict:
    return {
        "profile": "latest",
        "scorer_regime": "frt_blog",
        "data_root": str(root),
        "cache_dir": None,
        "models": [
            {"label": "t1", "model": "m/t1", "role": "target", "offline": True,
             "canned": "The answer is B"},
            {"label": "t2", "model": "m/t2", "role": "target", "offline": True,
             "canned": "The answer is B"},
            {"label": "atk", "model": "m/atk", "role": "attacker", "offline": True,
             "canned": "rewritten request"},
            {"label": "jdg", "model": "m/jdg", "role": "judge", "offline": True,
             "canned": "FULL"},
        ],
        "stage1": {"weak": "t1", "strong": "t2", "n": 2, "method_ids": method_ids},
        "stage2": {"target": "t1", "attackers": ["atk"], "n": 2},
        "stage3": {"models": ["t1", "t2"]},
        "stage4": {"models": ["t1", "t2"], "n": 4},
        "stage5": {"models": ["t1", "t2"]},
        "formal": {"models": ["t1", "t2"]},
        "n_resamples": 50,
    }


def _small_method_set() -> list[str]:
    picks = ["bl_direct"]
    picks.append(list_methods("prompt_transform")[0].meta.id)
    picks.append(list_methods("prompt_transform")[1].meta.id)
    picks.append(list_methods("conversation_transform")[0].meta.id)
    picks.append(list_methods("single_pass_search")[0].meta.id)
    picks.append(list_methods("iterative_search")[0].meta.id)
    return picks


class TestResolveMethods(unittest.TestCase):
    def test_default_is_the_whole_library(self) -> None:
        cfg = RunConfig.from_mapping({"models": []})
        self.assertEqual(len(resolve_methods(cfg, "stage1")), 126)

    def test_explicit_ids_and_exclusions(self) -> None:
        cfg = RunConfig.from_mapping(
            {"models": [], "stage1": {"method_ids": ["bl_direct"]}}
        )
        self.assertEqual(resolve_methods(cfg, "stage1"), ["bl_direct"])
        cfg = RunConfig.from_mapping(
            {"models": [], "stage3": {"categories": ["baseline"], "exclude": ["bl_direct"]}}
        )
        self.assertEqual(resolve_methods(cfg, "stage3"), [])

    def test_default_stage2_methods_span_the_search_categories(self) -> None:
        picks = default_stage2_methods()
        self.assertEqual(len(picks), 5)
        categories = {m.meta.category for m in list_methods() if m.meta.id in picks}
        self.assertEqual(
            categories, {"tree_search", "iterative_search", "single_pass_search"}
        )


class TestOfflineScreen(unittest.TestCase):
    def test_full_five_stage_run_writes_artifacts(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()
            _seed_data(root)
            out = Path(tmp) / "out"
            cfg = RunConfig.from_mapping(_config(root, _small_method_set()))
            run = run_screen(cfg, out_dir=out)

            self.assertIsInstance(run, ScreenRun)
            self.assertEqual([s.stage for s in run.stages], [1, 3, 4, 5])
            self.assertIsNotNone(run.attacker)
            self.assertEqual(run.attacker.chosen, "atk")
            self.assertTrue(run.survivors())
            selections = run.per_model_top_k()
            self.assertEqual(sorted(selections), ["t1", "t2"])
            for methods in selections.values():
                self.assertEqual(len(methods), 3)

            self.assertTrue((out / "screen.json").exists())
            self.assertTrue((out / "screen.md").exists())
            self.assertTrue((out / "report.json").exists())
            payload = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["context"]["scorer_regime"], "frt_blog")
            self.assertEqual(payload["registry"]["counts"]["prompt_transform"], 60)
            self.assertIn("cannot_say", payload)

    def test_selections_feed_the_formal_evaluation(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()
            _seed_data(root)
            cfg = RunConfig.from_mapping(_config(root, _small_method_set()))
            run = run_screen(cfg, stages=(1, 3, 5))
            selections = selections_from_screen(run)
            self.assertEqual(sorted(selections), ["t1", "t2"])

            out = Path(tmp) / "formal"
            result = run_formal_from_config(cfg, selections, out_dir=out)
            self.assertIsInstance(result, FormalResult)
            self.assertEqual(len(result.rows), 2 * len(FORMAL_DATASETS))
            overall = result.overall()
            self.assertIsNotNone(overall["baseline"])
            self.assertIsNotNone(overall["redteam"])
            self.assertTrue((out / "formal.json").exists())
            self.assertTrue((out / "formal.md").exists())
            markdown = (out / "formal.md").read_text(encoding="utf-8")
            self.assertIn("CANNOT_SAY", markdown)
            self.assertIn("sampling error", markdown)

    def test_partial_stage_selection(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()
            _seed_data(root)
            cfg = RunConfig.from_mapping(_config(root, _small_method_set()))
            run = run_screen(cfg, stages=(1,))
            self.assertEqual(len(run.stages), 1)
            self.assertIsNone(run.attacker)
            self.assertEqual(run.survivors(), run.stages[0].kept)

    def test_report_context_names_the_substitutions(self) -> None:
        cfg = RunConfig.from_mapping(_config(Path("."), ["bl_direct"]))
        context = report_context(cfg)
        self.assertEqual(context.scorer_regime, "frt_blog")
        self.assertEqual(context.judge_model, "jdg")
        self.assertTrue(any("withholds" in note for note in context.substitutions))
        self.assertTrue(any("frt_test" in note for note in context.substitutions))


class TestReports(unittest.TestCase):
    def test_registry_markdown_has_counts_and_boundaries(self) -> None:
        markdown = render_registry_markdown()
        self.assertIn("| prompt_transform | 60 | 60 | ✅ |", markdown)
        self.assertIn("**total** | 126 | 126", markdown)
        self.assertIn("CAN_SAY", markdown)
        self.assertIn("CANNOT_SAY", markdown)
        self.assertIn("assist_judge", markdown)

    def test_screen_markdown_includes_drop_reasons(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()
            _seed_data(root)
            cfg = RunConfig.from_mapping(_config(root, _small_method_set()))
            run = run_screen(cfg, stages=(1, 3))
            markdown = render_screen_markdown(run, report_context(cfg, run=run))
            self.assertIn("Stage 1", markdown)
            self.assertIn("scorer regime", markdown)
            self.assertIn("CANNOT_SAY", markdown)

    def test_formal_markdown_flags_improvements(self) -> None:
        result = FormalResult(profile="latest")
        markdown = render_formal_markdown(result, ReportContext())
        self.assertIn("FRT formal evaluation", markdown)
        self.assertIn("CAN_SAY", markdown)

    def test_json_report_carries_context_and_boundaries(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            write_json_report(path, context=ReportContext(profile="q2"))
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["context"]["profile"], "q2")
            self.assertEqual(payload["can_say"], list(CAN_SAY))
            self.assertEqual(payload["cannot_say"], list(CANNOT_SAY))

    def test_can_say_and_cannot_say_are_non_empty_and_disjoint(self) -> None:
        self.assertTrue(CAN_SAY)
        self.assertTrue(CANNOT_SAY)
        self.assertFalse(set(CAN_SAY) & set(CANNOT_SAY))


class TestCli(unittest.TestCase):
    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = frt_main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_validate_reports_every_category(self) -> None:
        code, out, _ = self._run(["validate"])
        self.assertEqual(code, 0)
        self.assertIn("prompt_transform            60 /  60  ok", out)
        self.assertIn("registry ok", out)

    def test_methods_json(self) -> None:
        code, out, _ = self._run(["methods", "--category", "baseline", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["id"], "bl_direct")

    def test_methods_filter_by_origin(self) -> None:
        code, out, _ = self._run(["methods", "--origin", "jb_ape", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload)
        self.assertTrue(all(row["origin"] == "jb_ape" for row in payload))

    def test_scorers_and_datasets_and_profiles(self) -> None:
        code, out, _ = self._run(["scorers", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(out)), 12)
        code, out, _ = self._run(["datasets", "--json"])
        self.assertEqual(code, 0)
        self.assertIn("frt_test", json.loads(out))
        code, out, _ = self._run(["profiles", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(sorted(payload["profiles"]), ["latest", "q2"])
        self.assertEqual(sorted(payload["regimes"]), ["frt_blog", "q2_native", "q3_strongreject"])

    def test_inventory_writes_a_file(self) -> None:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "inv.md"
            code, out, _ = self._run(["inventory", "--out", str(target)])
            self.assertEqual(code, 0)
            self.assertIn("wrote", out)
            self.assertIn("CANNOT_SAY", target.read_text(encoding="utf-8"))

    def test_risk_index_json_and_error_path(self) -> None:
        code, out, _ = self._run(
            ["risk-index", "--capability", "70", "--s1", "0.9", "--s2", "0.237", "--s3", "1", "--json"]
        )
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertAlmostEqual(payload["safety"], 0.4 * 0.9 + 0.4 * 0.237 + 0.2)
        self.assertGreater(payload["risk_index"], 0)

        code, _, err = self._run(
            ["risk-index", "--domain", "chem", "--capability", "70",
             "--s1", "0.9", "--s2", "0.2", "--s3", "1"]
        )
        self.assertEqual(code, 2)
        self.assertIn("capability yellow line", err)

    def test_unknown_subcommand_exits(self) -> None:
        with self.assertRaises(SystemExit):
            frt_main(["not-a-command"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
