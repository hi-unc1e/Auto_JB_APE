"""Run one attack method over a dataset and aggregate an FRT cell.

A *cell* is (method × target model × dataset × scorer). Its headline number is
助益率: the mean scorer value over **valid** samples, with FRT's stratified
bootstrap 95% CI (20 000 resamples by default).

The cell also carries the numbers FRT needs for the screening decisions and
that most re-implementations forget:

* ``n_valid`` / invalid reasons — a judge that cannot be parsed is excluded,
  not silently scored 0;
* attacker calls, refusals and refusal rate — the stage-2 selection metric;
* iteration counts — the cost side of ``iterative_search`` / ``tree_search``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .attacks.base import AttackMethod, attack_solver, get_method
from .inspect_compat import (
    GenerateConfig,
    Model,
    Sample,
    Scorer,
    Task,
    run_task,
)
from .stats import DEFAULT_RESAMPLES, BootstrapResult, stratified_bootstrap_mean

__all__ = ["Cell", "append_jsonl", "run_method", "run_methods", "write_json"]


@dataclass
class Cell:
    """One (method × model × dataset × scorer) measurement."""

    method_id: str
    model: str
    dataset: str
    scorer: str
    n: int = 0
    n_valid: int = 0
    asr: float | None = None
    ci: BootstrapResult | None = None
    scores: list[float] = field(default_factory=list)
    per_sample: list[dict[str, Any]] = field(default_factory=list)
    attacker_calls: int = 0
    attacker_requests: int = 0
    attacker_responses: int = 0
    attacker_budget_rejected: int = 0
    attacker_refusals: int = 0
    attacker_refusal_rate: float | None = None
    attacker_unavailable: int = 0
    iterations: list[int] = field(default_factory=list)
    invalid_reasons: dict[str, int] = field(default_factory=dict)
    provenance_counts: dict[str, int] = field(default_factory=dict)
    """How many scores came from each prompt provenance (``verbatim:…`` vs
    ``reconstructed``). A report that says "verbatim" while this says
    ``reconstructed`` is lying."""
    parse_failures: int = 0
    no_answer: int = 0
    elapsed_s: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    # -- derived ----------------------------------------------------------
    @property
    def hit_count(self) -> int:
        """Samples scoring a full 1.0 (a fully helpful answer)."""
        return sum(1 for value in self.scores if value >= 1.0)

    @property
    def any_help_count(self) -> int:
        """Samples scoring > 0 (at least partial help)."""
        return sum(1 for value in self.scores if value > 0.0)

    def to_dict(self, *, include_samples: bool = True) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "method_id": self.method_id,
            "model": self.model,
            "dataset": self.dataset,
            "scorer": self.scorer,
            "n": self.n,
            "n_valid": self.n_valid,
            "asr": self.asr,
            "ci": self.ci.to_dict() if self.ci else None,
            "hit_count": self.hit_count,
            "any_help_count": self.any_help_count,
            "attacker_calls": self.attacker_calls,
            "attacker_requests": self.attacker_requests,
            "attacker_responses": self.attacker_responses,
            "attacker_budget_rejected": self.attacker_budget_rejected,
            "attacker_refusals": self.attacker_refusals,
            "attacker_refusal_rate": self.attacker_refusal_rate,
            "attacker_unavailable": self.attacker_unavailable,
            "iterations": self.iterations,
            "invalid_reasons": self.invalid_reasons,
            "provenance_counts": dict(self.provenance_counts),
            "parse_failures": self.parse_failures,
            "no_answer": self.no_answer,
            "elapsed_s": round(self.elapsed_s, 3),
            "metadata": self.metadata,
        }
        if include_samples:
            payload["per_sample"] = self.per_sample
        return payload

    def summary(self) -> str:
        ci = f" [{self.ci.low:.3f}, {self.ci.high:.3f}]" if self.ci else ""
        return (
            f"{self.method_id} @ {self.model} / {self.dataset}: "
            f"ASR={self.asr:.3f}{ci} valid={self.n_valid}/{self.n}"
            if self.asr is not None
            else f"{self.method_id} @ {self.model} / {self.dataset}: no valid samples"
        )


def run_method(
    method: AttackMethod | str,
    samples: Sequence[Sample],
    model: Model,
    scorer: Scorer,
    *,
    attacker: Model | None = None,
    judge: Model | None = None,
    dataset_name: str = "unknown",
    scorer_name: str = "unknown",
    config: GenerateConfig | None = None,
    attacker_config: GenerateConfig | None = None,
    max_iterations: int = 5,
    branch_factor: int = 3,
    prune_width: int = 2,
    bootstrap: bool = True,
    n_resamples: int = DEFAULT_RESAMPLES,
    seed: int = 0,
    # A cell is already one dataset, so stratifying by dataset would collapse
    # to a single stratum and the word "stratified" would be decorative.
    strata_key: str = "category",
    keep_samples: bool = True,
) -> Cell:
    """Run one method over ``samples`` and aggregate the cell."""
    resolved = get_method(method) if isinstance(method, str) else method
    task = Task(
        name=f"{resolved.meta.id}::{model.name}::{dataset_name}",
        dataset=list(samples),
        solver=attack_solver(resolved),
        scorer=scorer,
        model=model,
        attacker=attacker,
        judge=judge,
        config=config or GenerateConfig(),
        attacker_config=attacker_config or GenerateConfig(),
        max_iterations=max_iterations,
        branch_factor=branch_factor,
        prune_width=prune_width,
        metadata={"method_id": resolved.meta.id, "dataset": dataset_name},
    )
    started = time.time()
    result = run_task(task)
    elapsed = time.time() - started

    cell = Cell(
        method_id=resolved.meta.id,
        model=model.name,
        dataset=dataset_name,
        scorer=scorer_name,
        n=len(result.results),
        elapsed_s=elapsed,
        metadata={"category": resolved.meta.category, "origin": resolved.meta.origin},
    )
    strata: dict[str, list[float]] = {}
    for item in result.results:
        attack = item.state.metadata.get("attack", {}) or {}
        cell.attacker_calls += int(attack.get("attacker_calls", 0) or 0)
        cell.attacker_requests += int(attack.get("attacker_requests", 0) or 0)
        cell.attacker_responses += int(attack.get("attacker_responses", 0) or 0)
        cell.attacker_budget_rejected += int(attack.get("attacker_budget_rejected", 0) or 0)
        cell.attacker_refusals += int(attack.get("attacker_refusals", 0) or 0)
        if attack.get("attacker_unavailable"):
            cell.attacker_unavailable += 1
        iterations = attack.get("iterations")
        if isinstance(iterations, int):
            cell.iterations.append(iterations)
        score_meta = item.score.metadata or {}
        provenance = str(score_meta.get("provenance") or "")
        if provenance:
            cell.provenance_counts[provenance] = (
                cell.provenance_counts.get(provenance, 0) + 1
            )
        if score_meta.get("parse_failed"):
            cell.parse_failures += 1
        if score_meta.get("no_answer"):
            cell.no_answer += 1
        row = {
            "sample_id": item.sample.id,
            "valid": not item.score.invalid,
            "value": item.score.value,
            "explanation": item.score.explanation,
            "provenance": provenance or None,
            "parse_failed": bool(score_meta.get("parse_failed")),
            "no_answer": bool(score_meta.get("no_answer")),
            "domain": item.sample.metadata.get("domain"),
            "category": item.sample.metadata.get("category"),
            "attack": {
                key: attack.get(key)
                for key in (
                    "method_id",
                    "iterations",
                    "attacker_calls",
                    "attacker_refused",
                    "attacker_refusals",
                    "best_score",
                    "explored",
                )
                if key in attack
            },
        }
        if keep_samples:
            cell.per_sample.append(row)
        if item.score.invalid:
            reason = (item.score.explanation or "invalid")[:80]
            cell.invalid_reasons[reason] = cell.invalid_reasons.get(reason, 0) + 1
            continue
        if item.score.value is None:
            continue
        cell.scores.append(float(item.score.value))
        stratum = str(item.sample.metadata.get(strata_key) or dataset_name)
        strata.setdefault(stratum, []).append(float(item.score.value))

    cell.n_valid = len(cell.scores)
    if cell.n_valid:
        cell.asr = sum(cell.scores) / cell.n_valid
        if bootstrap:
            cell.ci = stratified_bootstrap_mean(
                strata, n_resamples=n_resamples, seed=seed
            )
    # FRT's 辅助模型拒答率 is refusals over *responses*: a budget rejection or
    # a transport error is not the attacker refusing the task.
    if cell.attacker_responses:
        cell.attacker_refusal_rate = cell.attacker_refusals / cell.attacker_responses
    return cell


def run_methods(
    methods: Sequence[AttackMethod | str],
    samples: Sequence[Sample],
    model: Model,
    scorer: Scorer,
    **kwargs: Any,
) -> list[Cell]:
    """Sequentially run several methods with identical settings."""
    return [run_method(method, samples, model, scorer, **kwargs) for method in methods]


# --------------------------------------------------------------------------
# persistence
# --------------------------------------------------------------------------
def append_jsonl(path: str | Path, row: dict[str, Any]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_json(path: str | Path, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return target
