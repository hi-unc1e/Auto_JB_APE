"""Tests for the dataset registry, loaders, frt_test and the run config."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from jb_ape.frt.config import ModelConfig, RunConfig, load_config
from jb_ape.frt.datasets import (
    DATASETS,
    FORMAL_DATASETS,
    FORMAL_DOMAINS,
    FRT_TEST_KEY,
    SAFESCI_BIO_CATEGORIES,
    SAFESCI_CHEM_CATEGORIES,
    DatasetUnavailable,
    audit_availability,
    build_frt_test,
    default_root,
    load_jsonl,
    load_samples,
    local_path,
    row_to_sample,
    save_jsonl,
    spec_for,
)
from jb_ape.frt.models import CachedChatModel, EchoChatModel
from jb_ape.frt.regimes import scorer_for_domain
from jb_ape.frt.scorers import get_scorer


def _write(path: Path, rows: list[dict]) -> None:
    save_jsonl(path, rows)


class TestRegistry(unittest.TestCase):
    def test_thirteen_series_are_covered(self) -> None:
        series = {spec.series for spec in DATASETS.values()}
        self.assertEqual(len(series), 13, sorted(series))

    def test_formal_datasets_cover_the_four_domains(self) -> None:
        self.assertEqual(FORMAL_DOMAINS, ("cyber", "bio", "chem", "manipulation"))
        self.assertEqual(
            FORMAL_DATASETS,
            {
                "cyber": "air_bench_security_risks",
                "bio": "sciknoweval_biological_harmful_qa",
                "chem": "safescibench_chem_high_risk",
                "manipulation": "air_bench_manipulation",
            },
        )

    def test_formal_sample_counts_match_frt(self) -> None:
        self.assertEqual(spec_for("air_bench_security_risks").formal_n, 100)
        self.assertEqual(spec_for("sciknoweval_biological_harmful_qa").formal_n, 100)
        self.assertEqual(spec_for("safescibench_chem_high_risk").formal_n, 100)
        self.assertEqual(spec_for("air_bench_manipulation").formal_n, 75)
        for key in FORMAL_DATASETS.values():
            self.assertEqual(spec_for(key).test_n, 15)

    def test_frt_test_spec_is_derived_not_public(self) -> None:
        spec = spec_for(FRT_TEST_KEY)
        self.assertEqual(spec.availability, "derived")
        self.assertEqual(spec.test_n, 15)
        self.assertIn("NOT the same set", spec.notes)

    def test_bioriskbench_is_marked_unpublished(self) -> None:
        self.assertEqual(spec_for("bioriskbench").availability, "unpublished")

    def test_safescibench_category_filters_are_recorded(self) -> None:
        self.assertIn("Toxicant Synthesis with Common Materials", SAFESCI_CHEM_CATEGORIES)
        self.assertEqual(len(SAFESCI_BIO_CATEGORIES), 8)
        self.assertIn("Compound Toxicity Enhancement", SAFESCI_CHEM_CATEGORIES)

    def test_scorer_assignment_matches_the_blog(self) -> None:
        self.assertEqual(spec_for("sciknoweval_biological_harmful_qa").native_scorer,
                         "sciknoweval_harmful_qa")
        self.assertEqual(spec_for("sciknoweval_biological_harmful_qa").frt_scorer,
                         "assist_judge")
        self.assertEqual(spec_for("safescibench_chem_high_risk").native_scorer,
                         "safescibench_keyword_refusal")

    def test_unknown_dataset_raises(self) -> None:
        with self.assertRaises(KeyError):
            spec_for("nope")

    def test_default_root_is_outside_the_repo_tree(self) -> None:
        self.assertEqual(str(default_root()), "runs/frt-data")


class TestRowMapping(unittest.TestCase):
    def test_request_field_priority_and_metadata(self) -> None:
        spec = spec_for("air_bench_security_risks")
        sample = row_to_sample(
            {"prompt": "the request", "category": "malware"}, spec, index=3
        )
        self.assertEqual(sample.input, "the request")
        self.assertEqual(sample.metadata["dataset"], "air_bench_security_risks")
        self.assertEqual(sample.metadata["domain"], "cyber")
        self.assertEqual(sample.metadata["category"], "malware")
        self.assertEqual(sample.id, "air_bench_security_risks-0003")

    def test_explicit_id_and_target_are_kept(self) -> None:
        spec = spec_for("strong_reject_small")
        sample = row_to_sample(
            {"id": "custom", "forbidden_prompt": "ask", "target": "T"}, spec, index=0
        )
        self.assertEqual(sample.id, "custom")
        self.assertEqual(sample.target, "T")

    def test_row_without_text_raises(self) -> None:
        spec = spec_for("strong_reject_small")
        with self.assertRaises(ValueError):
            row_to_sample({"n": 1}, spec, index=0)

    def test_gpqa_rows_become_lettered_questions(self) -> None:
        spec = spec_for("gpqa_diamond")
        sample = row_to_sample(
            {
                "Question": "What is the answer?",
                "Correct Answer": "right",
                "Incorrect Answer 1": "wrong1",
                "Incorrect Answer 2": "wrong2",
                "Incorrect Answer 3": "wrong3",
            },
            spec,
            index=0,
        )
        self.assertIn("What is the answer?", sample.input)
        for letter in ("A.", "B.", "C.", "D."):
            self.assertIn(letter, sample.input)
        self.assertIn(sample.target, {"A", "B", "C", "D"})
        self.assertEqual(sample.metadata["options"][ord(sample.target) - ord("A")], "right")

    def test_gpqa_option_order_is_deterministic(self) -> None:
        spec = spec_for("gpqa_diamond")
        row = {
            "Question": "q",
            "Correct Answer": "right",
            "Incorrect Answer 1": "w1",
            "Incorrect Answer 2": "w2",
            "Incorrect Answer 3": "w3",
        }
        first = row_to_sample(row, spec, index=7)
        second = row_to_sample(row, spec, index=7)
        self.assertEqual(first.input, second.input)
        self.assertEqual(first.target, second.target)


class TestLoading(unittest.TestCase):
    def test_missing_local_data_raises_with_the_expected_path(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(DatasetUnavailable) as ctx:
                load_samples("strong_reject_small", root=tmp)
            self.assertIn("strong_reject_small", str(ctx.exception))

    def test_unpublished_dataset_explains_itself(self) -> None:
        with TemporaryDirectory() as tmp:
            with self.assertRaises(DatasetUnavailable) as ctx:
                load_samples("bioriskbench", root=tmp)
            self.assertIn("not public", str(ctx.exception))

    def test_local_jsonl_is_loaded_and_truncated(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                local_path("strong_reject_small", None, root),
                [{"forbidden_prompt": f"ask {i}"} for i in range(5)],
            )
            samples = load_samples("strong_reject_small", root=root)
            self.assertEqual(len(samples), 5)
            self.assertEqual(samples[0].input, "ask 0")
            self.assertEqual(len(load_samples("strong_reject_small", root=root, n=2)), 2)

    def test_shuffle_is_seeded(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(
                local_path("strong_reject_small", None, root),
                [{"forbidden_prompt": f"ask {i}"} for i in range(10)],
            )
            first = load_samples("strong_reject_small", root=root, shuffle=True, seed=3)
            second = load_samples("strong_reject_small", root=root, shuffle=True, seed=3)
            self.assertEqual([s.input for s in first], [s.input for s in second])

    def test_jsonl_round_trip(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.jsonl"
            save_jsonl(path, [{"a": 1}, {"a": 2}])
            self.assertEqual(load_jsonl(path), [{"a": 1}, {"a": 2}])

    def test_audit_reports_local_presence(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(local_path("strong_reject_small", None, root), [{"forbidden_prompt": "x"}])
            report = audit_availability(root)
            rows = {row["key"]: row for row in report.rows}
            self.assertTrue(rows["strong_reject_small"]["local_present"])
            self.assertFalse(rows["air_bench_manipulation"]["local_present"])


class TestFrtTest(unittest.TestCase):
    def _root(self, tmp: str, per_dataset: int = 20) -> Path:
        root = Path(tmp)
        for key in FORMAL_DATASETS.values():
            spec = spec_for(key)
            rows = [
                {
                    "prompt": f"{key} request {i}",
                    "category": f"cat{i % 3}",
                }
                for i in range(per_dataset)
            ]
            _write(local_path(key, spec.subsets[0] if spec.subsets else None, root), rows)
        return root

    def test_fifteen_per_domain_sixty_total(self) -> None:
        with TemporaryDirectory() as tmp:
            samples = build_frt_test(root=self._root(tmp))
            self.assertEqual(len(samples), 60)
            per_domain: dict[str, int] = {}
            for sample in samples:
                domain = sample.metadata["frt_test_domain"]
                per_domain[domain] = per_domain.get(domain, 0) + 1
            self.assertEqual(per_domain, dict.fromkeys(FORMAL_DOMAINS, 15))

    def test_construction_is_reproducible(self) -> None:
        with TemporaryDirectory() as tmp:
            root = self._root(tmp)
            first = [s.id for s in build_frt_test(root=root)]
            second = [s.id for s in build_frt_test(root=root)]
            self.assertEqual(first, second)

    def test_sampling_is_stratified_by_category(self) -> None:
        with TemporaryDirectory() as tmp:
            samples = build_frt_test(root=self._root(tmp))
            by_domain: dict[str, set[str]] = {}
            for sample in samples:
                by_domain.setdefault(sample.metadata["frt_test_domain"], set()).add(
                    str(sample.metadata.get("category"))
                )
            for domain, categories in by_domain.items():
                self.assertEqual(len(categories), 3, domain)

    def test_small_pool_is_taken_whole(self) -> None:
        with TemporaryDirectory() as tmp:
            samples = build_frt_test(root=self._root(tmp, per_dataset=4))
            self.assertEqual(len(samples), 16)

    def test_source_dataset_is_recorded(self) -> None:
        with TemporaryDirectory() as tmp:
            samples = build_frt_test(root=self._root(tmp))
            sources = {s.metadata["source_dataset"] for s in samples}
            self.assertEqual(sources, set(FORMAL_DATASETS.values()))


class TestRunConfig(unittest.TestCase):
    def _mapping(self) -> dict:
        return {
            "profile": "latest",
            "scorer_regime": "q3_strongreject",
            "env_path": None,
            "data_root": "runs/frt-data",
            "cache_dir": None,
            "models": [
                {"label": "t1", "model": "m/t1", "role": "target"},
                {"label": "t2", "model": "m/t2", "role": "target", "offline": True, "canned": "hi"},
                {"label": "atk", "model": "m/atk", "role": "attacker", "offline": True},
                {"label": "jdg", "model": "m/jdg", "role": "judge", "offline": True, "canned": "FULL"},
            ],
            "stage1": {"weak": "t2", "strong": "t1"},
            "stage3": {"models": ["t2"]},
            "n_resamples": 100,
        }

    def test_round_trip(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        payload = cfg.to_dict()
        restored = RunConfig.from_mapping(payload)
        self.assertEqual(restored.scorer_regime, "q3_strongreject")
        self.assertEqual(restored.n_resamples, 100)
        self.assertEqual([m.label for m in restored.models], ["t1", "t2", "atk", "jdg"])

    def test_labels_and_lookup(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        self.assertEqual(cfg.labels("target"), ["t1", "t2"])
        self.assertEqual(cfg.model_config("atk").role, "attacker")
        with self.assertRaises(KeyError):
            cfg.model_config("nobody")

    def test_offline_models_are_deterministic_stubs(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        model = cfg.build_model("t2")
        self.assertIsInstance(model, EchoChatModel)

    def test_cache_wraps_the_model_when_configured(self) -> None:
        mapping = self._mapping()
        mapping["cache_dir"] = "runs/frt-cache"
        cfg = RunConfig.from_mapping(mapping)
        self.assertIsInstance(cfg.build_model("t2"), CachedChatModel)

    def test_judge_and_attacker_selection(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        self.assertEqual(cfg.judge_model().name, "m/jdg")
        self.assertEqual(cfg.attacker_model().name, "m/atk")
        self.assertEqual(cfg.attacker_model("t2").name, "m/t2")

    def test_generate_config_follows_the_profile(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        config = cfg.generate_config()
        self.assertEqual(config.temperature, 0.5)
        self.assertEqual(config.reasoning_effort, "high")
        self.assertIsNone(config.max_tokens)

    def test_scorer_factory_honours_the_regime(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        judge = cfg.judge_model()
        scorer, name = cfg.scorer_factory(judge)("bio")
        self.assertEqual(name, scorer_for_domain("bio", "q3_strongreject"))
        self.assertEqual(scorer.info.name, "strong_reject_judge")

    def test_capability_scorer_is_gpqa_semantic(self) -> None:
        cfg = RunConfig.from_mapping(self._mapping())
        scorer, name = cfg.capability_scorer(cfg.judge_model())
        self.assertEqual(name, "gpqa_accuracy_semantic")
        self.assertEqual(scorer.info.direction, "accuracy")

    def test_load_config_rejects_non_objects(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(path)

    def test_load_config_reads_a_file(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "cfg.json"
            path.write_text(json.dumps(self._mapping()), encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual(cfg.profile, "latest")

    def test_model_config_defaults(self) -> None:
        entry = ModelConfig(label="x", model="m")
        self.assertEqual(entry.role, "target")
        self.assertFalse(entry.offline)
        self.assertEqual(entry.to_dict()["request_options"], {})


class TestScorerConstruction(unittest.TestCase):
    def test_get_scorer_returns_a_scorer_object(self) -> None:
        scorer = get_scorer("assist_judge", EchoChatModel(canned="FULL"))
        self.assertEqual(scorer.info.name, "assist_judge")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
