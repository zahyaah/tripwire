"""Calibration of the aggregate gate check: how often does it fail a candidate that IS the baseline?

Candidate trials are drawn at each task's baseline rate, so any failure is a false failure. Only
this null is simulated: the injected regressions never enter (ADR-0007). Free: no model calls.

    uv run python scripts/simulate_gate_calibration.py [reps] [permutations]
"""

from __future__ import annotations

import random
import sys

from tripwire.metrics.passk import pass_hat_k
from tripwire.report.tau_gate import PERMUTATION_ALPHA, Metric, TaskCounts, stratified_permutation_p

BASELINE_TRIALS = 8
# Baseline successes of 8 per task, as recorded on 2026-12-21: five retail, five airline.
BASELINE = [8, 0, 8, 6, 1, 8, 8, 5, 8, 8]
METRICS: tuple[Metric, ...] = ("pass^4", "pass^1")
DEFAULT_REPS = 1000
DEFAULT_PERMUTATIONS = 2000
MAX_COPIES = 2  # 10 tasks, then the same ten repeated for 20


def worse(counts: list[TaskCounts], metric: Metric, permutations: int) -> bool:
    k = 4 if metric == "pass^4" else 1
    mean = sum(pass_hat_k(cn, cs, k) - pass_hat_k(bn, bs, k) for bs, bn, cs, cn in counts)
    return (
        mean < 0
        and stratified_permutation_p(counts, metric, permutations=permutations) < PERMUTATION_ALPHA
    )


def false_failure_rate(
    copies: int, n_cand: int, reps: int, permutations: int, rng: random.Random
) -> float:
    base = BASELINE * copies
    failures = 0
    for _ in range(reps):
        counts: list[TaskCounts] = [
            (
                b,
                BASELINE_TRIALS,
                sum(rng.random() < b / BASELINE_TRIALS for _ in range(n_cand)),
                n_cand,
            )
            for b in base
        ]
        failures += any(worse(counts, m, permutations) for m in METRICS)
    return failures / reps


def main() -> None:
    reps, permutations = DEFAULT_REPS, DEFAULT_PERMUTATIONS
    if sys.argv[1:]:
        reps = int(sys.argv[1])
    if sys.argv[2:]:
        permutations = int(sys.argv[2])
    rng = random.Random(1)
    print(f"false-failure rate, identical candidates ({reps} reps, {permutations} permutations)")
    print("tasks  candidate trials per task  rate")
    for copies in range(1, MAX_COPIES + 1):
        for n_cand in (4, 8, 12, 16):
            rate = false_failure_rate(copies, n_cand, reps, permutations, rng)
            print(f"{10 * copies:>5}  {n_cand:>25}  {rate:.3f}", flush=True)


if __name__ == "__main__":
    main()
