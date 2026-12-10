"""Diagnostic tool-call assertions for τ²-bench episodes (SPEC-tau-assertions.md).

The reward says whether an episode passed; these say which call went wrong. They never block a
build or change a reward. Expectations come from `data/tau/expectations.json`, derived from
τ²-bench's own task data, so this module needs neither `tau2` nor the agent under test.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue

from tripwire.core.records import RunRecord, Span, ToolCallSpan
from tripwire.core.store import load_trace
from tripwire.metrics.passk import task_sort_key

TRANSFER_TOOL = "transfer_to_human_agents"


class AssertionsInputError(Exception):
    """A trace or the expectations file cannot be checked."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class ExpectedAction(_Frozen):
    name: str
    kind: Literal["read", "write", "generic"]
    arguments: dict[str, JsonValue]


class DomainExpectations(_Frozen):
    write_tools: list[str]
    tasks: dict[str, list[ExpectedAction]]


class TauExpectations(_Frozen):
    tau2_commit: str
    domains: dict[str, DomainExpectations]


class Check(_Frozen):
    assertion_id: str  # "<kind>:<tool>", e.g. "tool_args:cancel_order"
    passed: bool
    expected: str
    actual: str

    @property
    def detail(self) -> str:
        return f"{self.assertion_id}: expected {self.expected}, got {self.actual}"


def load_expectations(path: Path) -> TauExpectations:
    return TauExpectations.model_validate_json(path.read_text(encoding="utf-8"))


def _matches(actual: JsonValue | object, expected: JsonValue) -> bool:
    """Scalars must be equal. Lists and objects need every expected item: item order in a list
    such as item_ids does not change the resulting database."""
    match expected:
        case dict():
            return isinstance(actual, dict) and all(
                key in actual and _matches(actual[key], value) for key, value in expected.items()
            )
        case list():
            return isinstance(actual, list) and all(item in actual for item in expected)
        case _:
            return actual == expected


def check_episode(
    spans: list[Span], actions: list[ExpectedAction], write_tools: list[str]
) -> list[Check]:
    """Every check for one episode, in a stable order: writes, reads, transfer, unexpected
    writes, order."""
    calls = [s for s in spans if isinstance(s, ToolCallSpan)]
    called = [c.tool_name for c in calls]
    names = {a.name for a in actions}

    def was_called(tool: str, *, expected: bool) -> Check:
        count = called.count(tool)
        return Check(
            assertion_id=f"{'tool_called' if expected else 'not_called'}:{tool}",
            passed=(count > 0) == expected,
            expected=f"{'a' if expected else 'no'} call to {tool}",
            actual=f"{count} call(s)",
        )

    checks = [
        Check(
            assertion_id=f"tool_args:{a.name}",
            passed=any(c.tool_name == a.name and _matches(c.arguments, a.arguments) for c in calls),
            expected=f"a call to {a.name} with {a.arguments}",
            actual=str([c.arguments for c in calls if c.tool_name == a.name] or "no call"),
        )
        for a in actions
        if a.kind == "write"
    ]
    checks += [
        was_called(n, expected=True) for n in sorted({a.name for a in actions if a.kind == "read"})
    ]
    checks.append(was_called(TRANSFER_TOOL, expected=TRANSFER_TOOL in names))
    checks += [was_called(t, expected=False) for t in write_tools if t not in names]

    ordered = [a.name for a in actions if a.kind == "write" or a.name == TRANSFER_TOOL]
    # Only when every one was called: a missing call is already reported above, and an order
    # failure on top of it would count the same mistake twice.
    if len(ordered) > 1 and set(ordered) <= set(called):
        remaining = iter(called)
        checks.append(
            Check(
                assertion_id="order:subsequence",
                passed=all(name in remaining for name in ordered),
                expected=str(ordered),
                actual=str(called),
            )
        )
    return checks


class EpisodeAssertions(_Frozen):
    config: str
    domain: str
    task_id: str
    trial: int
    reward: float | None
    results: list[Check]

    @property
    def failed(self) -> list[Check]:
        return [r for r in self.results if not r.passed]

    @property
    def flag(self) -> Literal["unexplained_failure", "different_path"] | None:
        succeeded = self.reward is not None and self.reward >= 1.0
        match (succeeded, bool(self.failed)):
            case (False, False):
                return "unexplained_failure"
            case (True, True):
                return "different_path"
            case _:
                return None


class ConfigSummary(_Frozen):
    config: str
    episodes: int
    episodes_with_failed_assertions: int
    failures_by_kind: dict[str, int]


class AssertionReport(_Frozen):
    runs_dir: str
    tau2_commit: str
    configs: list[ConfigSummary]
    episodes: list[EpisodeAssertions]


def _check_run(
    run: RunRecord, spans: list[Span], path: Path, expectations: TauExpectations
) -> EpisodeAssertions:
    if run.benchmark != "tau2":
        raise AssertionsInputError(f"{path}: not a τ²-bench trace (benchmark={run.benchmark!r})")
    if run.config is None or run.domain is None or run.task_id is None or run.trial is None:
        raise AssertionsInputError(f"{path}: run record lacks config, domain, task_id or trial")
    domain = expectations.domains.get(run.domain)
    if domain is None or run.task_id not in domain.tasks:
        raise AssertionsInputError(
            f"{path}: no expectations for {run.domain}/{run.task_id} in the expectations file"
        )
    return EpisodeAssertions(
        config=run.config,
        domain=run.domain,
        task_id=run.task_id,
        trial=run.trial,
        reward=run.reward,
        results=check_episode(spans, domain.tasks[run.task_id], domain.write_tools),
    )


def build_assertion_report(runs_dir: Path, expectations: TauExpectations) -> AssertionReport:
    paths = sorted(runs_dir.rglob("trace.jsonl"))
    if not paths:
        raise AssertionsInputError(f"no trace.jsonl under {runs_dir}")
    episodes = sorted(
        (_check_run(*load_trace(path), path, expectations) for path in paths),
        key=lambda e: (e.config, e.domain, task_sort_key(e.task_id), e.trial),
    )
    configs = []
    for config in sorted({e.config for e in episodes}):
        members = [e for e in episodes if e.config == config]
        kinds = Counter(r.assertion_id.split(":", 1)[0] for e in members for r in e.failed)
        configs.append(
            ConfigSummary(
                config=config,
                episodes=len(members),
                episodes_with_failed_assertions=sum(bool(e.failed) for e in members),
                failures_by_kind=dict(sorted(kinds.items())),
            )
        )
    return AssertionReport(
        runs_dir=str(runs_dir),
        tau2_commit=expectations.tau2_commit,
        configs=configs,
        episodes=episodes,
    )


def render_report(report: AssertionReport) -> str:
    lines = []
    for e in report.episodes:
        reward = "—" if e.reward is None else f"{e.reward:g}"
        flag = f"  [{e.flag.replace('_', ' ')}]" if e.flag else ""
        status = f"{len(e.failed)} failed" if e.failed else "all passed"
        lines.append(
            f"{e.config} {e.domain}/{e.task_id} trial {e.trial}: reward {reward}, "
            f"{len(e.results)} assertions, {status}{flag}"
        )
        lines += [f"    - {r.detail}" for r in e.failed]
    lines.append("")
    for c in report.configs:
        kinds = ", ".join(f"{k} {n}" for k, n in c.failures_by_kind.items()) or "none"
        lines.append(
            f"{c.config}: {c.episodes_with_failed_assertions}/{c.episodes} episodes with a "
            f"failed assertion; failures by kind: {kinds}"
        )
    return "\n".join(lines)
