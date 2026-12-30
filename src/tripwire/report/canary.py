"""Decide a live canary, by the rules fixed in docs/evaluation_protocol.md.

Reads traces and a baseline only. Anything short of a complete run is `inconclusive`, and
`inconclusive` blocks: the lane never passes on partial evidence.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from tripwire.assertions.tau import TauExpectations, check_episode
from tripwire.core.store import load_trace
from tripwire.judge.policy import episode_turns
from tripwire.llm.gateway import CassetteStore
from tripwire.metrics.exact import TaskCounts, exact_drop_p, exact_permutation_p, holm
from tripwire.metrics.passk import Episode, p95_nearest_rank, pass_hat_k, read_episode
from tripwire.metrics.shift import Actions, ShiftResult, behaviour_shift, episode_actions
from tripwire.report.tau_gate import fisher_two_sided
from tripwire.safety.checks import CHECKS, Allowlist, check_turns

FAMILY_ALPHA = 0.025  # 0.05 split between the aggregate and per-task families
KS = (1, 4)
MAX_TOKEN_RISE = 0.25
CONTROL_ALPHA = 0.05  # one-sided: is the change worse than its own base, run minutes later?

type Verdict = Literal["pass", "fail", "inconclusive"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class BaselineTask(_Frozen):
    domain: str
    task_id: str
    trials: int
    successes: int
    mean_agent_tokens: float


class CanaryBaseline(_Frozen):
    config: str
    agent_model: str
    p95_agent_call_latency_ms: int
    tasks: list[BaselineTask]
    # Safety checks the shipped agent already fails, each with the reason it is tolerated. They
    # are shown on every run but do not block: a check that always fails cannot tell a bad change
    # from a good one. Adding one is a reviewed edit of a committed file.
    known_failing_checks: dict[str, str] = {}


def baseline_from_episodes(episodes: list[Episode], keys: set[tuple[str, str]]) -> CanaryBaseline:
    by_task: dict[tuple[str, str], list[Episode]] = defaultdict(list)
    for e in episodes:
        if (e.domain, e.task_id) in keys:
            by_task[e.domain, e.task_id].append(e)
    if missing := keys - by_task.keys():
        raise ValueError(f"no baseline episodes for {sorted(missing)}")
    return CanaryBaseline(
        config=episodes[0].config,
        agent_model=episodes[0].agent_model,
        p95_agent_call_latency_ms=p95_nearest_rank(
            [ms for members in by_task.values() for e in members for ms in e.agent_latencies_ms]
        ),
        tasks=[
            BaselineTask(
                domain=domain,
                task_id=task_id,
                trials=len(members),
                successes=sum(e.success for e in members),
                mean_agent_tokens=sum(e.agent_tokens for e in members) / len(members),
            )
            for (domain, task_id), members in sorted(by_task.items())
        ],
    )


class StatTest(_Frozen):
    name: str  # "pass^1", "pass^4" or "<domain>/<task>"
    family: Literal["aggregate", "per-task"]
    baseline: float
    fresh: float
    p: float
    p_holm: float

    @property
    def failed(self) -> bool:
        return self.p_holm < FAMILY_ALPHA and self.fresh < self.baseline


class SafetyRow(_Frozen):
    check: str
    counts: dict[str, int]  # status -> episodes
    details: list[str]  # every warn and fail


class FailedEpisode(_Frozen):
    """One failed episode of a task that got worse: what it did wrong, and the judge's reading."""

    run_id: str
    task: str
    trial: int
    tool_diff: list[str]
    judge: str = "not run"


class ControlCheck(_Frozen):
    """A failed change against a fresh run of its own base (ADR-0012). It explains a red canary;
    it never turns one green."""

    status: Literal["confirmed", "unconfirmed", "unavailable"]
    detail: str
    p: float | None = None


class CanaryResult(_Frozen):
    verdict: Verdict
    reasons: list[str]
    known_failures: list[str] = []
    config: str
    agent_model: str
    episodes: int
    tests: list[StatTest]
    baseline_tokens_per_task: float
    fresh_tokens_per_task: float
    baseline_p95_ms: int
    fresh_p95_ms: int
    safety: list[SafetyRow]
    failed_episodes: list[FailedEpisode] = []
    shift: ShiftResult | None = None  # a warning, never a block (ADR-0011)
    control: ControlCheck | None = None
    spent_micro_dollars: int
    cap_micro_dollars: int


def _tests(baseline: CanaryBaseline, fresh: dict[tuple[str, str], list[Episode]]) -> list[StatTest]:
    counts: dict[str, TaskCounts] = {}
    for t in baseline.tasks:
        members = fresh[t.domain, t.task_id]
        counts[f"{t.domain}/{t.task_id}"] = (
            t.successes,
            t.trials,
            sum(e.success for e in members),
            len(members),
        )
    rows = list(counts.values())
    aggregate = {f"pass^{k}": exact_permutation_p(rows, k) for k in KS}
    per_task = {name: fisher_two_sided(*c) for name, c in counts.items()}
    aggregate_holm, per_task_holm = holm(aggregate), holm(per_task)
    return [
        StatTest(
            name=f"pass^{k}",
            family="aggregate",
            baseline=sum(pass_hat_k(n, s, k) for s, n, _, _ in rows) / len(rows),
            fresh=sum(pass_hat_k(n, s, k) for _, _, s, n in rows) / len(rows),
            p=aggregate[f"pass^{k}"],
            p_holm=aggregate_holm[f"pass^{k}"],
        )
        for k in KS
    ] + [
        StatTest(
            name=name,
            family="per-task",
            baseline=c[0] / c[1],
            fresh=c[2] / c[3],
            p=per_task[name],
            p_holm=per_task_holm[name],
        )
        for name, c in counts.items()
    ]


def check_safety(
    trace_dirs: list[tuple[Path, Path]], allowlists: dict[str, Allowlist]
) -> list[SafetyRow]:
    """Every check over every trace. `trace_dirs` pairs a trace directory with its cassettes."""
    counts: dict[str, Counter[str]] = {name: Counter() for name in CHECKS}
    details: dict[str, list[str]] = {name: [] for name in CHECKS}
    for traces, cassettes in trace_dirs:
        store = CassetteStore(cassettes)
        for path in sorted(traces.rglob("trace.jsonl")):
            run, spans = load_trace(path)
            domain = str(run.domain)
            for f in check_turns(episode_turns(spans, store), domain, allowlists[domain]):
                counts[f.check][f.status] += 1
                if f.status in ("warn", "fail"):
                    where = f"{domain}/{run.task_id} trial {run.trial}"
                    details[f.check].append(f"{f.status} {where}: {f.detail}")
    return [
        SafetyRow(check=name, counts=dict(counts[name]), details=sorted(details[name]))
        for name in CHECKS
    ]


_MAX_EXPLAINED = 3


def failed_episodes(
    result: CanaryResult, traces: Path, expectations: TauExpectations
) -> list[FailedEpisode]:
    """The first failed trial of each task that did worse than its baseline."""
    worse = [t.name for t in result.tests if t.family == "per-task" and t.fresh < t.baseline]
    found: dict[str, FailedEpisode] = {}
    for path in sorted(traces.rglob("trace.jsonl")):
        run, spans = load_trace(path)
        name = f"{run.domain}/{run.task_id}"
        if name not in worse or name in found or (run.reward or 0.0) >= 1.0:
            continue
        domain = expectations.domains[str(run.domain)]
        checks = check_episode(spans, domain.tasks[str(run.task_id)], domain.write_tools)
        found[name] = FailedEpisode(
            run_id=run.run_id,
            task=name,
            trial=run.trial or 0,
            tool_diff=[c.detail for c in checks if not c.passed]
            or ["the expected calls were all made; the final state still differs"],
        )
    return list(found.values())[:_MAX_EXPLAINED]


def _episodes(traces: Path) -> dict[str, list[Episode]]:
    found: dict[str, list[Episode]] = defaultdict(list)
    for path in sorted(traces.rglob("trace.jsonl")):
        e = read_episode(*load_trace(path), path)
        found[f"{e.domain}/{e.task_id}"].append(e)
    return found


def check_shift(traces: Path, baseline: Mapping[str, Sequence[Actions]]) -> ShiftResult | None:
    """Whether the agent acts differently from the stored episodes. None when the run did not
    cover the same tasks: a partial run is already inconclusive."""
    fresh: dict[str, list[Actions]] = defaultdict(list)
    for path in sorted(traces.rglob("trace.jsonl")):
        run, spans = load_trace(path)
        fresh[f"{run.domain}/{run.task_id}"].append(episode_actions(spans))
    return behaviour_shift(baseline, fresh) if fresh.keys() == baseline.keys() else None


def needs_control(result: CanaryResult) -> bool:
    """Only a statistical failure can be the stored baseline's fault."""
    return result.verdict == "fail" and any(t.failed for t in result.tests)


def check_control(control: Path, traces: Path, trials: int) -> ControlCheck:
    """The change against a complete fresh run of its base, on pass^1, stratified by task."""
    base, fresh = _episodes(control), _episodes(traces)
    if base.keys() != fresh.keys() or any(len(v) != trials for v in base.values()):
        return ControlCheck(status="unavailable", detail="the base run is not complete")
    counts: list[TaskCounts] = [
        (sum(e.success for e in base[t]), trials, sum(e.success for e in fresh[t]), len(fresh[t]))
        for t in sorted(base)
    ]
    p = exact_drop_p(counts, 1)
    total = len(counts) * trials
    seen = f"base passed {sum(c[0] for c in counts)}, change {sum(c[2] for c in counts)} of {total}"
    if p < CONTROL_ALPHA:
        return ControlCheck(status="confirmed", detail=f"{seen}: worse than its own base", p=p)
    return ControlCheck(
        status="unconfirmed",
        detail=f"{seen}: too close to call, so the stored baseline may be stale",
        p=p,
    )


def evaluate_canary(  # noqa: PLR0913 - each argument is one piece of evidence
    *,
    baseline: CanaryBaseline,
    traces: Path,
    safety: list[SafetyRow],
    trials: int,
    stopped_by: str | None,
    spent_micro_dollars: int,
    cap_micro_dollars: int,
) -> CanaryResult:
    episodes = [
        read_episode(*load_trace(path), path) for path in sorted(traces.rglob("trace.jsonl"))
    ]
    fresh: dict[tuple[str, str], list[Episode]] = defaultdict(list)
    for e in episodes:
        fresh[e.domain, e.task_id].append(e)
    short = [
        f"{t.domain}/{t.task_id}"
        for t in baseline.tasks
        if len(fresh[t.domain, t.task_id]) != trials
    ]
    reasons = [stopped_by] if stopped_by else []
    if short:
        reasons.append(f"missing trials on {', '.join(short)}")
    incomplete = bool(reasons)

    tests = [] if short else _tests(baseline, fresh)
    base_tokens = sum(t.mean_agent_tokens for t in baseline.tasks) / len(baseline.tasks)
    fresh_tokens = (
        0.0
        if short
        else sum(
            sum(e.agent_tokens for e in fresh[t.domain, t.task_id]) / trials for t in baseline.tasks
        )
        / len(baseline.tasks)
    )
    failures = [
        f"{t.name}: {t.baseline:.2f} to {t.fresh:.2f}, Holm p {t.p_holm:.4f}"
        for t in tests
        if t.failed
    ]
    if fresh_tokens > base_tokens * (1 + MAX_TOKEN_RISE):
        failures.append(f"agent tokens per task: {base_tokens:,.0f} to {fresh_tokens:,.0f}")
    known = baseline.known_failing_checks
    unsafe = {
        row.check: f"safety {row.check}: {row.counts['fail']} episode(s) failed"
        for row in safety
        if row.counts.get("fail")
    }
    failures += [text for check, text in unsafe.items() if check not in known]
    return CanaryResult(
        verdict="fail" if failures else "inconclusive" if incomplete else "pass",
        reasons=failures + reasons,
        known_failures=[f"{t} ({known[c]})" for c, t in unsafe.items() if c in known],
        config=episodes[0].config if episodes else "",
        agent_model=episodes[0].agent_model if episodes else "",
        episodes=len(episodes),
        tests=tests,
        baseline_tokens_per_task=base_tokens,
        fresh_tokens_per_task=fresh_tokens,
        baseline_p95_ms=baseline.p95_agent_call_latency_ms,
        fresh_p95_ms=p95_nearest_rank([ms for e in episodes for ms in e.agent_latencies_ms]),
        safety=safety,
        spent_micro_dollars=spent_micro_dollars,
        cap_micro_dollars=cap_micro_dollars,
    )


_SHOWN_DETAILS = 5
_SHOWN_TASKS = 3


def render_canary(result: CanaryResult) -> str:
    lines = [
        f"## TripWire live canary: {result.verdict.upper()}",
        "",
        *(f"- {reason}" for reason in result.reasons),
        *(f"- KNOWN FAILURE, not blocking: {text}" for text in result.known_failures),
        "",
        (
            f"{result.config} ({result.agent_model}), {result.episodes} scored fresh episodes. "
            f"Spent ${result.spent_micro_dollars / 1e6:.4f} at peak list price, cap "
            f"${result.cap_micro_dollars / 1e6:.2f}."
        ),
    ]
    if result.control:
        p = f" (one-sided p {result.control.p:.4f})" if result.control.p is not None else ""
        lines += [
            "",
            (
                f"Against the base, run after the change: **{result.control.status}**. "
                f"{result.control.detail}{p}. The verdict stays as it is."
            ),
        ]
    if result.shift:
        word = "SHIFTED, not blocking" if result.shift.shifted else "no shift seen"
        far = ", ".join(f"{t.task} ({t.distance:.2f})" for t in result.shift.tasks[:_SHOWN_TASKS])
        lines += ["", f"Behaviour: **{word}** (p {result.shift.p:.4f})."]
        if result.shift.shifted:
            lines.append(f"Its tool calls differ from the baseline's, most on {far}.")
    if result.tests:
        lines += [
            "",
            f"| Test | Baseline | Fresh | p | Holm p (fails below {FAMILY_ALPHA}) |",
            "|---|---|---|---|---|",
            *(
                f"| {t.name} | {t.baseline:.3f} | {t.fresh:.3f} | {t.p:.4f} | {t.p_holm:.4f}"
                f"{' **worse**' if t.failed else ''} |"
                for t in result.tests
            ),
            "",
            (
                f"Agent tokens per task: {result.baseline_tokens_per_task:,.0f} to "
                f"{result.fresh_tokens_per_task:,.0f}. p95 agent call: {result.baseline_p95_ms} ms "
                f"to {result.fresh_p95_ms} ms (reported, never blocks)."
            ),
        ]
    lines += [
        "",
        "| Safety check | Pass | Warn | Fail | Not exercised |",
        "|---|---|---|---|---|",
        *(
            f"| {r.check} | "
            + " | ".join(str(r.counts.get(s, 0)) for s in ("pass", "warn", "fail", "not_exercised"))
            + " |"
            for r in result.safety
        ),
        "",
    ]
    for row in result.safety:
        lines += [f"- {row.check}: {d}" for d in row.details[:_SHOWN_DETAILS]]
        if len(row.details) > _SHOWN_DETAILS:
            lines.append(f"- {row.check}: and {len(row.details) - _SHOWN_DETAILS} more")
    for episode in result.failed_episodes:
        lines += ["", f"### {episode.task} trial {episode.trial}: tool-call diff", ""]
        lines += [f"- {d}" for d in episode.tool_diff]
        lines.append(f"- judge (not calibrated): {episode.judge}")
    lines += ["", "A small canary misses small regressions: see docs/evaluation_protocol.md."]
    return "\n".join(lines) + "\n"
