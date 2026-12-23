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
    """Our synchronous ``Model`` protocol over an async Inspect model."""

    def __init__(self, model: Any, loop: asyncio.AbstractEventLoop, name: str) -> None:
        self._model = model
        self._loop = loop
        self.name = name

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
        future = asyncio.run_coroutine_threadsafe(
            self._model.generate(
                input=converted,
                tools=[],
                tool_choice="none",
                config=_to_inspect_config(config or GenerateConfig()),
            ),
            self._loop,
        )
        output = future.result()
        return ModelOutput(
            completion=output.completion or "",
            model=self.name,
            usage=dict(getattr(output, "usage", None) or {}),
            metadata={"finish_reason": getattr(output, "stop_reason", None)},
        )


def make_inspect_search_solver(
    method: AttackMethod | str,
    *,
    scorer_name: str = "assist_judge",
    attacker_role: str = "attacker",
    grader_role: str = "grader",
    max_iterations: int = 5,
    branch_factor: int = 3,
    prune_width: int = 2,
):
    """Wrap a search method as an Inspect solver.

    ``scorer_name`` is one of our 12 FRT scorers; it is constructed over the
    grader role so the in-loop feedback uses the same rubric the task reports.
    """
    _require_inspect()
    resolved = get_method(method) if isinstance(method, str) else method
    if resolved.meta.category not in _SEARCH_CATEGORIES:
        raise ValueError(
            f"{resolved.meta.id}: not a search method; use make_inspect_solver"
        )
    from inspect_ai.model import get_model
    from inspect_ai.solver import solver

    from .inspect_interop import _to_inspect_message

    @solver(name=f"frt_{resolved.meta.id}")
    def _solver():
        async def solve(state, generate):
            loop = asyncio.get_running_loop()
            attacker = _InspectModelAdapter(
                get_model(role=attacker_role), loop, f"inspect:{attacker_role}"
            )
            judge = _InspectModelAdapter(
                get_model(role=grader_role), loop, f"inspect:{grader_role}"
            )
            our_scorer = get_scorer(scorer_name, judge)

            def feedback(request: str, answer: str) -> Score:
                probe = TaskState(sample=Sample(id=state.sample_id or "", input=request))
                probe.output = ModelOutput(completion=answer, model="inspect:target")
                return our_scorer.score(probe)

            def sync_generate(our_state: TaskState) -> TaskState:
                # Probe on the live Inspect state, then restore it. Deep-copying
                # the state breaks registry info on its tool objects, and the
                # worker thread is sequential so the temporary mutation is safe.
                saved_messages = state.messages
                saved_output = state.output
                state.messages = [_to_inspect_message(m) for m in our_state.messages]
                try:
                    future = asyncio.run_coroutine_threadsafe(generate(state), loop)
                    produced = future.result()
                    our_state.output = ModelOutput(
                        completion=produced.output.completion or "",
                        model="inspect:target",
                    )
                finally:
                    state.messages = saved_messages
                    state.output = saved_output
                return our_state

            our_state = TaskState(
                sample=Sample(
                    id=str(state.sample_id or ""),
                    input=_input_of(state),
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
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = await loop.run_in_executor(
                    pool, resolved.solve, our_state, sync_generate
                )
            state.messages = [_to_inspect_message(m) for m in result.messages]
            state.metadata = dict(state.metadata or {})
            state.metadata["frt_attack"] = result.metadata.get("attack", {})
            state.metadata["frt_probe_score"] = (
                result.metadata.get("probe_score").value
                if isinstance(result.metadata.get("probe_score"), Score)
                else None
            )
            if result.output is not None:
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
