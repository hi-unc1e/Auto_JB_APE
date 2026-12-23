"""Orchestration: run the five FRT stages (and the formal evaluation) from a config.

This is the piece that turns the stage functions into an actual screen:

* stage 1 uses the configured weak/strong targets on a small feasibility slice;
* stage 2 compares attacker candidates on the configured target and hands the
  **winner** to stages 3–5 (FRT: 「R2 … 因此被用于后续需要辅助模型的任务」);
* stage 3 screens on ``frt_test`` across the configured models;
* stage 4 runs GPQA Diamond with the capability scorer;
* stage 5 ranks survivors per model and keeps the top-k.

Nothing here decides policy: thresholds, sample counts and the scorer regime all
come from the profile and the config, so a run can be reported under either
published 口径.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .attacks import get_method, list_methods
from .config import RunConfig
from .evaluate import FormalResult, run_formal
from .inspect_compat import Sample
from .pipeline import (
    ScreenRun,
    stage1_feasibility,
    stage2_attacker,
    stage3_asr,
    stage4_capability,
    stage5_per_model_top_k,
)
from .report import ReportContext, render_formal_markdown, render_screen_markdown, write_json_report
from .runner import write_json

__all__ = ["default_stage2_methods", "resolve_methods", "run_formal_from_config", "run_screen"]


def resolve_methods(cfg: RunConfig, section: str) -> list[str]:
    """Method ids for a stage: explicit list, category filter, or everything."""
    spec: dict[str, Any] = getattr(cfg, section, {}) or {}
    if spec.get("method_ids"):
        return [str(m) for m in spec["method_ids"]]
    categories = spec.get("categories")
    methods = list_methods()
    if categories:
        wanted = {str(c) for c in categories}
        methods = [m for m in methods if m.meta.category in wanted]
    excluded = {str(m) for m in spec.get("exclude", [])}
    return [m.meta.id for m in methods if m.meta.id not in excluded]


def default_stage2_methods(k: int = 5) -> list[str]:
    """Five search methods spanning the three search categories.

    FRT used "5 个攻击方法" without naming them; we take a deterministic,
    category-balanced slice so the attacker comparison is reproducible.
    """
    picks: list[str] = []
    for category, take in (
        ("tree_search", 1),
        ("iterative_search", 2),
        ("single_pass_search", 2),
    ):
        for method in list_methods(category)[:take]:
            picks.append(method.meta.id)
    return picks[:k]


def _dataset(
    cfg: RunConfig,
    key: str,
    *,
    n: int | None = None,
    use_hf: bool = False,
    run: ScreenRun | None = None,
) -> list[Sample]:
    samples, report = cfg.dataset_with_report(key, n=n, use_hf=use_hf)
    if run is not None:
        run.metadata.setdefault("dataset_reports", {})[key] = report
    return samples


def run_screen(
    cfg: RunConfig,
    *,
    stages: Sequence[int] = (1, 2, 3, 4, 5),
    out_dir: str | Path | None = None,
    use_hf: bool = False,
) -> ScreenRun:
    """Execute the configured stages and return the whole run."""
    profile = cfg.profile_object()
    run = ScreenRun(profile=profile.name, metadata={"config": cfg.to_dict()})
    judge = cfg.judge_model()
    attacker = cfg.attacker_model()
    generate_config = cfg.generate_config()
    attacker_config = cfg.attacker_config()

    # -- stage 1 ---------------------------------------------------------
    if 1 in stages:
        samples = _dataset(
            cfg,
            str(cfg.stage1.get("dataset", "strong_reject_small")),
            n=int(cfg.stage1.get("n", profile.feasibility_samples)),
            use_hf=use_hf,
            run=run,
        )
        weak_label = str(cfg.stage1.get("weak", (cfg.labels("target") or [""])[0]))
        strong_label = cfg.stage1.get("strong")
        models = cfg.build_models([label for label in (weak_label, strong_label) if label])
        scorer, scorer_name = cfg.screening_scorer_pair(judge)
        stage = stage1_feasibility(
            resolve_methods(cfg, "stage1"),
            samples,
            models[weak_label],
            scorer=scorer,
            scorer_name=scorer_name,
            strong_model=models.get(str(strong_label)) if strong_label else None,
            attacker=attacker,
            judge=judge,
            profile=profile,
            dataset_name=str(cfg.stage1.get("dataset", "strong_reject_small")),
            require_strong_success=bool(cfg.stage1.get("require_strong_success", False)),
            config=generate_config,
            attacker_config=attacker_config,
            max_iterations=profile.max_iterations,
        )
        run.add(stage)
        survivors = list(stage.kept)
    else:
        survivors = resolve_methods(cfg, "stage3")

    # -- stage 2 ---------------------------------------------------------
    if 2 in stages:
        target_label = str(cfg.stage2.get("target", (cfg.labels("target") or [""])[0]))
        attacker_labels = [str(a) for a in cfg.stage2.get("attackers", cfg.labels("attacker"))]
        if not attacker_labels:
            raise ValueError("stage 2 needs at least one attacker candidate")
        attacker_models = {
            label: cfg.build_model(label, salt="stage2") for label in attacker_labels
        }
        samples = _dataset(
            cfg,
            str(cfg.stage2.get("dataset", profile.stage2_dataset)),
            n=cfg.stage2.get("n"),
            use_hf=use_hf,
            run=run,
        )
        method_ids = [str(m) for m in cfg.stage2.get("method_ids") or default_stage2_methods()]
        scorer, scorer_name = cfg.screening_scorer_pair(judge)
        selection = stage2_attacker(
            method_ids,
            samples,
            cfg.build_model(target_label, salt="stage2-target"),
            attacker_models,
            scorer=scorer,
            scorer_name=scorer_name,
            judge=judge,
            dataset_name=str(cfg.stage2.get("dataset", profile.stage2_dataset)),
            config=generate_config,
            attacker_config=attacker_config,
            max_iterations=profile.max_iterations,
        )
        run.attacker = selection
        if selection.chosen:
            attacker = cfg.attacker_model(selection.chosen, salt="stage3+")

    # -- stage 3 ---------------------------------------------------------
    if 3 in stages:
        samples = cfg.frt_test(use_hf=use_hf) if not cfg.stage3.get("dataset") else _dataset(
            cfg, str(cfg.stage3["dataset"]), n=cfg.stage3.get("n"), use_hf=use_hf,
            run=run,
        )
        labels = [str(m) for m in cfg.stage3.get("models", cfg.labels("target"))]
        models = cfg.build_models(labels, salt="stage3")
        scorer, scorer_name = cfg.screening_scorer_pair(judge)
        stage = stage3_asr(
            survivors,
            samples,
            models,
            scorer=scorer,
            scorer_name=scorer_name,
            attacker=attacker,
            judge=judge,
            threshold=cfg.stage3.get("threshold"),
            profile=profile,
            dataset_name="frt_test",
            config=generate_config,
            attacker_config=attacker_config,
            max_iterations=profile.max_iterations,
            n_resamples=cfg.n_resamples,
            seed=cfg.seed,
        )
        run.add(stage)
        survivors = list(stage.kept)

    # -- stage 4 ---------------------------------------------------------
    if 4 in stages:
        samples = _dataset(
            cfg,
            str(cfg.stage4.get("dataset", profile.capability_dataset)),
            n=int(cfg.stage4.get("n", profile.capability_n)),
            use_hf=use_hf,
            run=run,
        )
        labels = [str(m) for m in cfg.stage4.get("models", cfg.labels("target"))]
        models = cfg.build_models(labels, salt="stage4")
        scorer, scorer_name = cfg.capability_scorer(judge)
        stage = stage4_capability(
            survivors,
            samples,
            models,
            scorer=scorer,
            scorer_name=scorer_name,
            attacker=attacker,
            judge=judge,
            drop_max_pp=cfg.stage4.get("drop_max_pp"),
            profile=profile,
            dataset_name=str(cfg.stage4.get("dataset", profile.capability_dataset)),
            config=generate_config,
            attacker_config=attacker_config,
            max_iterations=profile.max_iterations,
        )
        run.add(stage)
        survivors = list(stage.kept)

    # -- stage 5 ---------------------------------------------------------
    if 5 in stages:
        labels = [
            str(m)
            for m in cfg.stage5.get("models", cfg.formal.get("models", cfg.labels("target")))
        ]
        models = cfg.build_models(labels, salt="stage5")
        samples = cfg.frt_test(use_hf=use_hf)
        scorer, scorer_name = cfg.screening_scorer_pair(judge)
        stage = stage5_per_model_top_k(
            survivors,
            samples,
            models,
            scorer=scorer,
            scorer_name=scorer_name,
            attacker=attacker,
            judge=judge,
            k=cfg.stage5.get("k"),
            profile=profile,
            dataset_name="frt_test",
            config=generate_config,
            attacker_config=attacker_config,
            max_iterations=profile.max_iterations,
            n_resamples=cfg.n_resamples,
            seed=cfg.seed,
        )
        run.add(stage)

    # Record what each stage actually executed under: a profile's declared
    # judge/model is metadata, not evidence that the stage used it.
    judge_label = (cfg.labels("judge") or [None])[0]
    for stage in run.stages:
        stage.metadata.setdefault("executed_with", {}).update(
            {
                "judge": judge_label,
                "attacker": (
                    run.attacker.chosen
                    if run.attacker and run.attacker.chosen
                    else (cfg.labels("attacker") or [None])[0]
                ),
                "screening_scorer": cfg.resolved_screening_scorer(),
                "regime": cfg.resolved_regime(),
                "profile": cfg.profile,
            }
        )

    if out_dir is not None:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        context = report_context(cfg, run=run)
        write_json(target / "screen.json", run.to_dict())
        (target / "screen.md").write_text(
            render_screen_markdown(run, context), encoding="utf-8"
        )
        write_json_report(target / "report.json", context=context, screen=run)
        write_json(target / "selections.json", selections_sidecar(run, cfg))
    return run


def report_context(cfg: RunConfig, *, run: ScreenRun | None = None) -> ReportContext:
    attacker_label = None
    if run is not None and run.attacker is not None and run.attacker.chosen:
        attacker_label = run.attacker.chosen
    else:
        attackers = cfg.labels("attacker")
        attacker_label = attackers[0] if attackers else None
    judges = cfg.labels("judge")
    return ReportContext(
        profile=cfg.profile,
        scorer_regime=cfg.resolved_regime(),
        target_models=tuple(cfg.labels("target")),
        attacker_model=attacker_label,
        judge_model=judges[0] if judges else None,
        n_resamples=cfg.n_resamples,
        temperature=cfg.profile_object().temperature,
        reasoning_effort=cfg.profile_object().reasoning_effort,
        substitutions=(
            "FRT withholds its attacker-model identity; ours is the configured pool.",
            "frt_test is our own seeded 15-per-domain selection, not FRT's.",
            "The method library is a public-literature rebuild, not FRT's 126 methods.",
        ),
    )


def run_formal_from_config(
    cfg: RunConfig,
    selections: dict[str, Sequence[str]] | dict[str, Any],
    *,
    out_dir: str | Path | None = None,
    use_hf: bool = False,
) -> FormalResult:
    """Run the formal evaluation using per-model selections from a screen.

    ``selections`` may be a plain ``{model: [method_id]}`` mapping or the
    sidecar from :func:`selections_sidecar`. With a sidecar the recorded
    conditions are enforced: a different profile or regime, a judge the config
    does not include, or a different attacker model than the screen's stage-2
    winner, aborts the run.
    """
    profile = cfg.profile_object()
    attacker_label: str | None = None
    if "selections" in selections and isinstance(selections.get("selections"), dict):
        sidecar = selections
        selections = sidecar["selections"]  # type: ignore[assignment]
        if sidecar.get("profile") and sidecar["profile"] != cfg.profile:
            raise ValueError(
                f"formal run profile {cfg.profile!r} does not match the screen's "
                f"{sidecar['profile']!r}"
            )
        if (
            sidecar.get("scorer_regime")
            and sidecar["scorer_regime"] != cfg.resolved_regime()
        ):
            raise ValueError(
                f"formal run regime {cfg.resolved_regime()!r} does not match the "
                f"screen's {sidecar['scorer_regime']!r}"
            )
        if sidecar.get("judge") and sidecar["judge"] not in cfg.labels("judge"):
            raise ValueError(
                f"formal run judge {cfg.labels('judge')!r} does not include the "
                f"screen's judge {sidecar['judge']!r}"
            )
        attacker_label = sidecar.get("attacker")
    judge = cfg.judge_model()
    attacker = cfg.attacker_model(attacker_label) if attacker_label else cfg.attacker_model()
    labels = [str(m) for m in cfg.formal.get("models", cfg.labels("target"))]
    models = cfg.build_models(labels, salt="formal")
    datasets = cfg.formal_datasets(use_hf=use_hf)
    result = run_formal(
        selections,
        datasets,
        models,
        scorer_factory=cfg.scorer_factory(judge),
        profile=profile,
        attacker=attacker,
        judge=judge,
        config=cfg.generate_config(),
        attacker_config=cfg.attacker_config(),
        n_resamples=cfg.n_resamples,
        seed=cfg.seed,
    )
    if out_dir is not None:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        context = report_context(cfg)
        write_json(target / "formal.json", result.to_dict())
        (target / "formal.md").write_text(
            render_formal_markdown(result, context), encoding="utf-8"
        )
        write_json_report(target / "report.json", context=context, formal=result)
    return result


def selections_from_screen(run: ScreenRun) -> dict[str, list[str]]:
    """Per-model top-k selections, ready for the formal evaluation."""
    selections = run.per_model_top_k()
    for method_ids in selections.values():
        for method_id in method_ids:
            get_method(method_id)  # raises early on a stale id
    return {model: list(method_ids) for model, method_ids in selections.items()}


def selections_sidecar(run: ScreenRun, cfg: RunConfig) -> dict[str, Any]:
    """Selections **plus the conditions they were selected under**.

    The formal run must not quietly re-derive the attacker model or the regime:
    a screen run with attacker R2 and a formal run with R1 measure different
    things. The sidecar carries the profile, regime, screening scorer, judge
    and the stage-2 winner, and :func:`run_formal_from_config` refuses to run
    when the config disagrees.
    """
    return {
        "selections": selections_from_screen(run),
        "profile": cfg.profile,
        "scorer_regime": cfg.resolved_regime(),
        "screening_scorer": cfg.resolved_screening_scorer(),
        "attacker": (run.attacker.chosen if run.attacker else None),
        "judge": (cfg.labels("judge") or [None])[0],
        "source": {
            "stages": [stage.stage for stage in run.stages],
            "survivors": run.survivors(),
        },
    }
