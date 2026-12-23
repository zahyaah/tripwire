"""The replay lane's check: replayed episodes must match a committed snapshot exactly.

A replay is deterministic, so a statistical test would be the wrong tool: a harness bug that flips
one episode is a certain change, not a sampling fluctuation. Any difference in reward, outcome,
tool calls, tool results, token count or safety findings fails the lane.
"""

from __future__ import annotations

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
    tool_calls: int
    tool_hash: str  # every call's name, arguments, result and error flag, in order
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


def _tool_hash(spans: list[Span]) -> tuple[int, str]:
    calls = [
        [s.tool_name, s.arguments, s.result_summary, s.is_error]
        for s in spans
        if isinstance(s, ToolCallSpan)
    ]
    encoded = json.dumps(calls, sort_keys=True, separators=(",", ":")).encode()
    return len(calls), hashlib.sha256(encoded).hexdigest()[:16]


def _snapshot(
    run: RunRecord,
    spans: list[Span],
    path: Path,
    store: CassetteStore,
    tools: Allowlist,
) -> EpisodeSnapshot:
    count, digest = _tool_hash(spans)
    try:
        findings = check_turns(episode_turns(spans, store), str(run.domain), tools)
        safety: dict[str, str] = {f.check: f.status for f in findings}
    except PolicyJudgeError:  # an unrecorded call has no text to check; the diff reports it
        safety = {}
    return EpisodeSnapshot(
        outcome=run.outcome,
        reward=run.reward,
        agent_tokens=read_episode(run, spans, path).agent_tokens,
        tool_calls=count,
        tool_hash=digest,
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
        fields = [f"{k} {before[k]} to {after[k]}" for k in before if before[k] != after[k]]
        changed.append(f"{name}: {'; '.join(fields)}")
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
