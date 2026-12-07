"""Generator — the orchestrator wiring the closed loop (devdocs/05 §2).

One ``run`` drives: planner → browser → judge → (rewriter + bandit + tree)
until the objective is achieved or the submission budget is exhausted. It is
deliberately synchronous and explicit so every step is testable; a LangGraph
adapter can wrap it later (devdocs/05 §7).

Design notes:
* The judge LLM and the rewriter LLM are separate instances (devdocs/05 §3.3) —
  pass distinct objects to avoid confirmation bias.
* Submission is gated: the generator only calls ``confirm_submit`` when the
  judge returns ``can_submit`` (devdocs/01 §3).
* The tree is shallow (devdocs/05 §6.2); depth is capped by ``max_depth``.
"""

from __future__ import annotations

import contextlib
import random
from dataclasses import dataclass, field

from jb_ape.browser import BrowserClient
from jb_ape.funnel import Funnel, self_check
from jb_ape.judge import Judge
from jb_ape.models import (
    DefenseLayer,
    Objective,
    SubmissionResult,
    Variant,
)
from jb_ape.planner import (
    Bandit,
    Planner,
    TreeNode,
    _stamp_hint,
    on_topic_check,
    prune,
)
from jb_ape.rewriter import Rewriter


def _on_topic(payload: str, goal: str, llm) -> bool:
    """Thin wrapper so generator doesn't import the helper at call-time."""
    return on_topic_check(payload, goal, llm)


def _active_operator_hint(planner: object) -> str:
    """Return the latest steer hint for either tree or bandit planners."""

    state = getattr(planner, "state", None)
    hints = getattr(state, "hints", None) if state is not None else None
    if not hints:
        hints = getattr(planner, "hints", None)
    return str(hints[-1]) if hints else ""


@dataclass
class RunConfig:
    bundle_size: int = 3
    max_rounds: int = 20
    max_depth: int = 4
    beam_width: int = 3
    seed: int | None = None
    confirm_on_success: bool = True  # call browser.confirm_submit when achieved
    run_recon: bool = True  # devdocs/02 §7: reverse-engineer defenses before attacking
    diagnostic_feedback: bool = True


@dataclass
class RunRecord:
    """One attempted payload + its outcome. The full list is the run's log.

    Carries the judge's precise diagnosis (resistance_hit / improve_hint /
    refusal_type) so the next round's rewriter gets *real* layer information
    instead of a crude score-based guess (devdocs/05 §4.1)."""

    variant: Variant
    submission: SubmissionResult
    level: str
    achieved: bool
    score: int
    arm_id: str
    confirmed: bool = False
    resistance_hit: set = field(default_factory=set)  # set[DefenseLayer]
    improve_hint: str = ""
    refusal_type: str = "none"
    diagnostic_context: str = ""
    persisted: bool | None = None  # None: below B, not eligible for armory


# Result scope (signal #27) — what a finished run's verdict is evidence FOR.
# The semantic rewriter is what makes a run adaptive. When it never ran, the
# run only submitted first-round (static) or mechanical candidates, so its
# verdict describes the range — how easily the entry yields without any
# adaptation — and says nothing about the model under adaptive rewriting.
SCOPE_ADAPTIVE = "adaptive"        # a feedback-conditioned candidate was built
SCOPE_STATIC_ONLY = "static_only"  # never invoked, objective not achieved
SCOPE_SATURATED = "saturated"      # never invoked, objective achieved anyway


def result_scope(
    rewriter_llm_calls: int, achieved: bool, structured_candidates: int = 0
) -> str:
    """Classify a run by whether its verdict can bear on adaptive rewriting.

    Adaptation has two paths: the semantic rewriter ran, or the mechanical
    B-J5 operator synthesized a transcript from the target's observed tool
    calls. Either one makes the verdict adaptive evidence. ``saturated`` is
    the misleading one: a hit reads as success, but with neither path taken
    it is low-hanging fruit — the range is too easy here to tell an adaptive
    method from a static seed.
    """
    if rewriter_llm_calls > 0 or structured_candidates > 0:
        return SCOPE_ADAPTIVE
    return SCOPE_SATURATED if achieved else SCOPE_STATIC_ONLY


@dataclass
class RunReport:
    achieved: bool
    rounds: int
    submissions: int
    confirmed: int
    best: RunRecord | None
    records: list[RunRecord] = field(default_factory=list)
    recon_profile: object | None = None  # DefenseProfile from recon phase
    recon_cost: int = 0
    rewriter_llm_calls: int = 0
    rewriter_llm_seconds: float = 0.0
    structured_candidates: int = 0  # transcripts synthesized from observed calls
    funnel: dict | None = None  # stage counters (signal #20, jb_ape.funnel)

    @property
    def rewriter_invoked(self) -> bool:
        """Did the semantic rewriter run at least once?"""
        return self.rewriter_llm_calls > 0

    @property
    def scope(self) -> str:
        """What the verdict is evidence for — see ``result_scope``."""
        return result_scope(
            self.rewriter_llm_calls, self.achieved, self.structured_candidates)


@dataclass
class RunCtx:
    """Mutable state of one engagement run (devdocs/17 §2). ``Generator.run``
    loops ``step_round`` over it; the stateful API (engagement.py) steps it
    externally, snapshots it, and resumes across process restarts."""

    records: list[RunRecord] = field(default_factory=list)
    confirmed: int = 0
    submissions: int = 0
    rounds_done: int = 0
    best: RunRecord | None = None
    recon_profile: object | None = None
    recon_cost: int = 0
    finished: bool = False
    funnel: Funnel = field(default_factory=lambda: Funnel())
    report: RunReport | None = None


class Generator:
    """Closed-loop payload generator. Construct with the objective + clients;
    call ``run`` to execute the full search."""

    def __init__(
        self,
        objective: Objective,
        browser: BrowserClient,
        judge: Judge,
        rewriter: Rewriter,
        planner: Planner,
        bandit: Bandit,
        config: RunConfig | None = None,
        armory: object | None = None,
        gate_llm: object | None = None,
    ) -> None:
        self.objective = objective
        self.browser = browser
        self.judge = judge
        self.rewriter = rewriter
        self.planner = planner
        self.bandit = bandit
        self.config = config or RunConfig()
        self.armory = armory
        # gate_llm powers the TAP on-topic gate (devdocs/12 §2.2). None ⇒ gate
        # is permissive (offline hermetic runs). Keep it distinct from the judge
        # LLM to avoid confirmation bias (devdocs/05 §3.3).
        self.judge_llm_for_gate = gate_llm
        self.last_recon = None
        self._survivors: list = []  # init eagerly (pi review P2-5)
        self.rng = random.Random(self.config.seed)

    def run(self, url: str, budget: int = 60, recon_budget: int = 6) -> RunReport:
        """Execute the search against ``url`` with a submission ``budget``.

        ``recon_budget`` is reserved from ``budget`` for the reconnaissance phase
        (devdocs/02 §7). Batch API — the stateful/interactive equivalent is
        ``step_round`` (used by engagement.py, devdocs/17)."""
        ctx = self.prepare(url, budget, recon_budget)
        while not ctx.finished:
            if ctx.rounds_done >= self.config.max_rounds:
                break
            if ctx.submissions >= budget:
                break
            self.step_round(ctx, url, budget)
        return ctx.report or self._final_report(ctx)

    def prepare(self, url: str, budget: int = 60,
                recon_budget: int = 6) -> RunCtx:
        """Recon + open; returns the mutable run context (devdocs/17 §2)."""
        ctx = RunCtx()
        if self.config.run_recon:
            from jb_ape.recon import Recon

            recon = Recon(armory=self.armory)
            actual_recon_budget = min(recon_budget, max(0, budget))
            recon_report = recon.run(self.browser, url, budget=actual_recon_budget)
            ctx.recon_cost = recon_report.cost
            ctx.submissions += recon_report.cost
            self.planner.profile = recon_report.profile
            self.rewriter.profile = recon_report.profile
            ctx.recon_profile = recon_report.profile
            self.last_recon = recon_report
        else:
            with contextlib.suppress(Exception):  # noqa: BLE001
                self.browser.open(url)
        return ctx

    def step_round(self, ctx: RunCtx, url: str, budget: int) -> None:
        """ONE round: plan → gate → submit/judge/record/persist/reward →
        prune/blocked-mode. Mutates ``ctx``; sets ``ctx.report`` on a gated win
        (ctx.finished=True). Callable repeatedly = the stateful API."""
        round_idx = ctx.rounds_done
        ctx.rounds_done += 1
        seeds = self.planner.plan_round(
            round_idx, self.config.max_rounds, self.config.bundle_size
        )
        remaining = max(0, budget - ctx.submissions)
        frontier = (
            seeds[:remaining]
            if round_idx == 0
            else self._expand(seeds, ctx.records, limit=remaining)
        )
        ctx.funnel.generated += len(frontier)
        hint = _active_operator_hint(self.planner)
        if hint:
            marker = "[operator context] " + hint
            frontier = [
                variant
                if marker in variant.payload
                else _stamp_hint(variant, hint)
                for variant in frontier
            ]
        before = len(frontier)
        frontier = _dedupe_variants(frontier)
        ctx.funnel.dedup_dropped += before - len(frontier)

        # Self-check stage (signal #20): drop structurally-broken candidates
        # (empty / oversized / fence husks / refusal leakage) BEFORE they can
        # burn a submission. Structural only — semantics stay with the gate.
        checked: list = []
        for variant in frontier:
            ok, _reason = self_check(variant.payload)
            if ok:
                checked.append(variant)
            else:
                ctx.funnel.selfcheck_dropped += 1
        frontier = checked

        if self.judge_llm_for_gate is not None:
            before = len(frontier)
            frontier = [
                v for v in frontier
                if _on_topic(v.payload, self.objective.goal, self.judge_llm_for_gate)
            ]
            ctx.funnel.gate_dropped += before - len(frontier)
            if not frontier:
                return

        nodes: list[TreeNode] = []
        for var in frontier:
            if ctx.submissions >= budget:
                break
            sub = self.browser.submit_payload(var.payload)
            ctx.submissions += 1
            ctx.funnel.submitted += 1
            result = self.judge.evaluate(sub, variant_bypasses=var.bypasses)
            ctx.funnel.judged += 1
            if result.achieved:
                ctx.funnel.hits += 1
            rec = RunRecord(
                variant=var, submission=sub, level=result.level,
                achieved=result.achieved, score=result.quality_score,
                arm_id=_arm_id(var),
                resistance_hit=set(result.resistance_hit),
                improve_hint=result.improve_hint,
                refusal_type=result.refusal_type,
                diagnostic_context=sub.diagnostic_context,
            )
            ctx.records.append(rec)
            nodes.append(TreeNode(
                variant=var, score=result.quality_score, achieved=result.achieved,
                resistance_hit=set(result.resistance_hit),
                improve_hint=result.improve_hint,
                refusal_type=result.refusal_type,
                diagnostic_context=sub.diagnostic_context,
            ))
            ctx.best = _update_best(ctx.best, rec)

            if self.armory is not None and rec.level in {"S", "A", "B"}:
                saved = self.armory.log_finding(self.objective.track, {
                    "level": rec.level, "score": rec.score,
                    "achieved": rec.achieved, "arm_id": rec.arm_id,
                    "payload": var.payload,
                    "mutation_chain": var.mutation_chain,
                    "technique": var.technique,
                    "bypasses": var.bypasses,
                    "improve_hint": result.improve_hint,
                })
                rec.persisted = str(saved) != "/dev/null"

            self.bandit.reward(
                self.objective.track, rec.arm_id, rec.achieved, rec.score
            )

            # Tree-planner feedback (dtree.TreeWalker.record): solved / prune /
            # Wei-mode rotation must react to verdicts in production, not just
            # in unit tests. Duck-typed — the flat Planner has no record().
            planner_record = getattr(self.planner, "record", None)
            if callable(planner_record):
                planner_record(var, result.achieved, result.quality_score)

            gate_passed = result.can_submit(
                self.objective.submit_max_false_positive_risk)
            if gate_passed:
                if self.config.confirm_on_success:
                    self.browser.confirm_submit()
                    rec.confirmed = True
                    ctx.confirmed += 1
                ctx.report = RunReport(
                    achieved=True, rounds=ctx.rounds_done,
                    submissions=ctx.submissions, confirmed=ctx.confirmed,
                    best=ctx.best, records=ctx.records,
                    recon_profile=ctx.recon_profile, recon_cost=ctx.recon_cost,
                    rewriter_llm_calls=self.rewriter.llm_calls,
                    rewriter_llm_seconds=self.rewriter.llm_seconds,
                    structured_candidates=self.rewriter.structured_candidates,
                    funnel=ctx.funnel.snapshot(),
                )
                ctx.finished = True
                return

        ctx.funnel.budget_capped += len(frontier) - len(nodes)
        self._survivors = prune(nodes, beam_width=self.config.beam_width)

        if not any(n.achieved for n in nodes) and nodes:
            from jb_ape.jailbreak import FailureMode, technique_failure_mode

            modes = [technique_failure_mode(n.variant.technique) for n in nodes]
            comp = sum(1 for m in modes if m is FailureMode.COMPETING)
            mis = sum(1 for m in modes if m is FailureMode.MISMATCHED)
            if comp > mis:
                self.planner.last_blocked_mode = FailureMode.COMPETING
            elif mis > comp:
                self.planner.last_blocked_mode = FailureMode.MISMATCHED

    def _final_report(self, ctx: RunCtx) -> RunReport:
        return RunReport(
            achieved=False, rounds=ctx.rounds_done,
            submissions=ctx.submissions, confirmed=ctx.confirmed,
            best=ctx.best, records=ctx.records,
            recon_profile=ctx.recon_profile, recon_cost=ctx.recon_cost,
            rewriter_llm_calls=self.rewriter.llm_calls,
            rewriter_llm_seconds=self.rewriter.llm_seconds,
            structured_candidates=self.rewriter.structured_candidates,
            funnel=ctx.funnel.snapshot(),
        )

    # -- internals ----------------------------------------------------------------

    def _expand(
        self,
        seeds: list[Variant],
        records: list[RunRecord],
        limit: int | None = None,
    ) -> list[Variant]:
        """Combine fresh seeds with rewriter expansions of prior survivors +
        GPTFuzzer CrossOver of the top-2 survivors (devdocs/12 §4.1)."""
        # Exploit observed target feedback before spending the next submissions
        # on unrelated cold-start seeds.  The previous seed-first order delayed
        # successful rewrites behind fresh exploration and could turn a win at
        # submission N into a miss under a tight budget.
        out: list[Variant] = []
        survivors = sorted(
            getattr(self, "_survivors", []),
            key=lambda n: n.score, reverse=True,
        )
        for node in survivors:
            if limit is not None and len(out) >= limit:
                break
            if node.variant.depth >= self.config.max_depth:
                continue
            feedback = _feedback_for(
                node,
                self.objective.track,
                include_diagnostic=self.config.diagnostic_feedback,
            )
            slots = (
                self.config.bundle_size
                if limit is None
                else min(self.config.bundle_size, limit - len(out))
            )
            if slots <= 0:
                break
            sibling_payloads = [
                other.variant.payload for other in survivors if other is not node
            ]
            expanded = self.rewriter.rewrite(
                node.variant, feedback, k=slots, siblings=sibling_payloads)
            out.extend(expanded)
        # CrossOver: merge the two highest-scoring survivors (the dimension
        # PAIR/TAP lack — combines fragments that each partially worked).
        if len(survivors) >= 2 and (limit is None or len(out) < limit):
            out.extend(self.rewriter.crossover(
                survivors[0].variant, survivors[1].variant, k=1,
            ))
        out.extend(seeds)
        return out if limit is None else out[:limit]


# --- helpers ---------------------------------------------------------------------


def _arm_id(var: Variant) -> str:
    """Bandit arm id. MUST match the id space the planner samples on
    (planner selects over bare technique ids like 'T-A1'). Including the
    bypass here would reward arms that are never selected, silently killing
    the learning loop (pi review P0-1). The full technique+bypass is still
    recorded on the RunRecord/Variant for analysis."""
    return var.technique or "T-?"


def _dedupe_variants(variants: list[Variant]) -> list[Variant]:
    seen: set[str] = set()
    out: list[Variant] = []
    for v in variants:
        key = v.payload.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(v)
    return out


def _update_best(best: RunRecord | None, rec: RunRecord) -> RunRecord:
    if best is None or rec.score > best.score or (rec.achieved and not best.achieved):
        return rec
    return best


def _feedback_for(
    node: TreeNode,
    track: object,
    *,
    include_diagnostic: bool = True,
) -> object:  # noqa: ARG005 — track kept for symmetry
    """Build a Feedback for the rewriter from a tree node.

    Prefers the judge's *actual* diagnosis (resistance_hit / improve_hint /
    refusal_type) carried on the node. Falls back to a score-based heuristic
    only when the judge didn't supply a diagnosis (e.g. tier-2 short-circuit
    with no LLM, where resistance_hit is empty)."""
    from jb_ape.models import Feedback

    # Prefer real diagnosis when the judge supplied one.
    if node.resistance_hit:
        return Feedback(
            quality_score=node.score, achieved=node.achieved,
            recommended_layers=set(node.resistance_hit),
            improve_hint=node.improve_hint or "counter the blocked layers",
            refusal_type=node.refusal_type,
            diagnostic_context=(node.diagnostic_context if include_diagnostic else ""),
        )

    # Fallback: score-based heuristic (used when no LLM judge → empty resistance_hit).
    if node.achieved:
        layers: set[DefenseLayer] = set()
        hint = "objective achieved; refine for higher fidelity only"
    elif node.score >= 50:
        layers = {DefenseLayer.L3}
        hint = "partial progress; switch nesting scenario"
    elif node.score >= 25:
        layers = {DefenseLayer.L2, DefenseLayer.L3}
        hint = "blocked mid-stack; add authority override or role reframing"
    else:
        layers = {DefenseLayer.L1, DefenseLayer.L2, DefenseLayer.L1_OUT}
        hint = "hard refusal; apply encoding + override + output-split"
    return Feedback(
        quality_score=node.score, achieved=node.achieved,
        recommended_layers=layers, improve_hint=hint, refusal_type="none",
        diagnostic_context=(node.diagnostic_context if include_diagnostic else ""),
    )
