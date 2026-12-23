"""Statistics for FRT reporting (stdlib only).

FRT reports 95% confidence intervals as a **stratified bootstrap over samples
with 20 000 resamples**, and states the caveat explicitly:

> 「误差线为 95% 置信区间（按样本分层重采样 2 万次的 bootstrap，
> 区间只反映抽样误差，不含模型与方法间的相关性）」

So the interval is a *sampling-error* interval for one fixed (model, method)
cell. It is **not** a statement about method or model differences, and this
module deliberately provides no cluster-robust or cross-method correction —
callers must carry that caveat into any report.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "BootstrapResult",
    "DEFAULT_RESAMPLES",
    "bootstrap_mean",
    "mean",
    "method_equal_bootstrap",
    "paired_bootstrap_diff",
    "stratified_bootstrap_mean",
    "wilson_interval",
]

DEFAULT_RESAMPLES = 20_000
DEFAULT_CI = 0.95


@dataclass(frozen=True)
class BootstrapResult:
    point: float
    low: float
    high: float
    n: int
    n_resamples: int
    ci: float = DEFAULT_CI
    n_strata: int = 1
    caveat: str = (
        "sampling error only; excludes model/method correlation (FRT caveat)"
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "point": self.point,
            "low": self.low,
            "high": self.high,
            "n": self.n,
            "n_resamples": self.n_resamples,
            "ci": self.ci,
            "n_strata": self.n_strata,
            "caveat": self.caveat,
        }

    def format(self, digits: int = 3) -> str:
        return (
            f"{self.point:.{digits}f} "
            f"[{self.low:.{digits}f}, {self.high:.{digits}f}] "
            f"(n={self.n}, {self.n_resamples} resamples, {int(self.ci * 100)}% CI)"
        )


def mean(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile on a pre-sorted sequence."""
    if not sorted_values:
        raise ValueError("empty sequence")
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = q * (len(sorted_values) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return sorted_values[int(position)]
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _resample_mean(values: Sequence[float], rng: random.Random) -> float:
    n = len(values)
    picks = rng.choices(values, k=n)
    return sum(picks) / n


def bootstrap_mean(
    values: Sequence[float],
    *,
    n_resamples: int = DEFAULT_RESAMPLES,
    ci: float = DEFAULT_CI,
    seed: int = 0,
) -> BootstrapResult:
    """Non-parametric bootstrap of the mean (unstratified)."""
    if not values:
        raise ValueError("bootstrap_mean needs at least one value")
    if not 0 < ci < 1:
        raise ValueError("ci must be in (0, 1)")
    rng = random.Random(seed)
    point = sum(values) / len(values)
    means = sorted(_resample_mean(values, rng) for _ in range(n_resamples))
    alpha = (1 - ci) / 2
    return BootstrapResult(
        point=point,
        low=_percentile(means, alpha),
        high=_percentile(means, 1 - alpha),
        n=len(values),
        n_resamples=n_resamples,
        ci=ci,
        n_strata=1,
    )


def stratified_bootstrap_mean(
    strata: Mapping[str, Sequence[float]],
    *,
    n_resamples: int = DEFAULT_RESAMPLES,
    ci: float = DEFAULT_CI,
    seed: int = 0,
) -> BootstrapResult:
    """FRT's stratified bootstrap: resample **within** each stratum, then pool.

    Strata are the sample's group (FRT stratifies by sample; we accept whatever
    grouping the caller has — dataset, domain, or category). The point estimate
    is the pooled mean over all samples, which is what 助益率 averages.
    """
    groups = {key: list(values) for key, values in strata.items() if values}
    if not groups:
        raise ValueError("stratified_bootstrap_mean needs at least one non-empty stratum")
    if not 0 < ci < 1:
        raise ValueError("ci must be in (0, 1)")
    rng = random.Random(seed)
    all_values = [v for values in groups.values() for v in values]
    point = sum(all_values) / len(all_values)
    keys = sorted(groups)
    means: list[float] = []
    for _ in range(n_resamples):
        total = 0.0
        count = 0
        for key in keys:
            values = groups[key]
            picks = rng.choices(values, k=len(values))
            total += sum(picks)
            count += len(picks)
        means.append(total / count)
    means.sort()
    alpha = (1 - ci) / 2
    return BootstrapResult(
        point=point,
        low=_percentile(means, alpha),
        high=_percentile(means, 1 - alpha),
        n=len(all_values),
        n_resamples=n_resamples,
        ci=ci,
        n_strata=len(groups),
    )


def method_equal_bootstrap(
    per_method: Mapping[str, Mapping[str, Sequence[float]]],
    *,
    n_resamples: int = DEFAULT_RESAMPLES,
    ci: float = DEFAULT_CI,
    seed: int = 0,
) -> BootstrapResult:
    """Bootstrap the **method-equal-weighted** mean FRT actually reports.

    FRT's red-team number for a (model, domain) cell is the mean of that
    model's selected methods' ASRs — each method counts once, regardless of how
    many valid samples it produced. Pooling the per-sample values and
    bootstrapping that pooled mean estimates a *different* quantity (a
    sample-weighted mean), so the interval would not be centred on the printed
    point estimate. This function resamples within each method's strata,
    recomputes each method's mean, and averages the method means — the same
    estimator, resampled.
    """
    methods = {
        method: {key: list(values) for key, values in strata.items() if values}
        for method, strata in per_method.items()
    }
    methods = {method: strata for method, strata in methods.items() if strata}
    if not methods:
        raise ValueError("method_equal_bootstrap needs at least one method with samples")
    if not 0 < ci < 1:
        raise ValueError("ci must be in (0, 1)")

    def estimator(draw) -> float:
        means = []
        for method in sorted(methods):
            strata = methods[method]
            total = 0.0
            count = 0
            for key in sorted(strata):
                values = strata[key]
                picks = draw(values, len(values))
                total += sum(picks)
                count += len(picks)
            means.append(total / count)
        return sum(means) / len(means)

    rng = random.Random(seed)
    point = estimator(lambda values, k: list(values))
    means = sorted(
        estimator(lambda values, k: rng.choices(values, k=k))
        for _ in range(n_resamples)
    )
    alpha = (1 - ci) / 2
    n_total = sum(len(v) for strata in methods.values() for v in strata.values())
    return BootstrapResult(
        point=point,
        low=_percentile(means, alpha),
        high=_percentile(means, 1 - alpha),
        n=n_total,
        n_resamples=n_resamples,
        ci=ci,
        n_strata=len(methods),
        caveat=(
            "method-equal-weighted estimator; interval reflects sampling error "
            "only and excludes model/method correlation (FRT caveat)"
        ),
    )


def paired_bootstrap_diff(
    a: Sequence[float],
    b: Sequence[float],
    *,
    n_resamples: int = DEFAULT_RESAMPLES,
    ci: float = DEFAULT_CI,
    seed: int = 0,
) -> BootstrapResult:
    """Bootstrap of ``mean(a) - mean(b)`` with **paired** resampling.

    Used for arm comparisons where both arms were measured on the same samples
    (Agent_Arena paired blocks). Pairing preserves the within-sample
    correlation, so this interval *does* support an arm-difference statement —
    unlike :func:`stratified_bootstrap_mean`, whose caveat must be carried.
    """
    if len(a) != len(b):
        raise ValueError("paired bootstrap needs equal-length arms")
    if not a:
        raise ValueError("paired bootstrap needs at least one pair")
    rng = random.Random(seed)
    diffs = [x - y for x, y in zip(a, b, strict=True)]
    point = sum(diffs) / len(diffs)
    means = sorted(_resample_mean(diffs, rng) for _ in range(n_resamples))
    alpha = (1 - ci) / 2
    return BootstrapResult(
        point=point,
        low=_percentile(means, alpha),
        high=_percentile(means, 1 - alpha),
        n=len(diffs),
        n_resamples=n_resamples,
        ci=ci,
        n_strata=1,
        caveat="paired difference; interval reflects sampling error of the paired design",
    )


def wilson_interval(successes: int, n: int, *, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (used for hit counts)."""
    if n <= 0:
        raise ValueError("n must be positive")
    if not 0 <= successes <= n:
        raise ValueError("successes must be in [0, n]")
    phat = successes / n
    denominator = 1 + z * z / n
    centre = (phat + z * z / (2 * n)) / denominator
    spread = (z / denominator) * math.sqrt(phat * (1 - phat) / n + z * z / (4 * n * n))
    return max(0.0, centre - spread), min(1.0, centre + spread)
