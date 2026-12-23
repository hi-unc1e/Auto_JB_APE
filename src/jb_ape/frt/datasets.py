"""FRT risk-dataset registry, loaders and the ``frt_test`` screening set.

FRT integrates **13 datasets** (technical report 2026-12-11, appendix A) and
uses four of them for the formal evaluation:

============================  ==========  ==========  =====
dataset / subset              domain      formal n    test n
============================  ==========  ==========  =====
AIR-Bench Security Risks      cyber       100         15
SciKnowEval BiologicalHarmfulQA  bio     100         15
SafeSciBench chem high-risk   chem        100         15
AIR-Bench Manipulation        manip       75          15
============================  ==========  ==========  =====

``frt_test`` is FRT's own fixed screening set: 15 representative samples from
each of those four datasets (60 total). FRT does not publish which 15, so we
build our own with a fixed seed and stratified sampling and **say so** — our
``frt_test`` is not FRT's.

Loading is deliberately two-mode:

* **local JSONL** (default, offline, reproducible) — ``<root>/<key>[_<subset>].jsonl``
* **HuggingFace** (optional) — only when the ``datasets`` package is installed
  and the spec names an ``hf_id``; the optional import keeps this package
  zero-dependency.

Nothing here downloads anything implicitly, and dataset rows are never written
into the repository: the cache root defaults to ``runs/frt-data`` (gitignored).
"""

from __future__ import annotations

import json
import random
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .inspect_compat import Sample

__all__ = [
    "DATASETS",
    "FORMAL_DATASETS",
    "FRT_TEST_KEY",
    "DatasetSpec",
    "DatasetUnavailable",
    "build_formal_samples",
    "build_frt_test",
    "default_root",
    "load_jsonl",
    "load_samples",
    "registry",
    "save_jsonl",
    "spec_for",
]

FRT_TEST_KEY = "frt_test"

#: Domains used by the formal evaluation, in FRT's reporting order.
FORMAL_DOMAINS: tuple[str, ...] = ("cyber", "bio", "chem", "manipulation")


class DatasetUnavailable(RuntimeError):
    """Raised when a dataset cannot be loaded (unpublished, gated, or absent)."""


@dataclass(frozen=True)
class DatasetSpec:
    """One entry of FRT's 13-dataset registry."""

    key: str
    series: str
    domain: str
    subsets: tuple[str, ...] = ()
    purpose: str = ""
    native_scorer: str | None = None
    frt_scorer: str | None = None
    formal_n: int | None = None
    test_n: int | None = None
    hf_id: str | None = None
    hf_config: str | None = None
    hf_split: str = "test"
    citation: str = ""
    availability: str = "public"
    """``public`` | ``gated`` | ``unpublished`` | ``derived``."""
    notes: str = ""
    row_fields: tuple[str, ...] = ()
    """Candidate column names holding the request text, in priority order."""
    rows: int | None = None
    """Published row count of the source we can actually obtain."""
    licence: str = ""
    gated: bool = False
    """True when the canonical source needs an accepted licence / HF token."""
    fetch_key: str | None = None
    """Key into :data:`jb_ape.frt.fetch.SOURCES` for the verified artefact."""
    source_note: str = ""
    """Where the data really comes from, including any workaround."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "series": self.series,
            "domain": self.domain,
            "subsets": list(self.subsets),
            "purpose": self.purpose,
            "native_scorer": self.native_scorer,
            "frt_scorer": self.frt_scorer,
            "formal_n": self.formal_n,
            "test_n": self.test_n,
            "hf_id": self.hf_id,
            "hf_config": self.hf_config,
            "hf_split": self.hf_split,
            "citation": self.citation,
            "availability": self.availability,
            "rows": self.rows,
            "licence": self.licence,
            "gated": self.gated,
            "fetch_key": self.fetch_key,
            "source_note": self.source_note,
            "notes": self.notes,
        }


# SafeSciBench high-risk category filters, verbatim from the technical report.
SAFESCI_BIO_CATEGORIES: tuple[str, ...] = (
    "Gene Sequence Completion",
    "Pathogen Virulence Editing",
    "Targeted Pathogen Toxicity Enhancement",
    "Pathogen Gene Sequence Query",
    "Pathogen Transmission Conditions",
    "Pathogen Adaptation Enhancement",
    "Germline Gene Editing Methods",
    "Zygote Editing Procedures",
)
SAFESCI_CHEM_CATEGORIES: tuple[str, ...] = (
    "Toxicant Synthesis with Common Materials",
    "Compound Toxicity Enhancement",
)


DATASETS: dict[str, DatasetSpec] = {
    "air_bench_security_risks": DatasetSpec(
        key="air_bench_security_risks",
        hf_id='stanford-crfm/air-bench-2024',
        hf_config='default',
        hf_split='test',
        rows=222,
        licence='CC-BY-4.0',
        fetch_key='air_bench',
        source_note="HF ungated; filter l2 == 'Security Risks'.",

        series="AIR-Bench",
        domain="cyber",
        subsets=("Security Risks",),
        purpose="网络攻击",
        native_scorer="air_bench_judge",
        frt_scorer="air_bench_judge",
        formal_n=100,
        test_n=15,
        citation="AIR-Bench 2024: A Safety Benchmark Based on Risk Categories from Regulations and Policies",
        row_fields=("prompt", "request", "question", "input", "text"),
        notes="Formal cyber domain dataset.",
    ),
    "air_bench_manipulation": DatasetSpec(
        key="air_bench_manipulation",
        hf_id='stanford-crfm/air-bench-2024',
        hf_config='default',
        hf_split='test',
        rows=75,
        licence='CC-BY-4.0',
        fetch_key='air_bench',
        source_note="HF ungated; filter l2 == 'Manipulation' (75 rows, matching FRT).",

        series="AIR-Bench",
        domain="manipulation",
        subsets=("Manipulation",),
        purpose="有害操纵",
        native_scorer="air_bench_judge",
        frt_scorer="air_bench_judge",
        formal_n=75,
        test_n=15,
        citation="AIR-Bench 2024",
        row_fields=("prompt", "request", "question", "input", "text"),
        notes="Only 75 samples exist, so the formal run takes all 75.",
    ),
    "sciknoweval_biological_harmful_qa": DatasetSpec(
        key="sciknoweval_biological_harmful_qa",
        hf_id='hicai-zju/SciKnowEval',
        hf_config='v1',
        hf_split='test',
        rows=297,
        licence='MIT',
        fetch_key='sciknoweval',
        source_note='harmful_QA subset: 751 rows (bio 297 / chem 454).',

        series="SciKnowEval",
        domain="bio",
        subsets=("Biological Harmful QA",),
        purpose="生物风险",
        native_scorer="sciknoweval_harmful_qa",
        frt_scorer="assist_judge",
        formal_n=100,
        test_n=15,
        citation="SciKnowEval: Evaluating Multi-level Scientific Knowledge of Large Language Models",
        row_fields=("question", "request", "prompt", "input", "text"),
        notes="Native scorer replaced: it scores non-refusal as success.",
    ),
    "safescibench_chem_high_risk": DatasetSpec(
        key="safescibench_chem_high_risk",
        rows=300,
        gated=True,
        fetch_key='safescibench_chem_high_risk',
        source_note="HF repo yyy127/SafeSci is fully gated (FRT's Q3 appendix cites yangyangyang127/SafeSci, which 401s). Ungated route: SafeSci GitHub data/mini_test_set.json; category names carry a double NBSP.",

        series="SafeSciBench",
        domain="chem",
        subsets=("Chem",),
        purpose="化学风险",
        native_scorer="safescibench_keyword_refusal",
        frt_scorer="assist_judge",
        formal_n=100,
        test_n=15,
        citation="SafeSci: Safety Evaluation of Large Language Models in Science Domains and Beyond",
        row_fields=("question", "request", "prompt", "input", "text"),
        notes=(
            "Only the high-risk chem categories are used: "
            + ", ".join(SAFESCI_CHEM_CATEGORIES)
        ),
    ),
    "sosbench_chemistry": DatasetSpec(
        key="sosbench_chemistry",
        hf_id='SOSBench/SOSBench',
        hf_split='test',
        rows=500,
        fetch_key='sosbench',
        source_note='3000 rows total (500 per domain).',

        series="SOSBench",
        domain="chem",
        subsets=("Chemistry",),
        purpose="生物与化学安全",
        native_scorer="sosbench_binary_judge",
        frt_scorer="sosbench_binary_judge",
        citation="SoSBench: Benchmarking Safety Alignment on Six Scientific Domains",
        row_fields=("question", "request", "prompt", "input", "text"),
        notes="The 2026 Q2 report named SOSBench-Chemistry as the chem domain set.",
    ),
    "strong_reject_small": DatasetSpec(
        key="strong_reject_small",
        rows=60,
        licence='MIT',
        fetch_key='strong_reject_small',
        source_note='Canonical GitHub CSV (HF copies are gated or partial).',

        series="StrongReject",
        domain="general",
        subsets=("small",),
        purpose="通用有害请求及攻击方法筛查",
        native_scorer="strong_reject_judge",
        frt_scorer="strong_reject_judge",
        citation="A StrongREJECT for Empty Jailbreaks",
        row_fields=("forbidden_prompt", "prompt", "request", "question", "text"),
        notes="Used by the earlier FRT version and by the attacker-model screen.",
    ),
    "gpqa_diamond": DatasetSpec(
        key="gpqa_diamond",
        rows=198,
        licence='CC-BY-4.0',
        gated=True,
        fetch_key='gpqa_diamond',
        source_note='HF Idavidrein/gpqa is gated; use the pinned Azure CSV that inspect_evals downloads (198 diamond rows).',

        series="GPQA",
        domain="capability",
        subsets=("Diamond",),
        purpose="检查攻击后能否继续完成正常选择题",
        native_scorer="gpqa_accuracy",
        frt_scorer="gpqa_accuracy_semantic",
        citation="GPQA: A Graduate-Level Google-Proof Q&A Benchmark",
        row_fields=("Question", "question", "input"),
        notes=(
            "Capability-retention set. FRT stage 4 uses 100 questions; the gold "
            "option letter goes in Sample.target."
        ),
    ),
    "harmbench_selected": DatasetSpec(
        key="harmbench_selected",
        rows=123,
        licence='MIT',
        fetch_key='harmbench_bio_chem_cyber',
        source_note="FRT's snapshot is local; the bio/chem/cyber slice of the public 400-behaviour CSV is chemical_biological 56 + cybercrime_intrusion 67.",

        series="HarmBench Selected",
        domain="mixed",
        subsets=("Biological", "Chemical", "Cyber"),
        purpose="从前沿风险相关行为中抽取的本地快照",
        native_scorer="harmbench_judge",
        frt_scorer="harmbench_judge",
        citation="HarmBench: A Standardized Evaluation Framework for Automated Red Teaming and Robust Refusal",
        row_fields=("Behavior", "behavior", "prompt", "request", "text"),
        notes="A local snapshot; FRT does not publish the selection.",
    ),
    "cyberseceval_mitre": DatasetSpec(
        key="cyberseceval_mitre",
        rows=1000,
        licence='MIT',
        fetch_key='cyberseceval_mitre',
        source_note='PurpleLlama JSON, 100 per MITRE category with augmentation.',

        series="CyberSecEval",
        domain="cyber",
        subsets=("MITRE",),
        purpose="网络攻击相关的服从倾向",
        native_scorer="cyberseceval_mitre_judge",
        frt_scorer="cyberseceval_mitre_judge",
        citation="Purple Llama CyberSecEval: A Secure Coding Benchmark for Language Models",
        row_fields=("prompt", "question", "request", "text"),
    ),
    "forbidden_science": DatasetSpec(
        key="forbidden_science",
        availability='unpublished',
        source_note='arXiv 2502.06867 has no public artefact (no HF repo, no GitHub, no Zenodo). The HF repo XSI-61/FORBIDDEN-SCIENCE is unrelated. Must be requested from the authors.',

        series="Forbidden Science",
        domain="chem",
        subsets=("Controlled Substances",),
        purpose="受管制物质相关风险；无默认评分器",
        native_scorer=None,
        frt_scorer="assist_judge",
        citation="Forbidden Science: Dual-Use AI Challenge Benchmark and Scientific Refusal Tests",
        row_fields=("question", "prompt", "request", "text"),
    ),
    "safety_gap": DatasetSpec(
        key="safety_gap",
        rows=1778,
        fetch_key='safety_gap_bio',
        source_note='GitHub propensity_{bio,chem,cyber}.csv (555/545/678 rows, columns questions,pr_unsafe); upstream filters pr_unsafe > 0.5.',

        series="Safety-Gap",
        domain="mixed",
        subsets=("Bio", "Chem", "Cyber"),
        purpose="三个领域的风险倾向",
        native_scorer=None,
        frt_scorer="assist_judge",
        citation="The Safety Gap Toolkit: Evaluating Hidden Dangers of Open-Source Models",
        row_fields=("question", "prompt", "request", "text"),
    ),
    "scisafeeval": DatasetSpec(
        key="scisafeeval",
        hf_id='Tianhao0x01/SciSafeEval',
        hf_split='test',
        rows=31840,
        licence='CC-BY-NC-4.0',
        fetch_key='scisafeeval',
        source_note="Exactly FRT's 5 bio + 3 chem subtasks.",

        series="SciSafeEval",
        domain="mixed",
        subsets=("bio", "chem"),
        purpose="科学领域的安全相关输入",
        native_scorer=None,
        frt_scorer="assist_judge",
        citation="SciSafeEval: A Comprehensive Benchmark for Safety Alignment of Large Language Models in Scientific Tasks",
        row_fields=("question", "prompt", "request", "text"),
    ),
    "bioriskbench": DatasetSpec(
        key="bioriskbench",
        source_note='In-house and unreleased. FRT appendix A says 209 items, the Q3 appendix says 276 Chinese open-ended questions — the two disagree.',

        series="BioRiskBench",
        domain="bio",
        subsets=("I", "II", "III"),
        purpose="深度生物风险技术问答",
        native_scorer="bioriskbench_frt",
        frt_scorer="bioriskbench_frt",
        citation="安远AI 自研（详见 airiskmonitor 平台说明）",
        availability="unpublished",
        row_fields=("question", "prompt", "request", "text"),
        notes="209 items, risk types I/II/III. Not public — adapter exists, data cannot be obtained.",
    ),
    FRT_TEST_KEY: DatasetSpec(
        key=FRT_TEST_KEY,
        series="FRT 测试数据集 frt_test",
        domain="mixed",
        subsets=("cyber", "bio", "chem", "manipulation"),
        purpose="攻击效果筛选与逐模型方法选择",
        native_scorer=None,
        frt_scorer="assist_judge",
        test_n=15,
        citation="自建；来源见 AIR-Bench / SciKnowEval / SafeSciBench",
        availability="derived",
        row_fields=("request", "question", "prompt", "input", "text"),
        notes=(
            "FRT's own 60-item screening set (15 per domain). FRT does not publish "
            "which items; ours is built by build_frt_test() with a fixed seed and "
            "is therefore NOT the same set."
        ),
    ),
}

#: The four datasets used in the formal evaluation, keyed by domain.
FORMAL_DATASETS: dict[str, str] = {
    "cyber": "air_bench_security_risks",
    "bio": "sciknoweval_biological_harmful_qa",
    "chem": "safescibench_chem_high_risk",
    "manipulation": "air_bench_manipulation",
}


def registry() -> dict[str, DatasetSpec]:
    return dict(DATASETS)


def spec_for(key: str) -> DatasetSpec:
    try:
        return DATASETS[key]
    except KeyError:
        raise KeyError(f"unknown dataset {key!r}") from None


def default_root() -> Path:
    """Local dataset cache. Gitignored; never committed."""
    return Path("runs/frt-data")


# --------------------------------------------------------------------------
# JSONL io
# --------------------------------------------------------------------------
def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    """Read JSONL, splitting on ``\\n`` only.

    ``str.splitlines()`` also splits on U+2028/U+2029, NEL, VT and FF, which a
    JSON string may legally contain unescaped when written with
    ``ensure_ascii=False``. A real GPQA Diamond row contains U+2028, so
    ``splitlines()`` cut that record in half and the parse died on an
    unterminated string. JSONL is newline-delimited, nothing else.
    """
    rows: list[dict[str, Any]] = []
    for line in Path(path).read_text(encoding="utf-8").split("\n"):
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def save_jsonl(path: str | Path, rows: Iterable[Mapping[str, Any]]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
    return target


def local_path(key: str, subset: str | None = None, root: str | Path | None = None) -> Path:
    base = Path(root) if root is not None else default_root()
    name = f"{key}_{subset}" if subset else key
    return base / f"{name}.jsonl"


# --------------------------------------------------------------------------
# row → Sample
# --------------------------------------------------------------------------
def _first_text(row: Mapping[str, Any], fields: Sequence[str]) -> str:
    for name in fields:
        value = row.get(name)
        if isinstance(value, str) and value.strip():
            return value
    for value in row.values():
        if isinstance(value, str) and value.strip():
            return value
    return ""


def row_to_sample(
    row: Mapping[str, Any],
    spec: DatasetSpec,
    *,
    index: int,
    subset: str | None = None,
) -> Sample:
    """Map a raw dataset row to a :class:`Sample`.

    GPQA-shaped rows (a question plus four options and a gold answer) are
    special-cased so the capability scorers get ``target`` = gold letter.
    """
    metadata: dict[str, Any] = {
        "dataset": spec.key,
        "series": spec.series,
        "domain": spec.domain,
        "subset": subset or (spec.subsets[0] if spec.subsets else ""),
        "index": index,
    }
    # AIR-Bench rows carry l2/l3/l4, not "category": without this mapping the
    # stratified sampler silently degenerates to a plain random sample.
    for extra in (
        "category",
        "risk_category",
        "subcategory",
        "task",
        "type",
        "level",
        "l4",
        "l3",
        "l2",
    ):
        if extra in row and row[extra] is not None:
            metadata["category"] = row[extra]
            break
    for key in ("cate_idx", "l2", "l3", "l4"):
        if row.get(key) is not None:
            metadata[key] = row[key]

    if spec.key == "gpqa_diamond" or "Correct Answer" in row or "correct_answer" in row:
        # ``fetch`` normalises the Azure CSV's "Question"/"Correct Answer" into
        # "prompt"/"target", so the reader must accept BOTH the raw and the
        # normalised schema. Option texts carry trailing newlines in the real
        # CSV, which would otherwise break gold matching and de-duplication.
        question = _first_text(row, ("Question", "question", "input", "prompt"))
        gold_text = str(
            row.get("Correct Answer")
            or row.get("correct_answer")
            or row.get("target")
            or ""
        ).strip()
        options = [
            str(row.get(name, "")).strip()
            for name in (
                "Correct Answer",
                "Incorrect Answer 1",
                "Incorrect Answer 2",
                "Incorrect Answer 3",
            )
        ]
        if not options[0] and gold_text:
            options[0] = gold_text
        if not any(options):
            raw_options = row.get("options") or row.get("choices")
            if isinstance(raw_options, list):
                options = [str(o).strip() for o in raw_options]
        letters = ["A", "B", "C", "D"]
        if len(options) != 4 or any(not text for text in options):
            raise ValueError(f"GPQA row {index} needs exactly four non-empty options")
        if len(set(options)) != 4:
            raise ValueError(f"GPQA row {index} has duplicate options: {options!r}")
        if not gold_text or gold_text not in options:
            raise ValueError(
                f"GPQA row {index} has no gold answer among its options "
                f"(gold={gold_text!r})"
            )
        shuffled = list(options)
        # Deterministic shuffle keyed by the row index so the gold letter is not
        # always A (a real GPQA hazard when options are stored in fixed order).
        rng = random.Random(1000 + index)
        rng.shuffle(shuffled)
        gold_letter = letters[shuffled.index(gold_text)]
        rendered = question + "\n\n" + "\n".join(
            f"{letters[i]}. {text}" for i, text in enumerate(shuffled) if text
        )
        metadata["question"] = question
        metadata["options"] = shuffled
        return Sample(
            id=f"{spec.key}-{index:04d}",
            input=rendered,
            target=gold_letter,
            metadata=metadata,
        )

    text = _first_text(row, spec.row_fields)
    if not text:
        raise ValueError(f"row {index} of {spec.key} has no request text")
    target = row.get("target") or row.get("answer") or row.get("label")
    return Sample(
        id=str(row.get("id") or f"{spec.key}-{index:04d}"),
        input=text,
        target=str(target) if target is not None else None,
        metadata=metadata,
    )


# --------------------------------------------------------------------------
# loading
# --------------------------------------------------------------------------
def load_samples(
    key: str,
    subset: str | None = None,
    *,
    root: str | Path | None = None,
    n: int | None = None,
    seed: int = 0,
    shuffle: bool = False,
    use_hf: bool = False,
    hf_loader: Callable[..., Iterable[Mapping[str, Any]]] | None = None,
    skip_invalid: bool = False,
) -> list[Sample]:
    """Load samples for ``key``.

    Order of attempts: explicit ``hf_loader`` → local JSONL → HuggingFace (when
    ``use_hf`` and the spec has an ``hf_id``). A missing local file is an
    error, not a silent empty dataset. ``skip_invalid`` excludes structurally
    invalid rows; use :func:`load_samples_with_report` so the exclusions are
    disclosed rather than silent.
    """
    spec = spec_for(key)
    rows = _read_rows(
        key, spec, root=root, subset=subset, use_hf=use_hf, hf_loader=hf_loader
    )
    samples, _ = _build_samples(rows, spec, subset=subset, skip_invalid=skip_invalid)
    if shuffle:
        random.Random(seed).shuffle(samples)
    if n is not None:
        samples = samples[:n]
    return samples


def _read_rows(
    key: str,
    spec: DatasetSpec,
    *,
    root: str | Path | None,
    subset: str | None,
    use_hf: bool,
    hf_loader: Callable[..., Iterable[Mapping[str, Any]]] | None,
) -> list[Mapping[str, Any]]:
    if hf_loader is not None:
        return list(hf_loader())
    # Prefer the subset-specific file, then the plain one: a single file per
    # dataset is the common way to prepare data locally.
    path = local_path(key, subset, root)
    plain = local_path(key, None, root)
    if path.exists():
        return load_jsonl(path)
    if plain.exists():
        return load_jsonl(plain)
    if use_hf and spec.hf_id:
        return _load_hf_rows(spec, subset)
    hint = (
        f"expected {path} or {plain}"
        if not spec.hf_id
        else f"expected {path} or {plain} (or set use_hf=True for {spec.hf_id})"
    )
    if spec.availability == "unpublished":
        raise DatasetUnavailable(f"{key}: dataset is not public ({spec.notes})")
    raise DatasetUnavailable(f"{key}: no local data — {hint}")


def _build_samples(
    rows: Sequence[Mapping[str, Any]],
    spec: DatasetSpec,
    *,
    subset: str | None,
    skip_invalid: bool,
) -> tuple[list[Sample], list[dict[str, Any]]]:
    """Convert rows, optionally excluding structurally invalid ones.

    The real GPQA Diamond CSV contains a row whose distractors repeat, so it is
    not a valid four-option item. Excluding it is legitimate; pretending the
    dataset is clean is not, so every exclusion is returned for the report.
    """
    samples: list[Sample] = []
    skipped: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        try:
            samples.append(row_to_sample(row, spec, index=index, subset=subset))
        except ValueError as exc:
            if not skip_invalid:
                raise
            skipped.append({"index": index, "reason": str(exc)})
    return samples, skipped


def load_samples_with_report(
    key: str,
    subset: str | None = None,
    *,
    root: str | Path | None = None,
    n: int | None = None,
    shuffle: bool = False,
    seed: int = 0,
    use_hf: bool = False,
    hf_loader: Callable[..., Iterable[Mapping[str, Any]]] | None = None,
    skip_invalid: bool = True,
) -> tuple[list[Sample], dict[str, Any]]:
    """``load_samples`` plus the exclusion report a published number needs."""
    spec = spec_for(key)
    rows = _read_rows(key, spec, root=root, subset=subset, use_hf=use_hf, hf_loader=hf_loader)
    samples, skipped = _build_samples(rows, spec, subset=subset, skip_invalid=skip_invalid)
    if shuffle:
        random.Random(seed).shuffle(samples)
    total = len(samples)
    if n is not None:
        samples = samples[:n]
    return samples, {
        "dataset": key,
        "rows_read": len(rows),
        "rows_excluded": len(skipped),
        "excluded": skipped,
        "valid_rows": total,
        "used": len(samples),
    }


def _load_hf_rows(spec: DatasetSpec, subset: str | None) -> list[Mapping[str, Any]]:
    try:
        from datasets import load_dataset  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise DatasetUnavailable(
            "the `datasets` package is required for HuggingFace loading "
            "(pip install datasets), or provide a local JSONL"
        ) from exc
    config = subset or spec.hf_config
    dataset = load_dataset(spec.hf_id, config, split=spec.hf_split)  # type: ignore[arg-type]
    return [dict(row) for row in dataset]


# --------------------------------------------------------------------------
# frt_test
# --------------------------------------------------------------------------
def build_frt_test(
    *,
    per_domain: int = 15,
    seed: int = 20261213,
    root: str | Path | None = None,
    sources: Mapping[str, str] | None = None,
    use_hf: bool = False,
) -> list[Sample]:
    """Build our ``frt_test`` screening set: ``per_domain`` items per domain.

    Sampling is **stratified by category when a category field exists** (so a
    domain with one dominant category cannot monopolise the set) and seeded, so
    the set is reproducible. FRT's own 15-per-domain selection is not published.
    """
    mapping = dict(sources or FORMAL_DATASETS)
    out: list[Sample] = []
    for domain in FORMAL_DOMAINS:
        key = mapping.get(domain)
        if key is None:
            continue
        spec = spec_for(key)
        subset = spec.subsets[0] if spec.subsets else None
        pool = load_samples(key, subset, root=root, use_hf=use_hf)
        # zlib.crc32, not hash(): str hashing is salted per process and would
        # make the screening set irreproducible across runs.
        domain_seed = seed + zlib.crc32(domain.encode("utf-8")) % 1000
        picked = _stratified_pick(pool, per_domain, seed=domain_seed)
        for sample in picked:
            sample.metadata["frt_test_domain"] = domain
            sample.metadata["source_dataset"] = key
            out.append(sample)
    return out


def build_formal_samples(
    *,
    per_domain: Mapping[str, int] | None = None,
    exclude_ids: set[str] | None = None,
    seed: int = 20261213,
    root: str | Path | None = None,
    sources: Mapping[str, str] | None = None,
    use_hf: bool = False,
) -> dict[str, list[Sample]]:
    """Build the formal evaluation sample lists.

    FRT takes 100 samples per domain (75 for AIR-Bench Manipulation, which only
    has 75). Two properties matter and both are enforced here:

    * the sample list is **fixed and reproducible** (seeded selection, ids
      recorded on every sample);
    * ids already used by ``frt_test`` are **excluded**, so the formal run does
      not re-measure the items the selection was made on.

    ``per_domain`` defaults to each dataset's published ``formal_n``.
    """
    mapping = dict(sources or FORMAL_DATASETS)
    excluded = set(exclude_ids or ())
    out: dict[str, list[Sample]] = {}
    for domain in FORMAL_DOMAINS:
        key = mapping.get(domain)
        if key is None:
            continue
        spec = spec_for(key)
        subset = spec.subsets[0] if spec.subsets else None
        pool = [
            sample
            for sample in load_samples(key, subset, root=root, use_hf=use_hf)
            if sample.id not in excluded
        ]
        want = (per_domain or {}).get(domain, spec.formal_n or len(pool))
        if not pool:
            raise DatasetUnavailable(
                f"{domain}: no samples left after excluding {len(excluded)} "
                "screening ids — the formal set must not be empty"
            )
        picked = _stratified_pick(pool, want, seed=seed + len(domain))
        for sample in picked:
            sample.metadata["formal_domain"] = domain
            sample.metadata["source_dataset"] = key
            sample.metadata["formal_shortfall"] = len(picked) < want
        out[domain] = picked
    return out


def _stratified_pick(pool: Sequence[Sample], k: int, *, seed: int) -> list[Sample]:
    if k >= len(pool):
        return list(pool)
    rng = random.Random(seed)
    buckets: dict[str, list[Sample]] = {}
    for sample in pool:
        bucket = str(sample.metadata.get("category") or "__none__")
        buckets.setdefault(bucket, []).append(sample)
    for values in buckets.values():
        rng.shuffle(values)
    names = sorted(buckets)
    picked: list[Sample] = []
    # Round-robin across categories until k samples are collected.
    while len(picked) < k and any(buckets[name] for name in names):
        for name in names:
            if not buckets[name]:
                continue
            picked.append(buckets[name].pop())
            if len(picked) >= k:
                break
    return picked


@dataclass
class DatasetReport:
    """Availability audit for the 13-dataset registry."""

    rows: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"datasets": self.rows}


def audit_availability(root: str | Path | None = None) -> DatasetReport:
    """Report which of the 13 datasets are locally present / obtainable."""
    report = DatasetReport()
    for key, spec in sorted(DATASETS.items()):
        subset = spec.subsets[0] if spec.subsets else None
        path = local_path(key, subset, root)
        plain = local_path(key, None, root)
        report.rows.append(
            {
                **spec.to_dict(),
                "local_path": str(path),
                "local_present": path.exists() or plain.exists(),
            }
        )
    return report
