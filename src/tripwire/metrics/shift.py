"""Did the agent start to act differently? A test on what it does, not on whether it passes.

Pass or fail is one bit per episode, so a small canary misses most changes. The tool calls say far
more. Each episode becomes a bag of actions: every tool call with its arguments, plus the number
of messages to the user. Two episodes are as far apart as their bags differ (1 - Jaccard overlap,
counting repeats). Per task, the energy distance compares baseline episodes with fresh ones, and
the statistic is its sum over tasks.

The null distribution relabels episodes within each task, as in ADR-0007, so the false-alarm rate
is held at alpha whatever the distances look like. A shift means "different", not "worse": it is a
reason to read the diff, and it never blocks (ADR-0011).
"""

from __future__ import annotations

import json
import random
from collections import Counter
from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict

from tripwire.core.records import ModelCallSpan, Span, ToolCallSpan

ALPHA = 0.05
PERMUTATIONS = 2_000
SEED = 20261229
MESSAGE = "message"

type Actions = dict[str, int]  # an action, and how many times the episode did it


class TaskShift(BaseModel):
    model_config = ConfigDict(frozen=True)

    task: str
    distance: float


class ShiftResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    p: float
    tasks: list[TaskShift]  # the furthest first

    @property
    def shifted(self) -> bool:
        return self.p < ALPHA


def episode_actions(spans: Sequence[Span]) -> Actions:
    """What the agent did. Order is ignored: independent lookups may swap places."""
    tools = [s for s in spans if isinstance(s, ToolCallSpan)]
    used_tools = {s.step_index for s in tools}
    counts = Counter(f"{s.tool_name} {json.dumps(s.arguments, sort_keys=True)}" for s in tools)
    messages = sum(
        isinstance(s, ModelCallSpan) and s.role == "agent" and s.step_index not in used_tools
        for s in spans
    )
    if messages:
        counts[MESSAGE] = messages
    return dict(sorted(counts.items()))


def distance(a: Actions, b: Actions) -> float:
    keys = a.keys() | b.keys()
    if not keys:
        return 0.0
    shared = sum(min(a.get(k, 0), b.get(k, 0)) for k in keys)
    return 1.0 - shared / sum(max(a.get(k, 0), b.get(k, 0)) for k in keys)


def _energy(d: list[list[float]], fresh: Sequence[int], total: list[float], whole: float) -> float:
    """Energy distance between the episodes at `fresh` and the rest. `total` holds the row sums of
    `d` and `whole` their sum, so a relabelling costs only the size of the fresh side squared."""
    n, m = len(fresh), len(d) - len(fresh)
    inside = sum(d[i][j] for i in fresh for j in fresh)
    across = sum(total[i] for i in fresh) - inside
    rest = whole - inside - 2 * across
    return 2 * across / (n * m) - inside / n**2 - rest / m**2


def behaviour_shift(
    baseline: Mapping[str, Sequence[Actions]],
    fresh: Mapping[str, Sequence[Actions]],
    *,
    permutations: int = PERMUTATIONS,
    seed: int = SEED,
) -> ShiftResult:
    """Stratified permutation test over the tasks both sides ran."""
    if baseline.keys() != fresh.keys() or not baseline:
        raise ValueError("both sides must cover the same tasks, and at least one")
    if not all(baseline.values()) or not all(fresh.values()):
        raise ValueError("every task needs an episode on both sides")
    strata = []
    observed: dict[str, float] = {}
    for task in sorted(baseline):
        episodes = [*fresh[task], *baseline[task]]
        d = [[distance(a, b) for b in episodes] for a in episodes]
        total = [sum(row) for row in d]
        stratum = (d, len(fresh[task]), total, sum(total))
        observed[task] = _energy(d, range(stratum[1]), total, stratum[3])
        strata.append(stratum)
    rng = random.Random(seed)
    at_least = sum(observed.values()) - 1e-9  # float error must not turn a tie into a loss
    hits = sum(
        sum(_energy(d, rng.sample(range(len(d)), n), total, whole) for d, n, total, whole in strata)
        >= at_least
        for _ in range(permutations)
    )
    return ShiftResult(
        p=(hits + 1) / (permutations + 1),
        tasks=[
            TaskShift(task=t, distance=round(v, 4))
            for t, v in sorted(observed.items(), key=lambda item: (-item[1], item[0]))
        ],
    )
