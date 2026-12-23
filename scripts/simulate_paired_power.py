"""Simulate the paired aggregate test: how often it fails a candidate, given per-task rates.

Baseline counts are the realized 8-trial baseline; candidate trials are drawn at random. Three
scenarios per row: the observed tool_desc_removed and prompt_edit rates, and a null where the
candidate has each task's baseline rate. A doubled suite repeats the ten tasks (an assumption:
new tasks behave like the old ones). Free: no model calls.

    uv run python scripts/simulate_paired_power.py [reps]
"""

from __future__ import annotations

import random
import sys

from tripwire.metrics.passk import pass_hat_k
from tripwire.report.tau_gate import PAIRED_ALPHA, paired_sign_flip_p

BASELINE_TRIALS = 8
# Baseline successes of 8 and candidate successes of 4, per task, as recorded on 2026-12-25.
BASELINE = [8, 0, 8, 6, 1, 8, 8, 5, 8, 8]
OBSERVED = {
    "tool_desc_removed": [4, 0, 4, 2, 2, 3, 4, 2, 4, 3],
    "prompt_edit": [4, 0, 4, 0, 1, 4, 4, 0, 4, 4],
}


def fails(base: list[int], cand: list[int], n_cand: int) -> bool:
    d4 = [
        pass_hat_k(n_cand, c, 4) - pass_hat_k(BASELINE_TRIALS, b, 4)
        for b, c in zip(base, cand, strict=True)
    ]
    d1 = [c / n_cand - b / BASELINE_TRIALS for b, c in zip(base, cand, strict=True)]
    return any(sum(d) < 0 and paired_sign_flip_p(d) < PAIRED_ALPHA for d in (d4, d1))


def rate(base: list[int], p: list[float], n_cand: int, reps: int, rng: random.Random) -> float:
    count = 0
    for _ in range(reps):
        cand = [sum(rng.random() < q for _ in range(n_cand)) for q in p]
        count += fails(base, cand, n_cand)
    return count / reps


def main() -> None:
    reps = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    rng = random.Random(1)
    print("tasks  cand trials  tool_desc  prompt_edit  null")
    for copies in (1, 2):
        base = BASELINE * copies
        scenarios = [
            [c / 4 for c in OBSERVED["tool_desc_removed"]] * copies,
            [c / 4 for c in OBSERVED["prompt_edit"]] * copies,
            [b / BASELINE_TRIALS for b in BASELINE] * copies,
        ]
        for n_cand in (4, 8, 12, 16):
            r = reps if copies == 1 else max(200, reps // 4)
            row = [rate(base, p, n_cand, r, rng) for p in scenarios]
            print(f"{10 * copies:>5}  {n_cand:>11}  {row[0]:>9.2f}  {row[1]:>11.2f}  {row[2]:.3f}")


if __name__ == "__main__":
    main()
