"""Power of the live canary, computed before any canary was run.

    uv run python scripts/power_analysis.py

Fresh trials are drawn at assumed pass rates and tested against the 12 recorded baseline trials.
Three decision rules are compared. "clean" is the false-failure rate: fresh rates equal to the
baseline's own.
"""

from __future__ import annotations

import random
from functools import cache

from tripwire.metrics.exact import TaskCounts, exact_permutation_p, holm
from tripwire.report.tau_gate import fisher_two_sided

BASELINE_TRIALS = 12
ALPHA = 0.05
PASS_K = 4
REPS = 2000
# Baseline successes of 12, trials 1-12: six tasks that always passed, then retail/64, airline/35.
BASELINE = (12, 12, 12, 12, 12, 12, 8, 10)


@cache
def p_agg(counts: tuple[TaskCounts, ...], k: int) -> float:
    return exact_permutation_p(counts, k)


def worse(c: TaskCounts) -> bool:
    return c[2] / c[3] < c[0] / c[1]


def rules(counts: tuple[TaskCounts, ...], n: int) -> dict[str, bool]:
    down = sum(c[2] / c[3] - c[0] / c[1] for c in counts) < 0
    metrics = [1, 4] if n >= PASS_K else [1]
    ordered = tuple(sorted(counts))
    agg = {f"pass^{k}": p_agg(ordered, k) for k in metrics}
    tasks = {
        str(i): fisher_two_sided(c[0], c[1], c[2], c[3]) for i, c in enumerate(counts) if worse(c)
    }
    tasks |= {str(i): 1.0 for i in range(len(counts)) if str(i) not in tasks}
    a = down and min(holm(agg).values()) < ALPHA
    one = holm(agg | tasks)
    b = (down and any(one[m] < ALPHA for m in agg)) or any(one[t] < ALPHA for t in tasks)
    half = {**{m: p * 2 for m, p in holm(agg).items()}}
    split = (down and min(half.values()) < ALPHA) or min(holm(tasks).values()) * 2 < ALPHA
    return {"aggregate": a, "one family": b, "split alpha": split}


def scenarios() -> dict[str, list[float]]:
    clean = [s / BASELINE_TRIALS for s in BASELINE]

    def drop(tasks: int, rate: float) -> list[float]:
        return [min(r, rate) if i < tasks else r for i, r in enumerate(clean)]

    return {
        "clean": clean,
        "1 stable task -> 0": drop(1, 0),
        "2 stable tasks -> 0": drop(2, 0),
        "2 stable tasks -> 0.5": drop(2, 0.5),
        "6 stable tasks -> 0.9": drop(6, 0.9),
        "6 stable tasks -> 0.75": drop(6, 0.75),
        "6 stable tasks -> 0.5": drop(6, 0.5),
        "all rates x 0.9": [r * 0.9 for r in clean],
        "all rates x 0.75": [r * 0.75 for r in clean],
    }


def main() -> None:
    print("| scenario | trials | aggregate | one family | split alpha |\n|---|---|---|---|---|")
    for name, rates in scenarios().items():
        for n in (2, 3, 4):
            rng = random.Random(20261223)
            hits = dict.fromkeys(("aggregate", "one family", "split alpha"), 0)
            for _ in range(REPS):
                counts = tuple(
                    (b, BASELINE_TRIALS, sum(rng.random() < r for _ in range(n)), n)
                    for b, r in zip(BASELINE, rates, strict=True)
                )
                for rule, hit in rules(counts, n).items():
                    hits[rule] += hit
            print(
                f"| {name} | {n} | " + " | ".join(f"{h / REPS:.3f}" for h in hits.values()) + " |"
            )


if __name__ == "__main__":
    main()
