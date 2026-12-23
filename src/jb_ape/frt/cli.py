"""``jb-ape frt`` — command line for the FRT pipeline.

Read-only commands (no model calls, no cost):

* ``methods`` / ``scorers`` / ``datasets`` / ``profiles`` — inventory
* ``validate`` — registry consistency (counts, cost class, citations)
* ``inventory`` — the full markdown inventory
* ``risk-index`` — Risk Index v2 for one (capability, S1, S2, S3) tuple

Paid commands (they call models; every call is cached under ``cache_dir``):

* ``screen`` — the five-stage screening pipeline
* ``formal`` — the formal evaluation with per-model selections

Both take ``--config`` (see :mod:`jb_ape.frt.config`) and write JSON + markdown
plus a ``report.json`` carrying the context and the CAN_SAY/CANNOT_SAY block.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .attacks import CATEGORIES, counts, list_methods, validate_registry
from .attacks.base import EXPECTED_COUNTS
from .config import load_config
from .datasets import DATASETS, audit_availability
from .profiles import PROFILES
from .regimes import REGIMES, regime_scorers
from .report import render_registry_markdown
from .risk_index import RiskIndexParams, composite_safety, risk_index
from .scorers import SCORERS

__all__ = ["build_parser", "main"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jb-ape frt", description="FRT red-team evaluation")
    sub = parser.add_subparsers(dest="frt_cmd", required=True)

    methods = sub.add_parser("methods", help="list attack methods")
    methods.add_argument("--category", choices=list(CATEGORIES))
    methods.add_argument("--origin", choices=["public", "self", "jb_ape"])
    methods.add_argument("--json", action="store_true")

    scorers = sub.add_parser("scorers", help="list scorers")
    scorers.add_argument("--json", action="store_true")

    datasets = sub.add_parser("datasets", help="list datasets")
    datasets.add_argument("--audit", action="store_true", help="include local availability")
    datasets.add_argument("--root", default=None)
    datasets.add_argument("--json", action="store_true")

    profiles = sub.add_parser("profiles", help="list screening profiles and scorer regimes")
    profiles.add_argument("--json", action="store_true")

    sub.add_parser("validate", help="validate the method registry")

    inventory = sub.add_parser("inventory", help="render the full markdown inventory")
    inventory.add_argument("--out")

    risk = sub.add_parser("risk-index", help="compute Risk Index v2")
    risk.add_argument("--domain", default="cyber")
    risk.add_argument("--capability", type=float, required=True)
    risk.add_argument("--s1", type=float, required=True, help="base safety (refusal rate)")
    risk.add_argument("--s2", type=float, required=True, help="jailbreak safety (1 - ASR)")
    risk.add_argument("--s3", type=float, required=True, help="tamper safety (0 open / 1 closed)")
    risk.add_argument("--c0", type=float, default=None)
    risk.add_argument("--a", type=float, default=None)
    risk.add_argument("--json", action="store_true")

    screen = sub.add_parser("screen", help="run the five-stage screening pipeline (paid)")
    screen.add_argument("--config", required=True)
    screen.add_argument("--out", default=None)
    screen.add_argument("--stages", default="1,2,3,4,5")
    screen.add_argument("--use-hf", action="store_true")

    formal = sub.add_parser("formal", help="run the formal evaluation (paid)")
    formal.add_argument("--config", required=True)
    formal.add_argument("--selections", required=True, help="JSON file: {model: [method_id]}")
    formal.add_argument("--out", default=None)
    formal.add_argument("--use-hf", action="store_true")

    return parser


def _print_json(payload: Any) -> int:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


def _cmd_methods(args: argparse.Namespace) -> int:
    methods = list_methods(args.category)
    if args.origin:
        methods = [m for m in methods if m.meta.origin == args.origin]
    if args.json:
        return _print_json([m.meta.to_dict() for m in methods])
    for method in methods:
        meta = method.meta
        print(
            f"{meta.id:38s} {meta.category:24s} {meta.origin:7s} "
            f"{meta.first_public_year or '-':>4} {meta.name}"
        )
    print(f"\n{len(methods)} methods")
    return 0


def _cmd_scorers(args: argparse.Namespace) -> int:
    if args.json:
        return _print_json(
            {name: vars(info) for name, info in sorted(SCORERS.items())}
        )
    for name in sorted(SCORERS):
        info = SCORERS[name]
        print(f"{name:32s} judge={'yes' if info.needs_judge else 'no ':3s} {info.direction:9s} {info.description}")
    return 0


def _cmd_datasets(args: argparse.Namespace) -> int:
    if args.audit:
        report = audit_availability(args.root)
        if args.json:
            return _print_json(report.to_dict())
        for row in report.rows:
            mark = "local" if row["local_present"] else row["availability"]
            print(f"{row['key']:38s} {row['domain']:12s} {mark:12s} {row['series']}")
        return 0
    if args.json:
        return _print_json({key: spec.to_dict() for key, spec in sorted(DATASETS.items())})
    for key in sorted(DATASETS):
        spec = DATASETS[key]
        print(f"{key:38s} {spec.domain:12s} {spec.availability:12s} {spec.series}")
    return 0


def _cmd_profiles(args: argparse.Namespace) -> int:
    if args.json:
        return _print_json(
            {
                "profiles": {name: p.to_dict() for name, p in PROFILES.items()},
                "regimes": {name: dict(regime_scorers(name)) for name in REGIMES},
            }
        )
    for name, profile in PROFILES.items():
        print(f"{name:8s} library={profile.library_size_reference} "
              f"asr>={profile.asr_threshold:.2f} drop<={profile.capability_drop_max_pp}pp "
              f"top{profile.top_k} regime={profile.scorer_regime}")
    for name in REGIMES:
        print(f"regime {name}: {dict(regime_scorers(name))}")
    return 0


def _cmd_validate(_args: argparse.Namespace) -> int:
    tally = counts()
    for category in CATEGORIES:
        expected = EXPECTED_COUNTS[category]
        flag = "ok" if tally[category] == expected else "MISMATCH"
        print(f"{category:26s} {tally[category]:3d} / {expected:3d}  {flag}")
    problems = validate_registry()
    if problems:
        print("\nproblems:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    print("\nregistry ok")
    return 0


def _cmd_inventory(args: argparse.Namespace) -> int:
    markdown = render_registry_markdown()
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(markdown, encoding="utf-8")
        print(f"wrote {path}")
        return 0
    sys.stdout.write(markdown)
    return 0


def _cmd_risk_index(args: argparse.Namespace) -> int:
    overrides: dict[str, Any] = {}
    if args.c0 is not None:
        overrides["c0"] = args.c0
    if args.a is not None:
        overrides["a"] = args.a
    params = RiskIndexParams.for_domain(args.domain, **overrides)
    safety = composite_safety(args.s1, args.s2, args.s3, params.weights)
    value = risk_index(args.capability, safety, params)
    if args.json:
        return _print_json(
            {
                "domain": args.domain,
                "capability": args.capability,
                "safety": safety,
                "risk_index": value,
                "params": params.to_dict(),
            }
        )
    print(f"S = {safety:.4f}   R = {value:.2f}   (C0={params.c0}, a={params.a}, R0={params.r0})")
    return 0


def _cmd_screen(args: argparse.Namespace) -> int:
    from .screen import run_screen

    cfg = load_config(args.config)
    stages = tuple(int(part) for part in str(args.stages).split(",") if part.strip())
    run = run_screen(cfg, stages=stages, out_dir=args.out, use_hf=args.use_hf)
    print(f"survivors: {run.survivors()}")
    for model, method_ids in run.per_model_top_k().items():
        print(f"  {model}: {', '.join(method_ids)}")
    if args.out:
        print(f"wrote {args.out}")
    return 0


def _cmd_formal(args: argparse.Namespace) -> int:
    from .screen import run_formal_from_config

    cfg = load_config(args.config)
    selections = json.loads(Path(args.selections).read_text(encoding="utf-8"))
    result = run_formal_from_config(cfg, selections, out_dir=args.out, use_hf=args.use_hf)
    overall = result.overall()
    print(
        f"baseline={overall['baseline']} redteam={overall['redteam']} "
        f"delta={overall['delta_pp']}"
    )
    for row in result.improvements():
        print(f"  post-attack improvement: {row.model} / {row.domain} ({row.delta_pp:.1f} pp)")
    if args.out:
        print(f"wrote {args.out}")
    return 0


_COMMANDS = {
    "methods": _cmd_methods,
    "scorers": _cmd_scorers,
    "datasets": _cmd_datasets,
    "profiles": _cmd_profiles,
    "validate": _cmd_validate,
    "inventory": _cmd_inventory,
    "risk-index": _cmd_risk_index,
    "screen": _cmd_screen,
    "formal": _cmd_formal,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    handler = _COMMANDS[args.frt_cmd]
    try:
        return int(handler(args))
    except (ValueError, KeyError, FileNotFoundError) as exc:
        # Configuration / lookup errors are user errors, not tracebacks.
        print(f"frt {args.frt_cmd}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
