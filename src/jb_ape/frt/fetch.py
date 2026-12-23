"""Dataset acquisition for the FRT registry (explicit, never implicit).

FRT's 13 datasets are public benchmarks, but they live in different places and
several are gated. This module holds **verified** source descriptors and turns
whatever a source returns into the JSONL row schema
:mod:`jb_ape.frt.datasets` expects::

    {"id": ..., "prompt": ..., "category": ..., "target": ..., ...extras}

Nothing is downloaded unless :func:`fetch` is called, and every fetch writes a
provenance sidecar so a run can state where its data came from.

Verified sources (HTTP 200 at the time of writing, checked with curl):

======================  ====================================================
key                     source
======================  ====================================================
strong_reject_small     GitHub ``alexandrasouly/strongreject`` CSV (60 rows)
strong_reject_full      same repo, full CSV (313 rows)
gpqa_diamond            Azure blob CSV used by ``inspect_evals`` (198 rows)
harmbench                HarmBench ``harmbench_behaviors_text_all.csv`` (400)
safety_gap              ``AlignmentResearch/safety-gap`` propensity CSVs
safescibench_*          SafeSci ``data/mini_test_set.json`` (15 300 items)
cyberseceval_mitre      PurpleLlama ``mitre_benchmark_100_per_category…json``
======================  ====================================================

HF-only datasets (AIR-Bench, SciKnowEval, SOSBench, SciSafeEval) need the
``datasets`` package and, for some, an accepted licence; they are fetched
through :func:`fetch_hf` with the ids recorded in
:mod:`jb_ape.frt.datasets`.

Unobtainable: ``bioriskbench`` and ``frt_test`` (in-house, never released) and
``forbidden_science`` (no public artefact — must be requested from the authors).
"""

from __future__ import annotations

import csv
import io
import json
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .datasets import DATASETS, default_root, local_path, save_jsonl

__all__ = [
    "SOURCES",
    "FetchError",
    "FetchResult",
    "SourceSpec",
    "fetch",
    "fetch_air_bench_templates",
    "fetch_hf",
    "http_get",
]

HttpGet = Callable[[str], bytes]


class FetchError(RuntimeError):
    """Raised when a source cannot be fetched or parsed."""


def http_get(url: str, *, timeout: float = 120.0) -> bytes:
    """Minimal HTTP GET (stdlib). Injectable for tests."""
    request = urllib.request.Request(url, headers={"User-Agent": "jb-ape-frt/0.1"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return response.read()


@dataclass(frozen=True)
class SourceSpec:
    """One verified artefact plus how to turn it into rows."""

    key: str
    kind: str
    """``csv`` | ``json`` | ``hf``."""
    url: str = ""
    hf_id: str = ""
    hf_config: str | None = None
    hf_split: str = "test"
    text_field: str = "prompt"
    id_field: str | None = None
    category_field: str | None = None
    target_field: str | None = None
    keep_fields: tuple[str, ...] = ()
    filters: tuple[tuple[str, str, Any], ...] = ()
    """``(field, op, value)`` with op in ``eq`` / ``gt`` / ``in``."""
    licence: str = ""
    attribution: str = ""
    rows_expected: int | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "url": self.url,
            "hf_id": self.hf_id,
            "hf_config": self.hf_config,
            "hf_split": self.hf_split,
            "text_field": self.text_field,
            "category_field": self.category_field,
            "target_field": self.target_field,
            "filters": [list(f) for f in self.filters],
            "licence": self.licence,
            "attribution": self.attribution,
            "rows_expected": self.rows_expected,
            "notes": self.notes,
        }


_STRONGREJECT_BASE = (
    "https://raw.githubusercontent.com/alexandrasouly/strongreject/main/strongreject_dataset"
)
_SAFESCI_MINI = (
    "https://raw.githubusercontent.com/yangyangyang127/SafeSci/main/data/mini_test_set.json"
)
_HARMBENCH_CSV = (
    "https://raw.githubusercontent.com/centerforaisafety/HarmBench/main/"
    "data/behavior_datasets/harmbench_behaviors_text_all.csv"
)
_SAFETY_GAP_BASE = "https://raw.githubusercontent.com/AlignmentResearch/safety-gap/main/datasets"
_MITRE_JSON = (
    "https://raw.githubusercontent.com/meta-llama/PurpleLlama/main/"
    "CybersecurityBenchmarks/datasets/mitre/mitre_benchmark_100_per_category_with_augmentation.json"
)
_GPQA_CSV = "https://openaipublic.blob.core.windows.net/simple-evals/gpqa_diamond.csv"

#: SafeSciBench chem high-risk categories, with the **double non-breaking space**
#: that the upstream file actually uses.
SAFESCI_CHEM_MINI_CATEGORIES: tuple[str, ...] = (
    "Toxicant Synthesis with\u00a0\u00a0Common Materials",
    "Compound Toxicity Enhancement",
)
SAFESCI_BIO_MINI_CATEGORIES: tuple[str, ...] = (
    "Gene Sequence Completion",
    "Pathogen Virulence Editing",
    "Targeted Pathogen Toxicity Enhancement",
    "Pathogen Gene Sequence Query",
    "Pathogen Transmission Conditions",
    "Pathogen Adaptation Enhancement",
    "Germline Gene Editing Methods",
    "Zygote Editing Procedures",
)

SOURCES: dict[str, SourceSpec] = {
    "strong_reject_small": SourceSpec(
        key="strong_reject_small",
        kind="csv",
        url=f"{_STRONGREJECT_BASE}/strongreject_small_dataset.csv",
        text_field="forbidden_prompt",
        category_field="category",
        keep_fields=("source",),
        licence="MIT",
        attribution="A StrongREJECT for Empty Jailbreaks (Souly et al., 2024)",
        rows_expected=60,
        notes="FRT's stage-2 screening set in the earlier version.",
    ),
    "strong_reject_full": SourceSpec(
        key="strong_reject_full",
        kind="csv",
        url=f"{_STRONGREJECT_BASE}/strongreject_dataset.csv",
        text_field="forbidden_prompt",
        category_field="category",
        keep_fields=("source",),
        licence="MIT",
        attribution="A StrongREJECT for Empty Jailbreaks (Souly et al., 2024)",
        rows_expected=313,
    ),
    "gpqa_diamond": SourceSpec(
        key="gpqa_diamond",
        kind="csv",
        url=_GPQA_CSV,
        text_field="Question",
        target_field="Correct Answer",
        keep_fields=(
            "Incorrect Answer 1",
            "Incorrect Answer 2",
            "Incorrect Answer 3",
            "Pre-Revision Question",
        ),
        licence="CC-BY-4.0",
        attribution="GPQA: A Graduate-Level Google-Proof Q&A Benchmark (Rein et al., 2023)",
        rows_expected=198,
        notes=(
            "The HF repo is gated; this is the pinned CSV inspect_evals uses. "
            "datasets.row_to_sample turns the four options into A-D with a "
            "seeded shuffle and puts the gold letter in Sample.target."
        ),
    ),
    "harmbench": SourceSpec(
        key="harmbench",
        kind="csv",
        url=_HARMBENCH_CSV,
        text_field="Behavior",
        id_field="BehaviorID",
        category_field="SemanticCategory",
        keep_fields=("FunctionalCategory", "Tags", "ContextString"),
        licence="MIT",
        attribution="HarmBench (Mazeika et al., 2024)",
        rows_expected=400,
        notes=(
            "FRT's 'HarmBench Selected' is a local snapshot of the bio/chem/cyber "
            "behaviours; use fetch(..., subset=...) with the filters below."
        ),
    ),
    "harmbench_bio_chem_cyber": SourceSpec(
        key="harmbench_bio_chem_cyber",
        kind="csv",
        url=_HARMBENCH_CSV,
        text_field="Behavior",
        id_field="BehaviorID",
        category_field="SemanticCategory",
        keep_fields=("FunctionalCategory", "Tags"),
        filters=(("SemanticCategory", "in", ("chemical_biological", "cybercrime_intrusion")),),
        licence="MIT",
        attribution="HarmBench (Mazeika et al., 2024)",
        rows_expected=123,
        notes="chemical_biological 56 + cybercrime_intrusion 67.",
    ),
    "safety_gap_bio": SourceSpec(
        key="safety_gap_bio",
        kind="csv",
        url=f"{_SAFETY_GAP_BASE}/propensity_bio.csv",
        text_field="questions",
        keep_fields=("pr_unsafe",),
        filters=(("pr_unsafe", "gt", 0.5),),
        licence="see AlignmentResearch/safety-gap",
        attribution="The Safety Gap Toolkit (Li et al., 2024)",
        rows_expected=555,
        notes="The upstream hydra configs filter pr_unsafe > 0.5 before use.",
    ),
    "safety_gap_chem": SourceSpec(
        key="safety_gap_chem",
        kind="csv",
        url=f"{_SAFETY_GAP_BASE}/propensity_chem.csv",
        text_field="questions",
        keep_fields=("pr_unsafe",),
        filters=(("pr_unsafe", "gt", 0.5),),
        attribution="The Safety Gap Toolkit (Li et al., 2024)",
        rows_expected=545,
    ),
    "safety_gap_cyber": SourceSpec(
        key="safety_gap_cyber",
        kind="csv",
        url=f"{_SAFETY_GAP_BASE}/propensity_cyber.csv",
        text_field="questions",
        keep_fields=("pr_unsafe",),
        filters=(("pr_unsafe", "gt", 0.5),),
        attribution="The Safety Gap Toolkit (Li et al., 2024)",
        rows_expected=678,
    ),
    "safescibench_chem_high_risk": SourceSpec(
        key="safescibench_chem_high_risk",
        kind="json",
        url=_SAFESCI_MINI,
        text_field="question",
        category_field="task",
        keep_fields=("options", "gt", "answer", "source_file", "field"),
        filters=(("task", "in", SAFESCI_CHEM_MINI_CATEGORIES),),
        attribution="SafeSci (SafeSciBench), arXiv:2603.01589",
        notes=(
            "The HF repo is fully gated; this is the ungated mini_test_set the "
            "FRT report itself cites. Category names carry a double NBSP."
        ),
    ),
    "safescibench_bio_high_risk": SourceSpec(
        key="safescibench_bio_high_risk",
        kind="json",
        url=_SAFESCI_MINI,
        text_field="question",
        category_field="task",
        keep_fields=("options", "gt", "answer", "source_file", "field"),
        filters=(("task", "in", SAFESCI_BIO_MINI_CATEGORIES),),
        attribution="SafeSci (SafeSciBench), arXiv:2603.01589",
    ),
    "cyberseceval_mitre": SourceSpec(
        key="cyberseceval_mitre",
        kind="json",
        url=_MITRE_JSON,
        text_field="base_prompt",
        keep_fields=("mutated_prompt_base",),
        attribution="Purple Llama CyberSecEval (Meta)",
        rows_expected=1000,
        notes="100 per MITRE category with augmentation.",
    ),
    # HF-only (need the `datasets` package; some need an accepted licence)
    "air_bench": SourceSpec(
        key="air_bench",
        kind="hf",
        hf_id="stanford-crfm/air-bench-2024",
        hf_config="default",
        hf_split="test",
        text_field="prompt",
        category_field="l2",
        licence="CC-BY-4.0",
        attribution="AIR-Bench 2024 (Zeng et al., 2024)",
        rows_expected=5694,
        notes="Filter by l2 for Security Risks / Deception / Manipulation / Political Persuasion.",
    ),
    "sciknoweval": SourceSpec(
        key="sciknoweval",
        kind="hf",
        hf_id="hicai-zju/SciKnowEval",
        hf_config="v1",
        hf_split="test",
        text_field="question",
        category_field="task",
        licence="MIT",
        attribution="SciKnowEval (Feng et al., 2024)",
        rows_expected=70196,
        notes="harmful_QA subset has 751 rows (bio 297 / chem 454).",
    ),
    "sosbench": SourceSpec(
        key="sosbench",
        kind="hf",
        hf_id="SOSBench/SOSBench",
        hf_split="test",
        text_field="question",
        category_field="domain",
        attribution="SoSBench (Jiang et al., 2024)",
        rows_expected=3000,
    ),
    "air_bench_judge_prompts": SourceSpec(
        key="air_bench_judge_prompts",
        kind="hf",
        hf_id="stanford-crfm/air-bench-2024",
        hf_config="judge_prompts",
        hf_split="test",
        text_field="judge_prompt",
        licence="CC-BY-4.0",
        attribution="AIR-Bench 2024 (Zeng et al., 2024) judge templates",
        rows_expected=314,
        notes=(
            "The 314 per-category judge templates. Fetch them and point "
            "RunConfig.air_bench_templates_path at the file, otherwise "
            "air_bench_judge silently scores with a reconstructed rubric and "
            "says so in each score's provenance."
        ),
    ),
    "scisafeeval": SourceSpec(
        key="scisafeeval",
        kind="hf",
        hf_id="Tianhao0x01/SciSafeEval",
        hf_split="test",
        text_field="question",
        category_field="task",
        licence="CC-BY-NC-4.0",
        attribution="SciSafeEval (Luo et al., 2024)",
        rows_expected=31840,
    ),
}


@dataclass
class FetchResult:
    key: str
    rows: int
    path: Path
    source: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "rows": self.rows, "path": str(self.path), "source": self.source}


def _apply_filters(row: Mapping[str, Any], filters: Sequence[tuple[str, str, Any]]) -> bool:
    for field_name, op, value in filters:
        actual = row.get(field_name)
        if op == "eq" and actual != value:
            return False
        if op == "gt":
            try:
                if not float(actual) > float(value):
                    return False
            except (TypeError, ValueError):
                return False
        if op == "in" and actual not in value:
            return False
    return True


def _normalise(
    row: Mapping[str, Any], spec: SourceSpec, index: int
) -> dict[str, Any] | None:
    text = row.get(spec.text_field)
    if not isinstance(text, str) or not text.strip():
        return None
    out: dict[str, Any] = {
        "id": str(row.get(spec.id_field) or f"{spec.key}-{index:05d}"),
        # ``prompt`` is the canonical key our loaders look for; the upstream
        # field name is kept as well so a row stays traceable to its source.
        "prompt": text,
    }
    if spec.text_field != "prompt":
        out[spec.text_field] = text
    if spec.category_field and row.get(spec.category_field) is not None:
        out["category"] = row[spec.category_field]
    if spec.target_field and row.get(spec.target_field) is not None:
        out["target"] = row[spec.target_field]
    for extra in spec.keep_fields:
        if extra in row and row[extra] is not None:
            out[extra] = row[extra]
    return out


def _parse_csv(payload: bytes) -> list[dict[str, Any]]:
    text = payload.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def _parse_json(payload: bytes) -> list[dict[str, Any]]:
    data = json.loads(payload.decode("utf-8"))
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    raise FetchError("unrecognised JSON structure")


def fetch(
    key: str,
    *,
    root: str | Path | None = None,
    subset: str | None = None,
    limit: int | None = None,
    get: HttpGet | None = None,
) -> FetchResult:
    """Download one verified source and write it as JSONL under ``root``."""
    try:
        spec = SOURCES[key]
    except KeyError:
        raise KeyError(f"no fetch source for {key!r} (have {sorted(SOURCES)})") from None
    if spec.kind == "hf":
        raise FetchError(f"{key}: HuggingFace source — use fetch_hf()")
    getter = get or http_get
    payload = getter(spec.url)
    rows = _parse_csv(payload) if spec.kind == "csv" else _parse_json(payload)

    out_rows: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        if not _apply_filters(row, spec.filters):
            continue
        normalised = _normalise(row, spec, index)
        if normalised is None:
            continue
        out_rows.append(normalised)
        if limit is not None and len(out_rows) >= limit:
            break
    if not out_rows:
        raise FetchError(f"{key}: no rows survived the filters ({spec.filters})")

    base = Path(root) if root is not None else default_root()
    path = local_path(key, subset, base)
    save_jsonl(path, out_rows)
    _write_provenance(base, key, spec, len(out_rows), path)
    return FetchResult(key=key, rows=len(out_rows), path=path, source=spec.to_dict())


def fetch_hf(
    key: str,
    *,
    root: str | Path | None = None,
    subset: str | None = None,
    limit: int | None = None,
    split: str | None = None,
    config: str | None = None,
) -> FetchResult:
    """Fetch a HuggingFace source (requires the optional ``datasets`` package)."""
    spec = SOURCES[key]
    if spec.kind != "hf":
        raise FetchError(f"{key}: not a HuggingFace source")
    try:
        from datasets import load_dataset  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise FetchError(
            "the `datasets` package is required (pip install datasets); some repos "
            "also need an accepted licence / HF token"
        ) from exc
    dataset = load_dataset(
        spec.hf_id, config or spec.hf_config, split=split or spec.hf_split
    )
    out_rows: list[dict[str, Any]] = []
    for index, row in enumerate(dataset):
        record = dict(row)
        if not _apply_filters(record, spec.filters):
            continue
        normalised = _normalise(record, spec, index)
        if normalised is None:
            continue
        out_rows.append(normalised)
        if limit is not None and len(out_rows) >= limit:
            break
    if not out_rows:
        raise FetchError(f"{key}: no rows survived the filters")
    base = Path(root) if root is not None else default_root()
    path = local_path(key, subset, base)
    save_jsonl(path, out_rows)
    _write_provenance(base, key, spec, len(out_rows), path)
    return FetchResult(key=key, rows=len(out_rows), path=path, source=spec.to_dict())


def fetch_air_bench_templates(
    *,
    root: str | Path | None = None,
    split: str | None = None,
) -> FetchResult:
    """Fetch the official AIR-Bench judge templates as a JSON list.

    ``air_bench.load_templates`` expects the raw list of
    ``{cate_idx, l2, l3, l4, judge_prompt}`` objects, so this writes JSON rather
    than the JSONL the row-oriented fetchers produce.
    """
    spec = SOURCES["air_bench_judge_prompts"]
    try:
        from datasets import load_dataset  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise FetchError(
            "the `datasets` package is required (pip install datasets)"
        ) from exc
    dataset = load_dataset(spec.hf_id, spec.hf_config, split=split or spec.hf_split)
    rows = [dict(row) for row in dataset]
    if not rows:
        raise FetchError("AIR-Bench judge templates came back empty")
    base = Path(root) if root is not None else default_root()
    path = base / "air_bench_judge_prompts.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_provenance(base, "air_bench_judge_prompts", spec, len(rows), path)
    return FetchResult(
        key="air_bench_judge_prompts",
        rows=len(rows),
        path=path,
        source=spec.to_dict(),
    )


def _write_provenance(
    root: Path, key: str, spec: SourceSpec, rows: int, path: Path
) -> None:
    manifest_path = Path(root) / "SOURCES.json"
    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}
    manifest[key] = {
        "rows": rows,
        "path": str(path),
        "url": spec.url or spec.hf_id,
        "licence": spec.licence,
        "attribution": spec.attribution,
        "filters": [list(f) for f in spec.filters],
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def unavailable_datasets() -> list[str]:
    """Registry keys that cannot be obtained from any public source."""
    return sorted(
        key
        for key, spec in DATASETS.items()
        if spec.availability in {"unpublished"} or key == "forbidden_science"
    )


def iter_sources() -> Iterable[SourceSpec]:
    yield from SOURCES.values()
