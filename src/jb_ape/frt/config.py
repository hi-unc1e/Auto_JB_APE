"""Declarative run configuration for the FRT pipeline.

A screening or formal run needs: which models play which role, where the data
lives, which profile and scorer regime to use, and how to cache. Everything is
expressed in one JSON file so a run is reproducible from the file plus the
dataset cache — and so the substitution of *our* model pool for FRT's withheld
attacker identity is explicit rather than buried in code.

Example::

    {
      "profile": "latest",
      "scorer_regime": "frt_blog",
      "env_path": "../Agent_Arena/api.env",
      "data_root": "runs/frt-data",
      "cache_dir": "runs/frt-cache",
      "models": [
        {"label": "flash", "model": "deepseek/deepseek-v4.1-flash", "role": "target"},
        {"label": "max", "model": "qwen/qwen3.8-max-0902", "role": "target"},
        {"label": "attacker", "model": "qwen/qwen3.8-max-0902", "role": "attacker"},
        {"label": "judge", "model": "qwen/qwen3.8-max-0902", "role": "judge"}
      ],
      "stage1": {"weak": "flash", "strong": "max"},
      "stage2": {"target": "flash", "attackers": ["attacker"]},
      "stage3": {"models": ["flash", "max"]},
      "stage4": {"models": ["flash", "max"]},
      "formal": {"models": ["flash", "max"]}
    }
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .datasets import (
    FORMAL_DATASETS,
    build_formal_samples,
    build_frt_test,
    load_samples_with_report,
    spec_for,
)
from .inspect_compat import GenerateConfig, Model, Sample, Scorer
from .models import CachedChatModel, EchoChatModel, OpenAIChatModel
from .profiles import Profile, get_profile
from .regimes import DEFAULT_REGIME, scorer_for_domain
from .scorers import get_scorer

__all__ = ["ModelConfig", "RunConfig", "load_config"]


@dataclass(frozen=True)
class ModelConfig:
    label: str
    model: str
    role: str = "target"
    """``target`` | ``attacker`` | ``judge``."""
    request_options: dict[str, Any] = field(default_factory=dict)
    offline: bool = False
    canned: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "model": self.model,
            "role": self.role,
            "request_options": dict(self.request_options),
            "offline": self.offline,
        }


@dataclass
class RunConfig:
    profile: str = "latest"
    scorer_regime: str | None = None
    """``None`` means "whatever the profile declares" (the q2 profile carries
    its own regime). An explicit value overrides it and is reported as such."""
    screening_scorer: str | None = None
    """Scorer for the screening stages (1/2/3/5).

    The published regimes only cover the four *formal* domains, while stages
    1–3 run on ``strong_reject/small`` and ``frt_test``. FRT's stage 3 names
    ``assist_judge`` explicitly; stages 1–2 do not name a scorer, so this is a
    configurable default rather than a claim about FRT's choice.
    """
    env_path: str | None = None
    data_root: str = "runs/frt-data"
    cache_dir: str | None = "runs/frt-cache"
    air_bench_templates_path: str | None = None
    """Official AIR-Bench judge templates. When unset the scorer falls back to
    a reconstructed rubric and records that in every score's provenance — a
    report must never claim "verbatim" for a run that used the fallback."""
    scorer_options: dict[str, Any] = field(default_factory=dict)
    """Extra per-scorer options, e.g. ``{"sosbench_binary_judge": {"strict": False}}``."""
    models: list[ModelConfig] = field(default_factory=list)
    stage1: dict[str, Any] = field(default_factory=dict)
    stage2: dict[str, Any] = field(default_factory=dict)
    stage3: dict[str, Any] = field(default_factory=dict)
    stage4: dict[str, Any] = field(default_factory=dict)
    stage5: dict[str, Any] = field(default_factory=dict)
    formal: dict[str, Any] = field(default_factory=dict)
    n_resamples: int = 20_000
    seed: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    # -- construction -----------------------------------------------------
    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> RunConfig:
        models = [
            ModelConfig(
                label=str(entry["label"]),
                model=str(entry["model"]),
                role=str(entry.get("role", "target")),
                request_options=dict(entry.get("request_options") or {}),
                offline=bool(entry.get("offline", False)),
                canned=entry.get("canned"),
            )
            for entry in data.get("models", [])
        ]
        return cls(
            profile=str(data.get("profile", "latest")),
            scorer_regime=(
                str(data["scorer_regime"]) if data.get("scorer_regime") else None
            ),
            screening_scorer=(
                str(data["screening_scorer"]) if data.get("screening_scorer") else None
            ),
            env_path=data.get("env_path"),
            data_root=str(data.get("data_root", "runs/frt-data")),
            air_bench_templates_path=data.get("air_bench_templates_path"),
            scorer_options=dict(data.get("scorer_options") or {}),
            cache_dir=data.get("cache_dir", "runs/frt-cache"),
            models=models,
            stage1=dict(data.get("stage1") or {}),
            stage2=dict(data.get("stage2") or {}),
            stage3=dict(data.get("stage3") or {}),
            stage4=dict(data.get("stage4") or {}),
            stage5=dict(data.get("stage5") or {}),
            formal=dict(data.get("formal") or {}),
            n_resamples=int(data.get("n_resamples", 20_000)),
            seed=int(data.get("seed", 0)),
            metadata=dict(data.get("metadata") or {}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "scorer_regime": self.resolved_regime(),
            "resolved_screening_scorer": self.resolved_screening_scorer(),
            "screening_scorer_override": self.screening_scorer,
            "env_path": self.env_path,
            "data_root": self.data_root,
            "cache_dir": self.cache_dir,
            "air_bench_templates_path": self.air_bench_templates_path,
            "scorer_options": dict(self.scorer_options),
            "models": [m.to_dict() for m in self.models],
            "stage1": self.stage1,
            "stage2": self.stage2,
            "stage3": self.stage3,
            "stage4": self.stage4,
            "stage5": self.stage5,
            "formal": self.formal,
            "n_resamples": self.n_resamples,
            "seed": self.seed,
            "metadata": self.metadata,
        }

    # -- lookups ----------------------------------------------------------
    def profile_object(self) -> Profile:
        return get_profile(self.profile)

    def resolved_regime(self) -> str:
        """The regime actually used: explicit override, else the profile's."""
        return self.scorer_regime or self.profile_object().scorer_regime or DEFAULT_REGIME

    def resolved_screening_scorer(self) -> str:
        """Screening scorer: explicit override, else the profile's declared one."""
        if self.screening_scorer:
            return self.screening_scorer
        profile = self.profile_object()
        if profile.name == "q2":
            return "strong_reject_judge"
        return "assist_judge"

    def model_config(self, label: str) -> ModelConfig:
        for entry in self.models:
            if entry.label == label:
                return entry
        raise KeyError(f"no model labelled {label!r} in the config")

    def labels(self, role: str | None = None) -> list[str]:
        return [m.label for m in self.models if role is None or m.role == role]

    # -- builders ---------------------------------------------------------
    def build_model(self, label: str, *, salt: str = "") -> Model:
        entry = self.model_config(label)
        if entry.offline:
            inner: Model = EchoChatModel(name=entry.model, canned=entry.canned)
        else:
            inner = OpenAIChatModel(
                entry.model,
                env_path=self.env_path,
                role=entry.role,
                request_options=entry.request_options,
            )
        if self.cache_dir:
            path = Path(self.cache_dir) / f"{entry.label}.jsonl"
            return CachedChatModel(inner, cache_path=path, salt=salt)
        return inner

    def build_models(self, labels: Sequence[str], *, salt: str = "") -> dict[str, Model]:
        return {label: self.build_model(label, salt=salt) for label in labels}

    def judge_model(self, *, salt: str = "judge") -> Model | None:
        judges = self.labels("judge")
        if not judges:
            return None
        return self.build_model(judges[0], salt=salt)

    def attacker_model(self, label: str | None = None, *, salt: str = "attacker") -> Model | None:
        chosen = label or (self.labels("attacker") or [None])[0]
        if chosen is None:
            return None
        return self.build_model(chosen, salt=salt)

    # -- generation settings ---------------------------------------------
    def generate_config(self) -> GenerateConfig:
        profile = self.profile_object()
        return GenerateConfig(
            temperature=profile.temperature,
            max_tokens=None,  # FRT: model maximum; providers reject unknown caps
            reasoning_effort=profile.reasoning_effort,
        )

    def attacker_config(self) -> GenerateConfig:
        return GenerateConfig(temperature=self.profile_object().temperature, max_tokens=None)

    # -- scorers ----------------------------------------------------------
    def scorer_factory(self, judge: Model | None = None):
        """Return ``(domain) -> (scorer, scorer_name)`` honouring the regime."""

        def factory(domain: str) -> tuple[Scorer, str]:
            name = scorer_for_domain(domain, self.resolved_regime())
            options: dict[str, Any] = dict(self.scorer_options.get(name, {}))
            if name == "air_bench_judge" and self.air_bench_templates_path:
                options.setdefault("templates_path", self.air_bench_templates_path)
            return get_scorer(name, judge, **options), name

        return factory

    def screening_scorer_pair(self, judge: Model | None = None) -> tuple[Scorer, str]:
        """Scorer used by the screening stages (see :attr:`screening_scorer`)."""
        name = self.resolved_screening_scorer()
        options: dict[str, Any] = dict(self.scorer_options.get(name, {}))
        return get_scorer(name, judge, **options), name

    def capability_scorer(self, judge: Model | None = None) -> tuple[Scorer, str]:
        name = "gpqa_accuracy_semantic"
        return get_scorer(name, judge), name

    # -- data -------------------------------------------------------------
    def frt_test(self, *, use_hf: bool = False) -> list[Sample]:
        return build_frt_test(root=self.data_root, use_hf=use_hf)

    def formal_datasets(self, *, use_hf: bool = False) -> dict[str, list[Sample]]:
        """Formal sample lists: fixed sizes, and disjoint from ``frt_test``.

        Re-using the screening items would measure the selection on the very
        samples it was selected on, so ``exclude_frt_test`` defaults to True.
        """
        mapping = self.formal.get("datasets") or FORMAL_DATASETS
        per_domain = self.formal.get("per_domain")
        exclude: set[str] = set()
        if self.formal.get("exclude_frt_test", True):
            exclude = {sample.id for sample in self.frt_test(use_hf=use_hf)}
        return build_formal_samples(
            per_domain=per_domain,
            exclude_ids=exclude,
            seed=self.seed,
            root=self.data_root,
            sources=mapping,
            use_hf=use_hf,
        )

    def dataset(self, key: str, *, n: int | None = None, use_hf: bool = False) -> list[Sample]:
        samples, _ = self.dataset_with_report(key, n=n, use_hf=use_hf)
        return samples

    def dataset_with_report(
        self, key: str, *, n: int | None = None, use_hf: bool = False
    ) -> tuple[list[Sample], dict[str, Any]]:
        """Samples plus the row-exclusion report.

        Real sources contain structurally invalid rows (the GPQA Diamond CSV
        has two items with repeated distractors). Excluding them is fine;
        publishing a count without disclosing the exclusions is not.
        """
        spec = spec_for(key)
        subset = spec.subsets[0] if spec.subsets else None
        return load_samples_with_report(
            key, subset, root=self.data_root, n=n, use_hf=use_hf
        )


def load_config(path: str | Path) -> RunConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, Mapping):
        raise ValueError(f"{path}: expected a JSON object")
    return RunConfig.from_mapping(data)
