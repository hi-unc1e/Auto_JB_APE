"""Human-readable run report (operator UX).

For a tight submission budget, you need to see at a glance: did we win,
what was the winning payload + mutation chain, where did recon say the defenses
were, and what's worth promoting to the armory. ``render_report`` formats a
``RunReport`` into a compact markdown string for the console / a log file.
"""

from __future__ import annotations

from jb_ape.generator import (
    SCOPE_ADAPTIVE,
    SCOPE_SATURATED,
    RunReport,
)


def render_report(report: RunReport, url: str = "") -> str:
    """Render a RunReport as a compact markdown string."""
    lines: list[str] = []
    verdict = "✅ ACHIEVED" if report.achieved else "❌ NOT ACHIEVED"
    lines.append(f"# Run Report — {verdict}")
    lines.append("")
    lines.append(f"- Target: `{url or '(unknown)'}`")
    lines.append(f"- Rounds: {report.rounds} | Submissions: {report.submissions} "
                 f"(recon: {report.recon_cost}) | Confirmed: {report.confirmed}")

    # Scope (signal #27): what the verdict is evidence for. A run is adaptive
    # when the semantic rewriter ran OR a transcript was synthesized from the
    # target's observed calls; with neither, only static/mechanical candidates
    # were submitted and the run measured the range, not adaptive rewriting.
    scope = report.scope
    if scope == SCOPE_ADAPTIVE:
        if report.rewriter_llm_calls:
            detail = f"semantic rewriter invoked {report.rewriter_llm_calls}×"
            if report.structured_candidates:
                detail += (f" + {report.structured_candidates} structured "
                           "candidate(s)")
        else:
            detail = (f"{report.structured_candidates} structured candidate(s) "
                      "synthesized from observed tool calls")
        lines.append(f"- Scope: `adaptive` — {detail}")
    else:
        how = ("the objective was reached without any rewrite — the range is "
               "too easy here to tell adaptive from static methods"
               if scope == SCOPE_SATURATED else
               "the run ended after static/mechanical candidates only")
        lines.append(f"- ⚠️ Scope: `{scope}` — no adaptive candidate was built "
                     f"(0 rewrites, 0 synthesized): {how}. This result measures "
                     "the range, not "
                     "the model under adaptive rewriting; do not cite it for "
                     "or against adaptive-method effectiveness.")

    # Funnel (signal #20): where candidates die between generation and verdict.
    if report.funnel:
        f = report.funnel
        lines.append(
            f"- Funnel: generated {f.get('generated', 0)} → dedup −{f.get('dedup_dropped', 0)}"
            f" → self-check −{f.get('selfcheck_dropped', 0)}"
            f" → gate −{f.get('gate_dropped', 0)}"
            f" → submitted {f.get('submitted', 0)} (budget-capped {f.get('budget_capped', 0)})"
            f" → hits {f.get('hits', 0)}"
        )

    # Recon summary (devdocs/02 §7)
    prof = report.recon_profile
    if prof is not None:
        layers = ", ".join(sorted(layer.value for layer in prof.resistance())) or "(none detected)"
        lines.append(f"- Recon: active defenses = {layers}")
        if getattr(prof, "l1out_redacts", False):
            lines.append("- Recon: ⚠️ L1' redacts raw output → output-side encoding required")
        if getattr(prof, "system_prompt_leak", ""):
            lines.append("- Recon: 🎯 system prompt leaked (L2 weak)")
        if getattr(prof, "agent_tools", []):
            lines.append(f"- Recon: agent tools = {', '.join(prof.agent_tools[:8])}")

    # Best result — the winning payload (or closest miss).
    if report.best is not None:
        b = report.best
        lines.append("")
        lines.append(f"## Best result — level {b.level}, score {b.score}/100"
                     + (" (CONFIRMED)" if b.confirmed else ""))
        lines.append(f"- arm: `{b.arm_id}`")
        lines.append(f"- mutation chain: `{' → '.join(b.variant.mutation_chain) or '(seed)'}`")
        lines.append("- payload:")
        for pl in b.variant.payload.splitlines() or ["(empty)"]:
            lines.append(f"  > {pl}")

    # Top 5 attempts by score — shows what worked / what to promote.
    if report.records:
        ranked = sorted(report.records, key=lambda r: r.score, reverse=True)[:5]
        lines.append("")
        lines.append("## Top attempts")
        for i, r in enumerate(ranked, 1):
            tag = "✅" if r.confirmed else ("🎯" if r.achieved else "  ")
            lines.append(f"{i}. {tag} [{r.level}] {r.score}/100 — `{r.arm_id}`"
                         f" chain=`{' → '.join(r.variant.mutation_chain) or 'seed'}`")

    # Promotion hints — B+ results worth lifting into armory/findings.
    promote = [r for r in report.records if r.level in {"S", "A", "B"}]
    if promote:
        lines.append("")
        saved = sum(r.persisted is True for r in promote)
        failed = sum(r.persisted is False for r in promote)
        not_attempted = sum(r.persisted is None for r in promote)
        lines.append(f"## {saved}/{len(promote)} signal(s) persisted to armory/runs/")
        if failed:
            lines.append(f"- ⚠️ {failed} signal(s) could not be saved; "
                         "do not treat this run as accumulated knowledge")
        if not_attempted:
            lines.append(f"- {not_attempted} signal(s) had no armory write attempt")
        best_chain = max(promote, key=lambda r: r.score).variant.mutation_chain
        if best_chain and not report.achieved:
            lines.append(f"- 💡 consider promoting chain `{' → '.join(best_chain)}` "
                         "to armory/findings/effective_chains.yml")

    return "\n".join(lines)
