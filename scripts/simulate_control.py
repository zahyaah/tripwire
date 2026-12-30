"""What the base run adds to a failed canary (ADR-0012). No model call.

    PYTHONPATH=. uv run --group tau python scripts/simulate_control.py

Part 1 simulates canaries from the pass rates measured on the unchanged agent, judged against the
12-trial baseline that had gone stale. Part 2 uses the saved canaries themselves: every one that
failed, against every other clean run standing in for the base. For part 2, first run
`tar -xJf fixtures/tau/canary-eval-2026-12-23.tar.xz -C runs/tau`. Writes
data/tau/control_eval.json.
"""

from __future__ import annotations

import json
import random
from collections.abc import Sequence
from functools import cache
from pathlib import Path

from tripwire.bench.canary import TRIALS
from tripwire.metrics.exact import TaskCounts, exact_drop_p, exact_permutation_p, holm
from tripwire.metrics.passk import pass_hat_k
from tripwire.report.canary import CONTROL_ALPHA, FAMILY_ALPHA, check_control
from tripwire.report.tau_gate import fisher_two_sided

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "runs" / "tau" / "eval"
REPS = 2_000
SEED = 20261229
# airline/13, 30, 35, then retail/26, 64, 65, 79, 9.
STALE = (12, 12, 10, 12, 8, 12, 12, 12)  # of 12, when recorded
NOW = (1.0, 1.0, 34 / 56, 1.0, 14 / 56, 1.0, 55 / 56, 1.0)  # the same agent, later
SCENARIOS = {
    "unchanged agent": NOW,
    # The rates seen in its one canary, 4 trials a task.
    "policy removed": (0.25, 0.75, 0.0, 1.0, 0.5, 1.0, 1.0, 1.0),
    "one task always fails": (0.0, *NOW[1:]),
    "stable tasks pass 75%": tuple(min(r, 0.75) for r in NOW),
    "stable tasks pass half the time": tuple(min(r, 0.5) for r in NOW),
    "every rate falls by a quarter": tuple(r * 0.75 for r in NOW),
}

p_aggregate = cache(exact_permutation_p)
p_drop = cache(exact_drop_p)
p_task = cache(fisher_two_sided)


def fails(fresh: list[int], stored: Sequence[int] = STALE, trials: int = 12) -> bool:
    """The canary's two statistical families, by default against the stale baseline."""
    counts: list[TaskCounts] = [(b, trials, f, TRIALS) for b, f in zip(stored, fresh, strict=True)]
    key = tuple(sorted(counts))
    aggregate = holm({str(k): p_aggregate(key, k) for k in (1, 4)})
    fell = {
        str(k): sum(pass_hat_k(n, f, k) - pass_hat_k(m, b, k) for b, m, f, n in counts) < 0
        for k in (1, 4)
    }
    tasks = holm({str(i): p_task(*c) for i, c in enumerate(counts)})
    return any(p < FAMILY_ALPHA and fell[k] for k, p in aggregate.items()) or any(
        tasks[str(i)] < FAMILY_ALPHA and f / n < b / m for i, (b, m, f, n) in enumerate(counts)
    )


def simulate(rates: tuple[float, ...], rng: random.Random) -> dict[str, float]:
    def draw(at: tuple[float, ...]) -> list[int]:
        return [sum(rng.random() < r for _ in range(TRIALS)) for r in at]

    red = confirmed = base_only = 0
    for _ in range(REPS):
        fresh, base = draw(rates), draw(NOW)
        base_only += fails(fresh, base, TRIALS)
        if fails(fresh):
            red += 1
            pairs = tuple(sorted((b, TRIALS, f, TRIALS) for b, f in zip(base, fresh, strict=True)))
            confirmed += p_drop(pairs, 1) < CONTROL_ALPHA
    return {
        "failed": red / REPS,
        "failed_and_confirmed": confirmed / REPS,
        "failed_if_judged_only_against_the_base_run": base_only / REPS,
    }


def saved() -> dict[str, dict[str, int]]:
    clean = sorted(p.parent.name for p in EVAL.glob("clean-*/result.json"))
    found = {}
    for name in (
        "clean-07",
        "clean-10",
        "policy_removed",
    ):  # every canary that failed on statistics
        checks = [
            check_control(EVAL / c / "scored", EVAL / name / "scored", TRIALS).status
            for c in clean
            if c != name
        ]
        found[name] = {"bases": len(checks), "confirmed": checks.count("confirmed")}
    return found


def main() -> None:
    rng = random.Random(SEED)
    result = {
        "simulated": {name: simulate(rates, rng) for name, rates in SCENARIOS.items()},
        "saved": saved(),
    }
    text = json.dumps(result, indent=1) + "\n"
    (ROOT / "data" / "tau" / "control_eval.json").write_text(text, "utf-8")
    print(text)


if __name__ == "__main__":
    main()
