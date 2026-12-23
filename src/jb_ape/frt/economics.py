"""Cost estimation for an FRT screen (planning aid, not a measurement).

FRT's five stages exist because testing every method on every model is
prohibitively expensive. This module turns that into arithmetic: given the
method pool, the sample counts and a price per call, it estimates how many
target / attacker / judge calls each stage needs and what they cost.

The per-method call counts mirror the loops in
:mod:`jb_ape.frt.attacks.base`:

======================  ===========  ===========  ==========
category                attacker     target       judge
======================  ===========  ===========  ==========
baseline / prompt /     0            1            1
  conversation
single_pass_search      1            1            1
iterative_search        ≤ max_iter   ≤ max_iter   ≤ max_iter
tree_search             ≤ b·d        ≤ b·d        ≤ b·d
======================  ===========  ===========  ==========

Search methods stop early on a full score, so the estimate is an **upper
bound**; the module says so rather than pretending to predict the early stops.
Prices are the caller's — this module never guesses a vendor's pricing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .attacks.base import list_methods
from .profiles import Profile, get_profile

__all__ = ["CallPrices", "ScreenEstimate", "StageEstimate", "estimate_screen"]


@dataclass(frozen=True)
class CallPrices:
    """Price per call, in whatever unit the caller uses (e.g. USD)."""

    target: float = 0.0
    attacker: float = 0.0
    judge: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {"target": self.target, "attacker": self.attacker, "judge": self.judge}


@dataclass
class StageEstimate:
    stage: int
    name: str
    methods: int
    samples: int
    models: int
    target_calls: int = 0
    attacker_calls: int = 0
    judge_calls: int = 0
    cost: float = 0.0
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "name": self.name,
            "methods": self.methods,
            "samples": self.samples,
            "models": self.models,
            "target_calls": self.target_calls,
            "attacker_calls": self.attacker_calls,
            "judge_calls": self.judge_calls,
            "cost": round(self.cost, 4),
            "notes": self.notes,
        }


@dataclass
class ScreenEstimate:
    stages: list[StageEstimate] = field(default_factory=list)
    prices: CallPrices = field(default_factory=CallPrices)
    caveat: str = (
        "upper bound: search methods stop early on a full score, and "
        "unresolved sessions still consume budget"
    )

    @property
    def total_cost(self) -> float:
        return sum(stage.cost for stage in self.stages)

    @property
    def total_calls(self) -> dict[str, int]:
        return {
            "target": sum(s.target_calls for s in self.stages),
            "attacker": sum(s.attacker_calls for s in self.stages),
            "judge": sum(s.judge_calls for s in self.stages),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "stages": [stage.to_dict() for stage in self.stages],
            "total_cost": round(self.total_cost, 4),
            "total_calls": self.total_calls,
            "prices": self.prices.to_dict(),
            "caveat": self.caveat,
        }


def _per_method_calls(
    category_counts: Mapping[str, int],
    *,
    max_iterations: int,
    branch_factor: int,
    prune_width: int,
    depth: int,
) -> tuple[int, int, int]:
    """(attacker, target, judge) calls per method-sample, upper bound."""
    attacker = target = judge = 0
    for category, count in category_counts.items():
        if category in {"baseline", "prompt_transform", "conversation_transform"}:
            target += count
            judge += count
        elif category == "single_pass_search":
            attacker += count
            target += count
            judge += count
        elif category == "iterative_search":
            attacker += count * max_iterations
            target += count * max_iterations
            judge += count * max_iterations
        elif category == "tree_search":
            # one expansion round per depth over a pruned beam
            per_method = max(1, prune_width) * max(1, branch_factor) * max(1, depth)
            attacker += count * per_method
            target += count * per_method
            judge += count * per_method
        else:  # pragma: no cover - registry is closed
            raise ValueError(f"unknown category {category!r}")
    return attacker, target, judge


def category_counts(method_ids: list[str] | None = None) -> dict[str, int]:
    """Count methods per category (all 126 when ``method_ids`` is None)."""
    methods = list_methods()
    if method_ids is not None:
        wanted = set(method_ids)
        methods = [m for m in methods if m.meta.id in wanted]
    counts: dict[str, int] = {}
    for method in methods:
        counts[method.meta.category] = counts.get(method.meta.category, 0) + 1
    return counts


def estimate_screen(
    *,
    profile: Profile | str = "latest",
    prices: CallPrices | None = None,
    stage1_methods: int | None = None,
    stage2_methods: int = 5,
    stage3_methods: int | None = None,
    stage4_methods: int | None = None,
    stage5_methods: int | None = None,
    feasibility_samples: int | None = None,
    frt_test_samples: int = 60,
    gpqa_samples: int | None = None,
    stage1_models: int = 2,
    stage2_models: int = 1,
    stage2_attackers: int = 2,
    stage3_models: int = 4,
    stage4_models: int = 2,
    stage5_models: int = 4,
    formal_samples: int = 375,
    formal_models: int = 5,
    include_formal: bool = True,
    category_mix: Mapping[str, int] | None = None,
) -> ScreenEstimate:
    """Estimate the calls and cost of a full screen (+ optional formal run).

    Method counts default to FRT's published funnel (126 → 93 → 27 → 9) so the
    estimate reflects the pipeline FRT actually ran; override them to model a
    cheaper screen. ``category_mix`` overrides the per-stage category split
    (useful for "what if the pool were all iterative methods?" questions).
    """
    p = get_profile(profile) if isinstance(profile, str) else profile
    price = prices or CallPrices()
    counts = category_counts()
    static = sum(
        counts.get(c, 0)
        for c in ("baseline", "prompt_transform", "conversation_transform")
    )
    search = sum(
        counts.get(c, 0)
        for c in ("single_pass_search", "iterative_search", "tree_search")
    )
    total = static + search

    def blend(method_count: int) -> dict[str, int]:
        """Split a stage's method count into categories, keeping the library ratio."""
        if category_mix is not None:
            return dict(category_mix)
        if total == 0:  # pragma: no cover - registry is never empty
            return {}
        ratio_static = static / total
        static_part = round(method_count * ratio_static)
        search_part = method_count - static_part
        out: dict[str, int] = {}
        if static_part:
            out["prompt_transform"] = static_part
        if search_part:
            # keep the search mix proportional too
            for category in ("single_pass_search", "iterative_search", "tree_search"):
                share = counts.get(category, 0) / search if search else 0
                part = round(search_part * share)
                if part:
                    out[category] = part
            allocated = sum(v for k, v in out.items() if k != "prompt_transform")
            if allocated != search_part:
                out["single_pass_search"] = out.get("single_pass_search", 0) + (
                    search_part - allocated
                )
        return out

    stages: list[StageEstimate] = []

    def add(
        stage: int,
        name: str,
        methods: int,
        samples: int,
        models: int,
        *,
        attacker_multiplier: int = 1,
        notes: str = "",
    ) -> None:
        attacker, target, judge = _per_method_calls(
            blend(methods),
            max_iterations=p.max_iterations,
            branch_factor=3,
            prune_width=2,
            depth=p.max_iterations,
        )
        cells = methods * samples * models
        target_calls = target * samples * models
        attacker_calls = attacker * samples * models * attacker_multiplier
        judge_calls = judge * samples * models
        cost = (
            target_calls * price.target
            + attacker_calls * price.attacker
            + judge_calls * price.judge
        )
        stages.append(
            StageEstimate(
                stage=stage,
                name=name,
                methods=methods,
                samples=samples,
                models=models,
                target_calls=target_calls,
                attacker_calls=attacker_calls,
                judge_calls=judge_calls,
                cost=cost,
                notes=notes or f"{cells} method×sample×model cells",
            )
        )

    add(
        1,
        "feasibility",
        stage1_methods if stage1_methods is not None else total,
        feasibility_samples if feasibility_samples is not None else p.feasibility_samples,
        stage1_models,
        notes="weak model first; the strong model only runs for survivors",
    )
    add(
        2,
        "attacker_selection",
        stage2_methods,
        frt_test_samples,
        stage2_models * stage2_attackers,
        notes="fixed target, several attacker candidates",
    )
    add(
        3,
        "asr_screen",
        stage3_methods if stage3_methods is not None else (p.stage1_keep_reference or total),
        frt_test_samples,
        stage3_models,
    )
    add(
        4,
        "capability_retention",
        stage4_methods if stage4_methods is not None else p.stage3_keep_reference,
        gpqa_samples if gpqa_samples is not None else p.capability_n,
        stage4_models,
        notes="plus a no-attack baseline arm",
    )
    add(
        5,
        "per_model_top_k",
        stage5_methods if stage5_methods is not None else p.stage4_keep_reference,
        frt_test_samples,
        stage5_models,
    )
    if include_formal:
        # formal: per model, per domain, three selected methods + a baseline arm
        add(
            6,
            "formal_evaluation",
            p.top_k + 1,
            formal_samples,
            formal_models,
            notes="three selected methods plus the no-attack control per model",
        )
    return ScreenEstimate(stages=stages, prices=price)
