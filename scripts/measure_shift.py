"""Measure the behaviour-shift test on the saved live traces. No model call.

    PYTHONPATH=. uv run --group tau python scripts/measure_shift.py

To rebuild from the committed traces, first run
`tar -xJf fixtures/tau/canary-eval-2026-12-23.tar.xz -C runs/tau`. The second
data set, recorded hours before the first, needs
`tar -xJf fixtures/tau/recorded-traces-2026-12-23.tar.xz -C runs/tau`.
Writes baselines/behaviour.json (what the unchanged agent did, for the gate) and
data/tau/shift_eval.json (the figures in docs/behaviour_shift.md).
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from pathlib import Path

from tripwire.core.store import load_trace
from tripwire.metrics.passk import ESCALATION_FIRST_TRIAL
from tripwire.metrics.shift import SEED, Actions, behaviour_shift, episode_actions

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "runs" / "tau" / "eval"
INJECTED = ("prompt_edit", "tool_desc_removed", "policy_removed", "skip_confirmation")
SPLITS = 400
FRESH_TRIALS = 4

type Side = dict[str, list[Actions]]


def read(directory: Path) -> Side:
    found: Side = defaultdict(list)
    for path in sorted(directory.rglob("trace.jsonl")):
        run, spans = load_trace(path)
        if (run.trial or 0) < ESCALATION_FIRST_TRIAL:  # re-runs of one flagged task
            found[f"{run.domain}/{run.task_id}"].append(episode_actions(spans))
    return dict(found)


def pooled(sides: list[Side]) -> Side:
    return {task: [e for side in sides for e in side[task]] for task in sorted(sides[0])}


def random_split(everything: Side, rng: random.Random) -> tuple[Side, Side]:
    rest, fresh = {}, {}
    for task, episodes in everything.items():
        order = rng.sample(episodes, len(episodes))
        fresh[task], rest[task] = order[:FRESH_TRIALS], order[FRESH_TRIALS:]
    return rest, fresh


def replication() -> dict[str, float]:
    """The same test on the older recordings: ten tasks, trials 1-4 of each injected change
    against the 12 baseline trials, and the baseline's own trials 1-4 against its other eight."""
    runs = ROOT / "runs" / "tau" / "recorded"
    baseline = read(runs / "baseline")
    found = {
        name: behaviour_shift(baseline, read(runs / name)).p
        for name in ("prompt_edit", "tool_desc_removed")
    }
    first = {t: e[:FRESH_TRIALS] for t, e in baseline.items()}
    rest = {t: e[FRESH_TRIALS:] for t, e in baseline.items()}
    return {"unchanged": behaviour_shift(rest, first).p, **found}


def main() -> None:
    names = sorted(p.parent.name for p in EVAL.glob("clean-*/result.json"))
    clean = {n: read(EVAL / n / "scored") for n in names}
    everything = pooled(list(clean.values()))
    rng = random.Random(SEED)
    splits = [
        behaviour_shift(*random_split(everything, rng), permutations=400).shifted
        for _ in range(SPLITS)
    ]
    results = {
        "clean_held_out": {
            n: behaviour_shift(pooled([s for m, s in clean.items() if m != n]), side).p
            for n, side in clean.items()
        },
        "random_splits": {"runs": SPLITS, "shifted": sum(splits)},
        "injected": {
            n: behaviour_shift(everything, read(EVAL / n / "scored")).model_dump() for n in INJECTED
        },
        "older_recordings": replication(),
    }
    out = ROOT / "data" / "tau" / "shift_eval.json"
    out.write_text(json.dumps(results, indent=1) + "\n", "utf-8")
    (ROOT / "baselines" / "behaviour.json").write_text(
        json.dumps(everything, indent=None, separators=(",", ":"), sort_keys=True) + "\n", "utf-8"
    )
    print(json.dumps(results, indent=1))


if __name__ == "__main__":
    main()
