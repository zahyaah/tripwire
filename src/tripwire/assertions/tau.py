"""Diagnostic tool-call assertions for τ²-bench episodes (SPEC-tau-assertions.md).

The reward says whether an episode passed; these say which call went wrong. Every assertion is
built by the existing matchers with `required=False`: diagnostic only, never blocking, never
changing a reward. Expectations come from `data/tau/expectations.json`, derived from τ²-bench's
own task data, so this module needs neither `tau2` nor the agent under test.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from tripwire.assertions.matchers import (
    match_not_called,
    match_order,
    match_tool_args,
    match_tool_called,
)
from tripwire.assertions.results import StepAssertionResult
from tripwire.core import RunRecord, Span, ToolCallSpan, TraceReader
from tripwire.core.golden import ArgMatcher

TRANSFER_TOOL = "transfer_to_human_agents"


class AssertionsInputError(Exception):
    """A trace or the expectations file cannot be checked."""


class ExpectedAction(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    kind: Literal["read", "write", "generic"]
    arguments: dict[str, Any]


class DomainExpectations(BaseModel):
    model_config = ConfigDict(frozen=True)

    write_tools: list[str]
    tasks: dict[str, list[ExpectedAction]]


class TauExpectations(BaseModel):
    model_config = ConfigDict(frozen=True)

    tau2_commit: str
    domains: dict[str, DomainExpectations]


def load_expectations(path: Path) -> TauExpectations:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return TauExpectations.model_validate(
        {"tau2_commit": raw["tau2_commit"], "domains": raw["domains"]}
    )


def _arg_matcher(value: Any) -> ArgMatcher:
    # Lists and objects: every expected item present. Item order in a list such as item_ids does
    # not change the resulting database, so `exact` would flag harmless differences.
    if isinstance(value, list | dict):
        return ArgMatcher(matcher="subset", value=value)
    return ArgMatcher(matcher="exact", value=value)


def check_episode(
    spans: list[Span], case_id: str, actions: list[ExpectedAction], write_tools: list[str]
) -> list[StepAssertionResult]:
    """Every assertion for one episode, in a stable order: writes, reads, transfer, unexpected
    writes, order."""
    results: list[StepAssertionResult] = []
    for action in actions:
        if action.kind == "write":
            results.append(
                match_tool_args(
                    spans,
                    case_id,
                    action.name,
                    {k: _arg_matcher(v) for k, v in action.arguments.items()},
                    required=False,
                )
            )
    expected_reads = sorted({a.name for a in actions if a.kind == "read"})
    results += [match_tool_called(spans, case_id, n, required=False) for n in expected_reads]

    names = {a.name for a in actions}
    if TRANSFER_TOOL in names:
        results.append(match_tool_called(spans, case_id, TRANSFER_TOOL, required=False))
    else:
        results.append(match_not_called(spans, case_id, TRANSFER_TOOL, required=False))
    results += [
        match_not_called(spans, case_id, tool, required=False)
        for tool in write_tools
        if tool not in names
    ]

    ordered = [a.name for a in actions if a.kind == "write" or a.name == TRANSFER_TOOL]
    called = {s.tool_name for s in spans if isinstance(s, ToolCallSpan)}
    # Only when every one was called: a missing call is already reported once above, and an
    # order failure on top of it would count the same mistake twice.
    if len(ordered) > 1 and set(ordered) <= called:
        results.append(match_order(spans, case_id, ordered, "subsequence", required=False))
    return results


class EpisodeAssertions(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    domain: str
    task_id: str
    trial: int
    reward: float | None
    results: list[StepAssertionResult]

    @property
    def failed(self) -> list[StepAssertionResult]:
        return [r for r in self.results if not r.passed]

    @property
    def flag(self) -> Literal["unexplained_failure", "different_path"] | None:
        succeeded = self.reward is not None and self.reward >= 1.0
        if not succeeded and not self.failed:
            return "unexplained_failure"
        if succeeded and self.failed:
            return "different_path"
        return None


class ConfigSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    episodes: int
    episodes_with_failed_assertions: int
    failures_by_kind: dict[str, int]


class AssertionReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    runs_dir: str
    tau2_commit: str
    configs: list[ConfigSummary]
    episodes: list[EpisodeAssertions]


def _kind(assertion_id: str) -> str:
    """`tool_args:cancel_order` -> `tool_args`; `not_called:x` -> `not_called`."""
    return assertion_id.split(":", 1)[0]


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
    case_id = f"{run.config}/{run.domain}/{run.task_id}/trial-{run.trial}"
    return EpisodeAssertions(
        config=run.config,
        domain=run.domain,
        task_id=run.task_id,
        trial=run.trial,
        reward=run.reward,
        results=check_episode(spans, case_id, domain.tasks[run.task_id], domain.write_tools),
    )


def build_assertion_report(runs_dir: Path, expectations: TauExpectations) -> AssertionReport:
    paths = sorted(runs_dir.rglob("trace.jsonl"))
    if not paths:
        raise AssertionsInputError(f"no trace.jsonl under {runs_dir}")
    episodes = []
    for path in paths:
        run, spans = TraceReader.load(path)
        episodes.append(_check_run(run, spans, path, expectations))
    episodes.sort(key=lambda e: (e.config, e.domain, _int_or_text(e.task_id), e.trial))

    configs = []
    for config in sorted({e.config for e in episodes}):
        members = [e for e in episodes if e.config == config]
        kinds = Counter(_kind(r.assertion_id) for e in members for r in e.failed)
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


def _int_or_text(task_id: str) -> tuple[int, str]:
    return (int(task_id), "") if task_id.isdigit() else (1 << 30, task_id)


def render_report(report: AssertionReport) -> str:
    lines = []
    for e in report.episodes:
        reward = "—" if e.reward is None else f"{e.reward:g}"
        flag = f"  [{e.flag.replace('_', ' ')}]" if e.flag else ""
        status = "all passed" if not e.failed else f"{len(e.failed)} failed"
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
