"""Exact tests for the live canary lane: the ADR-0007 stratified permutation test computed by
convolution instead of sampling, and Holm's correction.

Each task is a stratum. Under "nothing changed" the baseline and fresh trials of one task are
exchangeable, so the fresh side's success count is hypergeometric given the task's totals. Tasks
are independent, so the null distribution of the summed per-task delta is the convolution of the
per-task ones. No sampling, so no seed and no Monte Carlo noise in the p-value.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from math import comb

from tripwire.metrics.passk import pass_hat_k

type TaskCounts = tuple[int, int, int, int]  # baseline successes, trials; fresh successes, trials

_DIGITS = 9  # sums that differ only by float error are one outcome


def _tails(counts: Sequence[TaskCounts], k: int) -> tuple[float, float]:
    """The chance of a change in pass^k at least this low, and at least this high."""
    observed = 0.0
    null: dict[float, float] = {0.0: 1.0}
    for bs, bn, cs, cn in counts:
        observed += pass_hat_k(cn, cs, k) - pass_hat_k(bn, bs, k)
        s, total = bs + cs, bn + cn
        step = [
            (
                pass_hat_k(cn, c, k) - pass_hat_k(bn, s - c, k),
                comb(s, c) * comb(total - s, cn - c) / comb(total, cn),
            )
            for c in range(max(0, s - bn), min(cn, s) + 1)
        ]
        following: dict[float, float] = defaultdict(float)
        for value, weight in null.items():
            for delta, prob in step:
                following[round(value + delta, _DIGITS)] += weight * prob
        null = following
    slack = 10.0 ** (1 - _DIGITS) * max(1, len(counts))
    lower = sum(p for v, p in null.items() if v <= observed + slack)
    upper = sum(p for v, p in null.items() if v >= observed - slack)
    return min(1.0, lower), min(1.0, upper)


def exact_permutation_p(counts: Sequence[TaskCounts], k: int) -> float:
    """Two-sided p-value of the mean per-task change in pass^k, twice the smaller tail."""
    return min(1.0, 2 * min(_tails(counts, k)))


def exact_drop_p(counts: Sequence[TaskCounts], k: int) -> float:
    """One-sided p-value: small only when the fresh side is worse."""
    return _tails(counts, k)[0]


def holm(p_values: Mapping[str, float]) -> dict[str, float]:
    """Holm-Bonferroni adjusted p-values. Rejecting every adjusted p below alpha keeps the chance
    of any false rejection in the family at or below alpha, whatever the dependence."""
    adjusted: dict[str, float] = {}
    running = 0.0
    ordered = sorted(p_values.items(), key=lambda item: item[1])
    for rank, (name, p) in enumerate(ordered):
        running = max(running, min(1.0, (len(ordered) - rank) * p))
        adjusted[name] = running
    return adjusted
