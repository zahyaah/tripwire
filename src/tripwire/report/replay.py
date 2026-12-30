"""The replay lane's check: replayed episodes must match a committed snapshot exactly.

A replay is deterministic, so a statistical test would be the wrong tool: a harness bug that flips
one episode is a certain change, not a sampling fluctuation. Any difference in reward, outcome,
tool calls, tool results, token count or safety findings fails the lane.
"""

from __future__ import annotations

import difflib
import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from tripwire.core.records import RunRecord, Span, ToolCallSpan
from tripwire.core.store import load_trace
from tripwire.judge.policy import PolicyJudgeError, episode_turns
from tripwire.llm.gateway import CassetteStore
from tripwire.metrics.passk import read_episode, task_metrics, task_sort_key
from tripwire.safety.checks import Allowlist, check_turns

_MISSING = "no cassette for"


class EpisodeSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    outcome: str | None
    reward: float | None
    agent_tokens: int
    trace_hash: str  # the whole normalized trace
    calls: list[str]  # tool calls in order, for the diff
    safety: dict[str, str]


class ReplaySnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    episodes: dict[str, EpisodeSnapshot]
    pass_k: dict[str, dict[int, float]]  # per task: a metrics bug shows up here


class ReplayDiff(BaseModel):
    model_config = ConfigDict(frozen=True)

    compared: int
    changed: list[str]
    # Episodes whose model request no longer matches a recording. Replay cannot say whether the
    # new request is better or worse; only the live lane can.
    unrecorded: list[str]

    @property
    def passed(self) -> bool:
        return self.compared > 0 and not self.changed and not self.unrecorded


# Normalization: everything in a trace must match except what a re-run cannot reproduce. Ids and
# clock readings are new on every run; cost is derived from the usage that is compared; the mode
# and cache-hit flag describe how the answer was fetched, not what it was.
VOLATILE_RUN = frozenset({"run_id", "started_at", "finished_at", "llm_mode"})
VOLATILE_SPAN = frozenset(
    {"span_id", "parent_span_id", "run_id", "started_at", "latency_ms", "micro_dollars"}
    | {"cassette_hit"}
)


def normalized_trace(run: RunRecord, spans: list[Span]) -> str:
    lines = [run.model_dump(mode="json", exclude=set(VOLATILE_RUN))] + [
        s.model_dump(mode="json", exclude=set(VOLATILE_SPAN)) for s in spans
    ]
    return "\n".join(json.dumps(line, sort_keys=True, separators=(",", ":")) for line in lines)


def _call_lines(spans: list[Span]) -> list[str]:
    """One readable line per tool call, so a failed replay can show which call moved."""
    lines = []
    for s in spans:
        if isinstance(s, ToolCallSpan):
            result = hashlib.sha256(s.result_summary.encode()).hexdigest()[:8]
            arguments = json.dumps(s.arguments, sort_keys=True)
            error = " error" if s.is_error else ""
            lines.append(f"{s.tool_name}({arguments}) -> {result}{error}")
    return lines


def _snapshot(
    run: RunRecord,
    spans: list[Span],
    path: Path,
    store: CassetteStore,
    tools: Allowlist,
) -> EpisodeSnapshot:
    try:
        findings = check_turns(episode_turns(spans, store), str(run.domain), tools)
        safety: dict[str, str] = {f.check: f.status for f in findings}
    except PolicyJudgeError:  # an unrecorded call has no text to check; the diff reports it
        safety = {}
    return EpisodeSnapshot(
        outcome=run.outcome,
        reward=run.reward,
        agent_tokens=read_episode(run, spans, path).agent_tokens,
        trace_hash=hashlib.sha256(normalized_trace(run, spans).encode()).hexdigest()[:16],
        calls=_call_lines(spans),
        safety=safety,
    )


def take_snapshot(
    runs_dir: Path, cassettes: Path, allowlists: dict[str, Allowlist]
) -> tuple[ReplaySnapshot, list[str]]:
    """The snapshot, and the episodes that asked for an answer nobody recorded."""
    store = CassetteStore(cassettes)
    snapshots: dict[str, EpisodeSnapshot] = {}
    unrecorded = []
    episodes = []
    for path in runs_dir.rglob("trace.jsonl"):
        run, spans = load_trace(path)
        name = f"{run.config} {run.domain}/{run.task_id} trial {run.trial}"
        snapshots[name] = _snapshot(run, spans, path, store, allowlists[str(run.domain)])
        episodes.append(read_episode(run, spans, path))
        if run.error and _MISSING in run.error:
            unrecorded.append(name)
    tasks = sorted(task_metrics(episodes), key=lambda t: (t.domain, task_sort_key(t.task_id)))
    return (
        ReplaySnapshot(
            episodes=dict(sorted(snapshots.items())),
            pass_k={f"{t.config} {t.domain}/{t.task_id}": t.pass_k for t in tasks},
        ),
        sorted(unrecorded),
    )


def compare(expected: ReplaySnapshot, actual: ReplaySnapshot, unrecorded: list[str]) -> ReplayDiff:
    changed = []
    for name in sorted(expected.episodes.keys() | actual.episodes.keys()):
        want, got = expected.episodes.get(name), actual.episodes.get(name)
        if name in unrecorded or want == got:
            continue
        if want is None or got is None:
            changed.append(f"{name}: {'not in the snapshot' if want is None else 'not replayed'}")
            continue
        before, after = want.model_dump(), got.model_dump()
        fields = [
            f"{k} {before[k]} to {after[k]}"
            for k in before
            if before[k] != after[k] and k != "calls"
        ]
        calls = difflib.unified_diff(want.calls, got.calls, lineterm="", n=1)
        diff_text = "".join(f"\n      {line}" for line in list(calls)[2:])
        changed.append(f"{name}: {'; '.join(fields)}{diff_text}")
    if not unrecorded:
        changed += [
            f"pass^k {task}: {expected.pass_k.get(task)} to {actual.pass_k.get(task)}"
            for task in sorted(expected.pass_k.keys() | actual.pass_k.keys())
            if expected.pass_k.get(task) != actual.pass_k.get(task)
        ]
    return ReplayDiff(
        compared=len(actual.episodes.keys() & expected.episodes.keys()),
        changed=changed,
        unrecorded=unrecorded,
    )


_SHOWN = 15


def render_replay(diff: ReplayDiff) -> str:
    lines = [
        f"## TripWire replay lane: {'PASS' if diff.passed else 'FAIL'}",
        "",
        f"{diff.compared} recorded episodes replayed, no API calls, $0.",
        "Does not catch prompt, tool-description, or model changes.",
        "",
    ]
    if diff.unrecorded:
        lines += [
            (
                f"**{len(diff.unrecorded)} episodes sent the model a request that was never "
                "recorded.** This change alters model input, so replay cannot judge it. The live "
                "lane must pass, and the baseline must be recorded again."
            ),
            "",
        ]
    lines += [f"- {c}" for c in diff.changed[:_SHOWN]]
    if len(diff.changed) > _SHOWN:
        lines.append(f"- and {len(diff.changed) - _SHOWN} more")
    return "\n".join(lines) + "\n"
