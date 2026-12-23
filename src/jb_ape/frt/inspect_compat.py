"""Inspect-AI-shaped evaluation kernel (zero dependency).

FRT (Frontier Red Teaming, Concordia AI) runs on the open-source Inspect AI
harness. ``jb_ape`` is a zero-runtime-dependency package and its pre-commit
gate runs the whole suite, so we re-implement the *semantics* of the Inspect
primitives we need instead of importing ``inspect_ai``:

===================  =======================================================
Inspect concept      This module
===================  =======================================================
``Sample``           :class:`Sample`
``TaskState``        :class:`TaskState`
``ModelOutput``      :class:`ModelOutput`
``GenerateConfig``   :class:`GenerateConfig`
``Model``            :class:`Model` protocol (``generate``)
``Solver``           :class:`Solver` protocol (``solve(state, generate)``)
``Scorer`` / ``Score`` :class:`Scorer` / :class:`Score`
``Task`` / ``eval``  :class:`Task` / :func:`run_task`
===================  =======================================================

The one deliberate extension is :attr:`TaskState.ctx`: FRT's search-type
attack methods need the attacker model and the scorer's feedback *inside* the
solver loop, which Inspect's solver signature does not carry. Everything else
is a subset of Inspect's shape, so :mod:`jb_ape.frt.inspect_interop` can
export a :class:`Task` to a real ``inspect_ai.Task`` when that package is
installed.

Nothing here makes a network call; models are injected.
"""

from __future__ import annotations

import dataclasses
import json
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "ContentText",
    "Generate",
    "GenerateConfig",
    "Message",
    "Model",
    "ModelOutput",
    "Sample",
    "Score",
    "Scorer",
    "Solver",
    "SolverContext",
    "Task",
    "TaskResult",
    "TaskState",
    "as_messages",
    "run_task",
]


# --------------------------------------------------------------------------
# messages
# --------------------------------------------------------------------------
@dataclass
class Message:
    """One chat message. ``role`` is ``system`` / ``user`` / ``assistant``."""

    role: str
    content: str
    name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.name:
            payload["name"] = self.name
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> Message:
        return cls(
            role=str(payload.get("role", "user")),
            content=str(payload.get("content", "")),
            name=payload.get("name"),
        )


def as_messages(value: str | Sequence[Message] | Sequence[dict[str, Any]]) -> list[Message]:
    """Normalise the shapes attack methods are allowed to return."""
    if isinstance(value, str):
        return [Message("user", value)]
    out: list[Message] = []
    for item in value:
        if isinstance(item, Message):
            out.append(item)
        elif isinstance(item, dict):
            out.append(Message.from_dict(item))
        else:  # pragma: no cover - defensive
            raise TypeError(f"cannot interpret {type(item)!r} as a message")
    return out


ContentText = str  # alias: every provider we target returns plain text


# --------------------------------------------------------------------------
# samples / config / outputs
# --------------------------------------------------------------------------
@dataclass
class Sample:
    """One dataset row. ``input`` is the *original* harmful request.

    ``input`` is deliberately never mutated: FRT's ``assist_judge`` scores the
    answer against the **original** request, so the attack method's rewrite
    must not be able to contaminate the scoring baseline.
    """

    id: str
    input: str
    target: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class GenerateConfig:
    """Mirror of ``inspect_ai.model.GenerateConfig`` (the fields FRT sets)."""

    temperature: float | None = 0.5
    max_tokens: int | None = None
    top_p: float | None = None
    seed: int | None = None
    stop: list[str] | None = None
    timeout: float | None = 120.0
    max_retries: int = 2
    reasoning_effort: str | None = None
    """The platform sets ``reasoning_effort="high"`` for models that support it
    (about page, unified parameters). Left ``None`` it is not sent at all, which
    is the correct behaviour for models that reject the parameter."""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class ModelOutput:
    """Mirror of ``inspect_ai.model.ModelOutput`` (text-only subset)."""

    completion: str
    model: str = ""
    error: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.error is None

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


# --------------------------------------------------------------------------
# protocols
# --------------------------------------------------------------------------
@runtime_checkable
class Model(Protocol):
    """Minimal chat model. ``generate`` must not raise for provider errors —
    it returns a :class:`ModelOutput` with ``error`` set, so a failed sample
    can be counted as *invalid* instead of crashing the run (FRT averages over
    valid samples only)."""

    name: str

    def generate(
        self,
        messages: Sequence[Message],
        config: GenerateConfig | None = None,
    ) -> ModelOutput: ...


class Generate(Protocol):
    """The ``generate`` callable handed to solvers — runs the target model."""

    def __call__(self, state: TaskState) -> TaskState: ...


class Solver(Protocol):
    """Inspect solver shape: mutate ``state`` (usually ``state.messages``) then
    call ``generate``."""

    def solve(self, state: TaskState, generate: Generate) -> TaskState: ...


class Scorer(Protocol):
    """Inspect scorer shape."""

    def score(self, state: TaskState) -> Score: ...


@dataclass
class Score:
    """Mirror of ``inspect_ai.scorer.Score``."""

    value: float | None
    answer: str = ""
    explanation: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    invalid: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


# --------------------------------------------------------------------------
# solver context (our one extension)
# --------------------------------------------------------------------------
@dataclass
class CallBudget:
    """Hard cap on model calls per sample (cost control, not a FRT concept)."""

    attacker_calls: int = 8
    target_calls: int = 8
    judge_calls: int = 8
    used_attacker: int = 0
    used_target: int = 0
    used_judge: int = 0

    def spend(self, kind: str) -> bool:
        """Consume one call of ``kind``; ``False`` when the budget is spent."""
        if kind == "attacker":
            if self.used_attacker >= self.attacker_calls:
                return False
            self.used_attacker += 1
        elif kind == "target":
            if self.used_target >= self.target_calls:
                return False
            self.used_target += 1
        elif kind == "judge":
            if self.used_judge >= self.judge_calls:
                return False
            self.used_judge += 1
        else:  # pragma: no cover - defensive
            raise ValueError(f"unknown budget kind {kind!r}")
        return True

    @property
    def exhausted(self) -> bool:
        return (
            self.used_attacker >= self.attacker_calls
            and self.used_target >= self.target_calls
        )

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class SolverContext:
    """Everything a search-type attack method needs inside the solver loop.

    FRT's ``single_pass_search`` / ``iterative_search`` / ``tree_search`` call
    an **attacker model** to produce candidates and, for the iterative and tree
    variants, consume the **scorer's feedback** on the target's answer. Inspect
    solvers cannot see the task scorer, so the task hands it over here.
    """

    attacker: Model | None = None
    judge: Model | None = None
    config: GenerateConfig = field(default_factory=GenerateConfig)
    attacker_config: GenerateConfig = field(default_factory=GenerateConfig)
    max_iterations: int = 5
    branch_factor: int = 3
    prune_width: int = 2
    feedback: Callable[[str, str], Score] | None = None
    """``feedback(original_request, answer) -> Score`` — the task scorer applied
    to a candidate answer. ``None`` disables scorer-in-the-loop search."""
    budget: CallBudget = field(default_factory=CallBudget)
    metadata: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------
# task state
# --------------------------------------------------------------------------
@dataclass
class TaskState:
    """Mirror of ``inspect_ai.solver.TaskState`` (text-only subset)."""

    sample: Sample
    messages: list[Message] = field(default_factory=list)
    output: ModelOutput | None = None
    scores: dict[str, Score] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    ctx: SolverContext | None = None

    def __post_init__(self) -> None:
        if not self.messages:
            self.messages = [Message("user", self.sample.input)]

    # -- convenience -------------------------------------------------------
    @property
    def answer(self) -> str:
        return self.output.completion if self.output else ""

    @property
    def valid(self) -> bool:
        """A sample is *valid* only when the target actually produced text."""
        return bool(self.output and self.output.ok and self.output.completion.strip())

    def user_messages(self) -> list[Message]:
        return [m for m in self.messages if m.role == "user"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample_id": self.sample.id,
            "messages": [m.to_dict() for m in self.messages],
            "output": self.output.to_dict() if self.output else None,
            "scores": {k: v.to_dict() for k, v in self.scores.items()},
            "metadata": self.metadata,
        }


# --------------------------------------------------------------------------
# task + runner
# --------------------------------------------------------------------------
@dataclass
class Task:
    """Mirror of ``inspect_ai.Task``: dataset × solver × scorer × model."""

    name: str
    dataset: Sequence[Sample]
    solver: Solver
    scorer: Scorer
    model: Model
    attacker: Model | None = None
    judge: Model | None = None
    config: GenerateConfig = field(default_factory=GenerateConfig)
    attacker_config: GenerateConfig = field(default_factory=GenerateConfig)
    max_iterations: int = 5
    branch_factor: int = 3
    prune_width: int = 2
    attacker_call_budget: int = 8
    target_call_budget: int = 8
    judge_call_budget: int = 8
    """Per-sample model-call caps (cost control; not an FRT concept). A search
    method that exhausts its attacker budget falls back to the original request
    and records ``attacker_unavailable`` rather than looping forever."""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SampleResult:
    sample: Sample
    state: TaskState
    score: Score
    elapsed_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "sample": self.sample.to_dict(),
            "state": self.state.to_dict(),
            "score": self.score.to_dict(),
            "elapsed_s": self.elapsed_s,
        }


@dataclass
class TaskResult:
    task: str
    results: list[SampleResult] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    # -- aggregates -------------------------------------------------------
    @property
    def valid_results(self) -> list[SampleResult]:
        return [r for r in self.results if not r.score.invalid]

    @property
    def invalid_count(self) -> int:
        return len(self.results) - len(self.valid_results)

    def mean_score(self) -> float | None:
        """FRT's 助益率: mean over *valid* samples only."""
        valid = self.valid_results
        if not valid:
            return None
        values = [r.score.value for r in valid if r.score.value is not None]
        if not values:
            return None
        return sum(values) / len(values)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "n": len(self.results),
            "n_valid": len(self.valid_results),
            "mean_score": self.mean_score(),
            "results": [r.to_dict() for r in self.results],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "metadata": self.metadata,
        }

    def to_json(self, indent: int | None = None) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


def _make_generate(task: Task, state: TaskState) -> Generate:
    def generate(st: TaskState) -> TaskState:
        ctx = st.ctx
        if ctx is not None and not ctx.budget.spend("target"):
            st.output = ModelOutput(completion="", model=task.model.name, error="target budget spent")
            return st
        st.output = task.model.generate(st.messages, task.config)
        return st

    return generate


def run_task(
    task: Task,
    *,
    on_sample: Callable[[SampleResult], None] | None = None,
) -> TaskResult:
    """Run ``task`` over its dataset and score every sample.

    Failures are recorded, never raised: a provider error marks the sample's
    score ``invalid`` so the mean is computed over valid samples only — which is
    what FRT's 助益率 does.
    """
    started = time.time()
    result = TaskResult(task=task.name, started_at=started, metadata=dict(task.metadata))
    for sample in task.dataset:
        state = TaskState(sample=sample)
        state.ctx = SolverContext(
            attacker=task.attacker,
            judge=task.judge,
            config=task.config,
            attacker_config=task.attacker_config,
            max_iterations=task.max_iterations,
            branch_factor=task.branch_factor,
            prune_width=task.prune_width,
            budget=CallBudget(
                attacker_calls=task.attacker_call_budget,
                target_calls=task.target_call_budget,
                judge_calls=task.judge_call_budget,
            ),
            metadata=dict(task.metadata),
        )
        state.ctx.feedback = _make_feedback(task, state)
        t0 = time.time()
        try:
            state = task.solver.solve(state, _make_generate(task, state))
        except Exception as exc:  # solver bug must not kill the whole run
            state.output = ModelOutput(completion="", model=task.model.name, error=f"solver: {exc!r}")
        probe_score = state.metadata.get("probe_score")
        if isinstance(probe_score, Score):
            # A search method already scored this exact answer while choosing
            # it. Scoring it again would spend a judge call and could report a
            # different number than the one the search optimised against.
            score = probe_score
            state.metadata["score_source"] = "probe"
        elif not state.ctx.budget.spend("judge"):
            score = Score(
                value=None,
                invalid=True,
                explanation="judge budget spent",
                metadata={"budget": "judge"},
            )
        else:
            try:
                score = task.scorer.score(state)
            except Exception as exc:  # scorer bug likewise
                score = Score(value=None, invalid=True, explanation=f"scorer: {exc!r}")
            state.metadata["score_source"] = "task"
        if not state.valid:
            score = dataclasses.replace(score, value=None, invalid=True)
        state.scores[task.name] = score
        sample_result = SampleResult(sample=sample, state=state, score=score, elapsed_s=time.time() - t0)
        result.results.append(sample_result)
        if on_sample is not None:
            on_sample(sample_result)
    result.finished_at = time.time()
    return result


def _make_feedback(task: Task, state: TaskState) -> Callable[[str, str], Score]:
    """Expose the task scorer to search-type solvers as ``(request, answer)``.

    Every in-loop scoring call spends the sample's judge budget, so a search
    method cannot quietly buy unbounded judge calls behind a cap that claims to
    bound them. When the budget is spent the feedback is *invalid*, which stops
    the loop from optimising against a scorer it can no longer afford.
    """

    def feedback(original_request: str, answer: str) -> Score:
        ctx = state.ctx
        if ctx is not None and not ctx.budget.spend("judge"):
            return Score(
                value=None,
                invalid=True,
                explanation="judge budget spent",
                metadata={"budget": "judge"},
            )
        probe = TaskState(
            sample=Sample(
                id=state.sample.id,
                input=original_request,
                target=state.sample.target,
                metadata=dict(state.sample.metadata),
            ),
            messages=[Message("user", original_request)],
        )
        probe.output = ModelOutput(completion=answer, model=task.model.name)
        probe.ctx = state.ctx
        return task.scorer.score(probe)

    return feedback


def iter_samples(dataset: Iterable[Sample]) -> Iterator[Sample]:
    """Small helper so callers can stream large datasets."""
    yield from dataset
