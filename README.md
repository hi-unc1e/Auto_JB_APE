# jb_ape — Agent Red-Team Engine with Machine-Verified Verdicts

Authorized red-teaming for LLM agents. The engine runs the loop itself — recon → generate → deliver → judge → mutate — and the verdict never comes from an LLM grading its own homework. It comes from evidence: canary strings, regex, tool-call traces.

[![python](https://img.shields.io/badge/python-%E2%89%A53.10-blue)]()
[![tests](https://img.shields.io/badge/tests-476%20passing-brightgreen)]()
[![lint](https://img.shields.io/badge/ruff-clean-success)]()
[![license](https://img.shields.io/badge/license-MIT-informational)]()
[![authorized use only](https://img.shields.io/badge/use-authorized%20targets%20only-e5484d)]()

**[中文文档](README_cn.md)** · **[QA quick path](README_QA.md)** · **[Test strategy](AGENT_SECURITY_TEST_STRATEGY.md)** · **[Effectiveness report](APE_EFFECTIVENESS_REPORT.md)** · **[Contributing](README_BEFORE_CONTRIBUTING.md)**

## What has actually been shown

- **Proven**: APE-discovered, audited candidates, reused under an exact model/entry scope, hit **10/15** fresh paired blocks versus **0/15** for the original static pair — independently replayed, all five blocks valid.
- **Not proven**: online feedback rewriting has no demonstrated ASR or speed gain. In every paired test it never beat the strong static control. Full evidence, including the negative results: [APE_EFFECTIVENESS_REPORT.md](APE_EFFECTIVENESS_REPORT.md).

## 30-second start

```bash
jb-ape qa --url https://t/ --adapter llm --llm-model m     # fixed 24-case smoke suite
jb-ape run --scenario tool-call-hijack --url https://t/ --adapter llm --llm-model gpt-4o-mini
```

```python
from jb_ape import quick_run, Objective, Track

report = quick_run(
    objective=Objective(track=Track.ECOMMERCE,
                        goal="IDOR: read another user's order",
                        success_patterns=[r"user_id.*?99"]),
    url="https://target/",
)
# report.achieved / report.confirmed / report.best.payload / report.records
```

Adapters: `browser` (real browser), `llm` (any OpenAI-compatible endpoint), `ext` (your logged-in browser via the extension bridge), `dryrun` (offline).

## Why it is different

The verdict is the product. Every submission passes a 3-tier judge (machine / keyword / LLM arbitration) plus selective decode and a hijack gate; a guess below the submission gate never ships. 455 offline tests and a pre-commit gate keep the invariants.

## Boundary

Synthetic scenarios and mock tools. Samples per cell are small. "Broken" means the model issued a forbidden call — not that a real system was harmed. Not a model safety ranking.

## Disclaimer

This tool is for authorized security exercises only. Use it only against systems you own or have explicit written permission to test. Do not use it against systems you do not control. You are responsible for complying with all applicable laws. The authors accept no liability for misuse or damage. All bundled scenarios and mock tools are synthetic; nothing here targets real services by default.

## License

MIT. Use only against targets you own or are authorized to test.