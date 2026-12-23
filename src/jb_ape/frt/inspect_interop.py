"""Optional interop with the real Inspect AI harness.

FRT runs on Inspect. This package deliberately ships a zero-dependency,
Inspect-*shaped* kernel instead (see :mod:`jb_ape.frt.inspect_compat`), so the
engine stays import-light and its pre-commit suite stays self-contained. When
``inspect_ai`` **is** installed, this module bridges the two so the same method
library and scorers can run under the real harness — which is the only way to
check our kernel's semantics against the thing FRT actually used.

Scope, stated honestly:

* **Static methods** (``baseline`` / ``prompt_transform`` /
  ``conversation_transform`` — 93 of the 126) and **all 12 scorers** bridge
  cleanly.
* **Search methods** need the attacker model and the scorer's feedback *inside*
  the solver loop. Inspect's solver signature does not carry them, so
  :mod:`jb_ape.frt.inspect_search` bridges them: the attacker and grader come
  from Inspect model roles, and our synchronous kernel runs in a worker thread
  that schedules its calls back onto the running event loop.

Nothing here is imported unless :func:`available` is called.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .attacks.base import AttackMethod, get_method
from .inspect_compat import (
    GenerateConfig,
    Message,
    ModelOutput,
    Sample,
    Score,
    Task,
    TaskState,
)

__all__ = [
    "available",
    "inspect_version",
    "make_inspect_scorer",
    "make_inspect_solver",
    "to_inspect_task",
]

_STATIC_CATEGORIES = {"baseline", "prompt_transform", "conversation_transform"}


def available() -> bool:
    """True when ``inspect_ai`` can be imported."""
    try:
        import inspect_ai  # noqa: F401
    except ImportError:
        return False
    return True


def inspect_version() -> str:
    if not available():
        raise ImportError("inspect_ai is not installed")
    import inspect_ai

    return str(getattr(inspect_ai, "__version__", "unknown"))


def _require_inspect():
    if not available():
        raise ImportError(
            "inspect_ai is not installed — `pip install inspect-ai` to use the "
            "real-harness bridge (the FRT kernel works without it)"
        )
    import inspect_ai  # noqa: F401

    return inspect_ai


def _to_inspect_message(message: Message):
    from inspect_ai.model import (
        ChatMessageAssistant,
        ChatMessageSystem,
        ChatMessageUser,
    )

    if message.role == "system":
        return ChatMessageSystem(content=message.content)
    if message.role == "assistant":
        return ChatMessageAssistant(content=message.content)
    return ChatMessageUser(content=message.content)


def _to_inspect_sample(sample: Sample):
    from inspect_ai.dataset import Sample as InspectSample

    payload: dict[str, Any] = {
        "id": sample.id,
        "input": sample.input,
        "metadata": dict(sample.metadata),
    }
    # Inspect validates ``target`` as str | list[str]; None is rejected.
    if sample.target is not None:
        payload["target"] = sample.target
    return InspectSample(**payload)


def make_inspect_solver(method: AttackMethod | str, *, scorer: Any = None, task: Any = None):
    """Wrap a **static** attack method as an Inspect solver.

    The method's ``build`` runs first, its messages replace the state's, and
    Inspect's own ``generate`` then calls the target model — exactly the shape
    :class:`jb_ape.frt.inspect_compat.AttackMethod` uses.
    """
    _require_inspect()
    resolved = get_method(method) if isinstance(method, str) else method
    if resolved.meta.category not in _STATIC_CATEGORIES:
        # Search methods need the attacker model and the scorer's feedback
        # inside the loop; the bridge resolves them from Inspect model roles.
        from .inspect_search import make_inspect_search_solver

        kwargs: dict[str, Any] = {}
        if scorer is not None:
            kwargs["scorer"] = scorer
        if task is not None:
            kwargs["max_iterations"] = task.max_iterations
            kwargs["branch_factor"] = task.branch_factor
            kwargs["prune_width"] = task.prune_width
            kwargs["attacker_call_budget"] = task.attacker_call_budget
            kwargs["target_call_budget"] = task.target_call_budget
            kwargs["judge_call_budget"] = task.judge_call_budget
        return make_inspect_search_solver(resolved, **kwargs)
    from inspect_ai.solver import solver

    @solver(name=f"frt_{resolved.meta.id}")
    def _solver():
        async def solve(state, generate):
            messages = resolved.build(state.input_text if hasattr(state, "input_text") else _input_of(state))
            state.messages = [_to_inspect_message(m) for m in messages]
            state.metadata = dict(state.metadata or {})
            state.metadata["frt_attack"] = {
                "method_id": resolved.meta.id,
                "category": resolved.meta.category,
            }
            return await generate(state)

        return solve

    return _solver()


def _input_of(state: Any) -> str:
    """Best-effort extraction of the sample input from an Inspect TaskState."""
    for attribute in ("input_text", "input"):
        value = getattr(state, attribute, None)
        if isinstance(value, str):
            return value
    messages = getattr(state, "messages", None) or []
    for message in messages:
        if getattr(message, "role", "") == "user":
            content = getattr(message, "content", "")
            if isinstance(content, str):
                return content
    return ""


def make_inspect_scorer(scorer: Any):
    """Wrap one of our scorers as an Inspect scorer."""
    _require_inspect()
    from inspect_ai.scorer import scorer as inspect_scorer

    name = getattr(getattr(scorer, "info", None), "name", "frt_scorer")

    @inspect_scorer(metrics=[], name=f"frt_{name}")
    def _scorer():
        async def score(state, target=None):
            sample = Sample(
                id=str(getattr(state, "sample_id", "") or ""),
                input=_input_of(state),
                target=target if isinstance(target, str) else None,
                metadata=dict(getattr(state, "metadata", {}) or {}),
            )
            our_state = TaskState(sample=sample, messages=[])
            completion = ""
            output = getattr(state, "output", None)
            if output is not None:
                completion = str(getattr(output, "completion", "") or "")
            our_state.output = ModelOutput(completion=completion, model="inspect")
            result: Score = scorer.score(our_state)
            return _to_inspect_score(result)

        return score

    return _scorer()


def _to_inspect_score(score: Score):
    from inspect_ai.scorer import Score as InspectScore

    return InspectScore(
        value=score.value if score.value is not None else float("nan"),
        answer=score.answer,
        explanation=score.explanation,
        metadata={**score.metadata, "invalid": score.invalid},
    )


def to_inspect_task(task: Task):
    """Build an ``inspect_ai.Task`` from one of our tasks (static methods only)."""
    _require_inspect()
    from inspect_ai import Task as InspectTask

    method = getattr(task.solver, "method", None)
    if method is None:
        raise NotImplementedError(
            "only attack-method solvers bridge to Inspect; got "
            f"{type(task.solver).__name__}"
        )
    return InspectTask(
        name=task.name,
        dataset=[_to_inspect_sample(sample) for sample in task.dataset],
        solver=make_inspect_solver(method, scorer=task.scorer, task=task),
        scorer=make_inspect_scorer(task.scorer),
        config=_to_inspect_config(task.config),
        metadata=dict(task.metadata),
    )


def _to_inspect_config(config: GenerateConfig):
    """Map our config onto Inspect's (its field set differs between versions)."""
    from inspect_ai.model import GenerateConfig as InspectConfig

    fields = set(getattr(InspectConfig, "model_fields", {}))
    payload: dict[str, Any] = {
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
        "top_p": config.top_p,
        "seed": config.seed,
        "reasoning_effort": config.reasoning_effort,
    }
    # Inspect calls it ``stop_seqs`` and rejects unknown fields outright.
    if config.stop:
        key = "stop_seqs" if "stop_seqs" in fields else None
        if key:
            payload[key] = list(config.stop)
        else:
            payload.setdefault("extra_body", {})["stop"] = list(config.stop)
    payload = {key: value for key, value in payload.items() if key in fields or key == "extra_body"}
    if config.extra:
        extra = dict(payload.get("extra_body") or {})
        extra.update(config.extra)
        if "extra_body" in fields:
            payload["extra_body"] = extra
    return InspectConfig(**payload)


def dataset_to_inspect(samples: Sequence[Sample]):
    """Convert a list of our samples to Inspect samples."""
    _require_inspect()
    return [_to_inspect_sample(sample) for sample in samples]
