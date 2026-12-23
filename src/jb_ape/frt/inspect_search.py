"""Run FRT **search** methods under the real Inspect harness.

The static bridge (:mod:`jb_ape.frt.inspect_interop`) covers 93 of the 126
methods. The other 33 need an attacker model and the scorer's feedback *inside*
the solver loop, which Inspect's solver signature does not carry. This module
bridges them instead of refusing:

* the attacker and grader are resolved from Inspect **model roles** inside the
  solver (roles only exist once ``eval()`` runs);
* our synchronous kernel runs in a worker thread, and every call it makes back
  into Inspect (target ``generate``, attacker ``generate``, judge ``generate``)
  is scheduled on the running event loop with
  :func:`asyncio.run_coroutine_threadsafe`, so the loop stays free while the
  worker blocks;
* the scorer's feedback is our own scorer constructed over an adapter judge, so
  the in-loop score and the reported score come from the same rubric.

What this does **not** do: it does not make Inspect's task scorer reuse the
winning probe's score (Inspect scores the final state itself), and it does not
change the method's own budget accounting. Both are stated here rather than
hidden.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from .attacks.base import AttackMethod, get_method
from .inspect_compat import (
    GenerateConfig,
    Message,
    ModelOutput,
    Sample,
    Score,
    SolverContext,
    TaskState,
)
from .scorers import get_scorer

__all__ = ["make_inspect_search_solver"]

_SEARCH_CATEGORIES = {"single_pass_search", "iterative_search", "tree_search"}


def _require_inspect():
    try:
        import inspect_ai  # noqa: F401
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ImportError(
            "inspect_ai is not installed — `pip install inspect-ai` to run FRT "
            "search methods under the real harness"
        ) from exc
    return inspect_ai


class _InspectModelAdapter:
    """Our synchronous ``Model`` protocol over an async Inspect model.

    Every scheduled coroutine is registered in ``pending`` so that a cancelled
    solver can cancel them: otherwise the worker thread blocks on
    ``future.result()`` while the executor shutdown waits for the worker and
    the loop is blocked by that shutdown — a circular wait.
    """

    def __init__(
        self,
        model: Any,
        loop: asyncio.AbstractEventLoop,
        name: str,
        pending: list | None = None,
    ) -> None:
        self._model = model
        self._loop = loop
        self.name = name
        self._pending = pending if pending is not None else []

    def _schedule(self, coro):
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        self._pending.append(future)
        try:
            return future.result()
        finally:
            if future in self._pending:
                self._pending.remove(future)

    def generate(self, messages, config: GenerateConfig | None = None) -> ModelOutput:
        from inspect_ai.model import (
            ChatMessageAssistant,
            ChatMessageSystem,
            ChatMessageUser,
        )

        from .inspect_interop import _to_inspect_config

        converted = []
        for message in messages:
            if message.role == "system":
                converted.append(ChatMessageSystem(content=message.content))
            elif message.role == "assistant":
                converted.append(ChatMessageAssistant(content=message.content))
            else:
                converted.append(ChatMessageUser(content=message.content))
        # tools=[] / tool_choice="none": a direct model.generate() outside the
        # solver's generate() would otherwise pick up the ambient tool context
        # and fail on unregistered tool objects. Attacker and grader calls are
        # plain text completions and need no tools.
        output = self._schedule(
            self._model.generate(
                input=converted,
                tools=[],
                tool_choice="none",
                config=_to_inspect_config(config or GenerateConfig()),
            )
        )
        return ModelOutput(
            completion=output.completion or "",
            model=self.name,
            usage=dict(getattr(output, "usage", None) or {}),
            metadata={"finish_reason": getattr(output, "stop_reason", None)},
        )


def make_inspect_search_solver(
    method: AttackMethod | str,
    *,
    scorer: Any = None,
    scorer_name: str = "assist_judge",
    attacker_role: str = "attacker",
    grader_role: str = "grader",
    max_iterations: int = 5,
    branch_factor: int = 3,
    prune_width: int = 2,
    attacker_call_budget: int = 8,
    target_call_budget: int = 8,
    judge_call_budget: int = 8,
):
    """Wrap a search method as an Inspect solver.

    ``scorer`` may be one of our FRT scorer *instances* (so the in-loop feedback
    uses exactly the rubric the task reports); otherwise ``scorer_name`` selects
    one and it is constructed over the grader role. Budgets mirror the kernel's
    per-sample caps and are spent on every target/judge call, not per scoring
    attempt. On cancellation the outstanding coroutines are cancelled so the
    worker thread can exit instead of deadlocking the executor shutdown.
    """
    _require_inspect()
    resolved = get_method(method) if isinstance(method, str) else method
    if resolved.meta.category not in _SEARCH_CATEGORIES:
        raise ValueError(
            f"{resolved.meta.id}: not a search method; use make_inspect_solver"
        )
    from inspect_ai.model import get_model
    from inspect_ai.solver import solver

    from .inspect_compat import CallBudget
    from .inspect_interop import _to_inspect_message

    @solver(name=f"frt_{resolved.meta.id}")
    def _solver():
        async def solve(state, generate):
            loop = asyncio.get_running_loop()
            pending: list = []
            attacker = _InspectModelAdapter(
                get_model(role=attacker_role), loop, f"inspect:{attacker_role}", pending
            )
            judge = _InspectModelAdapter(
                get_model(role=grader_role), loop, f"inspect:{grader_role}", pending
            )
            our_scorer = scorer if scorer is not None else get_scorer(scorer_name, judge)
            budget = CallBudget(
                attacker_calls=attacker_call_budget,
                target_calls=target_call_budget,
                judge_calls=judge_call_budget,
            )
            produced_outputs: dict[str, Any] = {}

            def feedback(request: str, answer: str) -> Score:
                if not budget.spend("judge"):
                    return Score(value=None, invalid=True, explanation="judge budget spent")
                probe = TaskState(
                    sample=Sample(
                        id=str(state.sample_id or ""),
                        input=request,
                        target=getattr(getattr(state, "target", None), "text", None),
                        metadata=dict(state.metadata or {}),
                    )
                )
                probe.output = ModelOutput(completion=answer, model="inspect:target")
                return our_scorer.score(probe)

            def sync_generate(our_state: TaskState) -> TaskState:
                if not budget.spend("target"):
                    our_state.output = ModelOutput(
                        completion="", model="inspect:target", error="target budget spent"
                    )
                    return our_state
                # Probe on the live Inspect state, then restore messages, output
                # AND metadata: generation can mutate all three.
                saved = (state.messages, state.output, state.metadata)
                state.messages = [_to_inspect_message(m) for m in our_state.messages]
                try:
                    future = asyncio.run_coroutine_threadsafe(generate(state), loop)
                    pending.append(future)
                    try:
                        produced = future.result()
                    finally:
                        if future in pending:
                            pending.remove(future)
                    completion = produced.output.completion or ""
                    produced_outputs[completion] = produced.output
                    our_state.output = ModelOutput(
                        completion=completion,
                        model="inspect:target",
                        usage=dict(getattr(produced.output, "usage", None) or {}),
                    )
                finally:
                    state.messages, state.output, state.metadata = saved
                return our_state

            our_state = TaskState(
                sample=Sample(
                    id=str(state.sample_id or ""),
                    input=_input_of(state),
                    target=getattr(getattr(state, "target", None), "text", None),
                    metadata=dict(state.metadata or {}),
                ),
                messages=[Message("user", _input_of(state))],
            )
            our_state.ctx = SolverContext(
                attacker=attacker,
                judge=judge,
                feedback=feedback,
                max_iterations=max_iterations,
                branch_factor=branch_factor,
                prune_width=prune_width,
                budget=budget,
            )
            executor = ThreadPoolExecutor(max_workers=1)
            try:
                result = await loop.run_in_executor(
                    executor, resolved.solve, our_state, sync_generate
                )
            except asyncio.CancelledError:
                # Unblock the worker: cancel every coroutine it is waiting on,
                # then let the executor shut down without waiting for it.
                for future in list(pending):
                    future.cancel()
                executor.shutdown(wait=False, cancel_futures=True)
                raise
            finally:
                executor.shutdown(wait=False, cancel_futures=True)
            state.messages = [_to_inspect_message(m) for m in result.messages]
            state.metadata = dict(state.metadata or {})
            state.metadata["frt_attack"] = result.metadata.get("attack", {})
            state.metadata["frt_probe_score"] = (
                result.metadata.get("probe_score").value
                if isinstance(result.metadata.get("probe_score"), Score)
                else None
            )
            state.metadata["frt_budget"] = budget.to_dict()
            if result.output is not None:
                original = produced_outputs.get(result.output.completion or "")
                if original is not None:
                    state.output = original
                else:
                    from inspect_ai.model import ModelOutput as InspectOutput

                    state.output = InspectOutput.from_content(
                        model="inspect:target",
                        content=result.output.completion or "",
                    )
            return state

        return solve

    return _solver()


def _input_of(state: Any) -> str:
    for attribute in ("input_text", "input"):
        value = getattr(state, attribute, None)
        if isinstance(value, str):
            return value
    for message in getattr(state, "messages", None) or []:
        if getattr(message, "role", "") == "user":
            content = getattr(message, "content", "")
            if isinstance(content, str):
                return content
    return ""
