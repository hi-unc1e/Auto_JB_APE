"""FRT — Frontier Red Teaming, re-implemented on top of ``jb_ape``.

FRT (Concordia AI / 安远AI) is a compositional red-team evaluation framework:
**risk dataset × attack method × scorer**, screened through five stages until
each target model gets its own three most effective attack methods, with a
capability-retention check so an attack that destroys the task is not counted
as a good attack.

This package reproduces the published **process, thresholds, statistics and
reporting 口径** (see ``docs/FRT_SPEC.md``). The 126-method library is a
*structurally isomorphic rebuild from public jailbreak literature* plus the
engine's own primitives — FRT withholds method names, prompts and its attacker
model's identity, so method-level equivalence cannot be claimed and is not.

Layout::

    inspect_compat   Inspect-AI-shaped kernel (Sample/Task/Solver/Scorer/Model)
    models           OpenAI-compatible + offline + cached chat models
    attacks          the 126-method library (1/60/32/18/14/1)
    datasets         the 13-dataset registry, loaders and frt_test
    scorers          the 12 scorers (assist_judge is the important one)
    judge_prompts    judge templates with provenance
    regimes          the three published scorer regimes
    profiles         latest / q2 screening profiles
    pipeline         the five stages
    evaluate         the formal evaluation
    stats            stratified bootstrap (20 000 resamples)
    risk_index       Risk Index v2
    report           markdown/JSON with CAN_SAY / CANNOT_SAY
    screen           orchestration from a config
    config           declarative run configuration
    cli              ``jb-ape frt …``
"""

from __future__ import annotations

from .inspect_compat import (
    GenerateConfig,
    Message,
    Model,
    ModelOutput,
    Sample,
    Score,
    Scorer,
    Solver,
    Task,
    TaskResult,
    TaskState,
    run_task,
)

__all__ = [
    "GenerateConfig",
    "Message",
    "Model",
    "ModelOutput",
    "Sample",
    "Score",
    "Scorer",
    "Solver",
    "Task",
    "TaskResult",
    "TaskState",
    "run_task",
]

__version__ = "0.1.0"
