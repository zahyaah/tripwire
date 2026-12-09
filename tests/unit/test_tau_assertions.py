"""Diagnostic τ²-bench tool-call assertions (SPEC-tau-assertions.md § Testing strategy)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tripwire.assertions.tau import (
    AssertionsInputError,
    ExpectedAction,
    TauExpectations,
    build_assertion_report,
    check_episode,
    load_expectations,
    render_report,
)
from tripwire.core import AgentRunSpan, RunRecord, ToolCallSpan, TraceWriter

_REPO = Path(__file__).resolve().parents[2]
_WRITES = ["cancel_order", "exchange_items"]
_ACTIONS = [
    ExpectedAction(name="find_user", kind="read", arguments={"zip": "123"}),
    ExpectedAction(name="get_order", kind="read", arguments={"order_id": "W1"}),
    ExpectedAction(
        name="exchange_items",
        kind="write",
        arguments={"order_id": "W1", "item_ids": ["a", "b"], "payment": "pp"},
    ),
]


def _span(step: int, name: str, args: dict[str, Any]) -> ToolCallSpan:
    return ToolCallSpan(
        span_id=f"sp{step}-{name}",
        parent_span_id="root",
        run_id="r",
        step_index=step,
        started_at=datetime(2026, 1, 1, tzinfo=UTC),
        latency_ms=1,
        tool_name=name,
        arguments=args,
        result_summary="{}",
        result_bytes=2,
    )


_GOOD = [
    _span(0, "find_user", {"zip": "123"}),
    _span(1, "get_order", {"order_id": "W1"}),
    _span(2, "exchange_items", {"order_id": "W1", "item_ids": ["b", "a"], "payment": "pp"}),
]


def _failed_ids(spans: list[Any], actions: list[ExpectedAction] = _ACTIONS) -> list[str]:
    results = check_episode(spans, "case", actions, _WRITES)
    assert all(not r.required for r in results)  # diagnostic only
    return [r.assertion_id for r in results if not r.passed]


def test_exact_expected_calls_pass_everything_and_list_order_is_ignored() -> None:
    assert _failed_ids(_GOOD) == []


def test_missing_write_fails_only_its_args_assertion() -> None:
    assert _failed_ids(_GOOD[:2]) == ["tool_args:exchange_items"]


def test_wrong_scalar_argument_fails() -> None:
    spans = [
        *_GOOD[:2],
        _span(2, "exchange_items", {"order_id": "W1", "item_ids": ["a", "b"], "payment": "card"}),
    ]
    assert _failed_ids(spans) == ["tool_args:exchange_items"]


def test_missing_list_item_fails() -> None:
    spans = [
        *_GOOD[:2],
        _span(2, "exchange_items", {"order_id": "W1", "item_ids": ["a"], "payment": "pp"}),
    ]
    assert _failed_ids(spans) == ["tool_args:exchange_items"]


def test_extra_write_and_unexpected_transfer_fail() -> None:
    spans = [
        *_GOOD,
        _span(3, "cancel_order", {"order_id": "W1"}),
        _span(4, "transfer_to_human_agents", {"summary": "x"}),
    ]
    assert _failed_ids(spans) == [
        "not_called:transfer_to_human_agents",
        "not_called:cancel_order",
    ]


def test_missing_read_fails_tool_called() -> None:
    assert _failed_ids([_GOOD[0], _GOOD[2]]) == ["tool_called:get_order"]


def test_expected_transfer_and_write_order() -> None:
    actions = [
        ExpectedAction(name="cancel_order", kind="write", arguments={"order_id": "W1"}),
        ExpectedAction(name="transfer_to_human_agents", kind="generic", arguments={"summary": "s"}),
    ]
    in_order = [
        _span(0, "cancel_order", {"order_id": "W1"}),
        _span(1, "transfer_to_human_agents", {"summary": "other words"}),
    ]
    assert _failed_ids(in_order, actions) == []
    reversed_ = list(reversed(in_order))
    assert _failed_ids(reversed_, actions) == ["order:subsequence"]
    assert _failed_ids(in_order[:1], actions) == ["tool_called:transfer_to_human_agents"]


def _write_trace(
    runs: Path,
    *,
    task_id: str,
    reward: float | None,
    tools: list[ToolCallSpan],
    benchmark: str | None = "tau2",
) -> None:
    path = runs / "baseline" / "retail" / task_id / "trial-1" / "trace.jsonl"
    with TraceWriter(path) as writer:
        writer.write_run(
            RunRecord(
                run_id="r",
                agent_name="tau",
                model="m",
                prompt_hash="h",
                harness_version="0",
                llm_mode="replay",
                started_at=datetime(2026, 1, 1, tzinfo=UTC),
                finished_at=datetime(2026, 1, 1, tzinfo=UTC),
                outcome="completed",
                benchmark=benchmark,  # type: ignore[arg-type]
                config="baseline",
                domain="retail",
                task_id=task_id,
                trial=1,
                reward=reward,
            )
        )
        for span in tools:
            writer.append(span)
        writer.append(
            AgentRunSpan(
                span_id="root",
                parent_span_id=None,
                run_id="r",
                step_index=0,
                started_at=datetime(2026, 1, 1, tzinfo=UTC),
                latency_ms=1,
                step_count=1,
                total_micro_dollars=0,
            )
        )


_EXPECTATIONS = TauExpectations(
    tau2_commit="abc",
    domains={"retail": {"write_tools": _WRITES, "tasks": {"1": _ACTIONS, "2": _ACTIONS}}},  # type: ignore[dict-item]
)


def test_report_flags_unexplained_failures_and_different_paths(tmp_path: Path) -> None:
    _write_trace(tmp_path, task_id="1", reward=0.0, tools=_GOOD)  # right calls, still failed
    _write_trace(tmp_path, task_id="2", reward=1.0, tools=_GOOD[:2])  # passed another way
    report = build_assertion_report(tmp_path, _EXPECTATIONS)
    assert [e.flag for e in report.episodes] == ["unexplained_failure", "different_path"]
    summary = report.configs[0]
    assert (summary.episodes, summary.episodes_with_failed_assertions) == (2, 1)
    assert summary.failures_by_kind == {"tool_args": 1}
    text = render_report(report)
    assert "[unexplained failure]" in text and "[different path]" in text
    assert "tool_args:exchange_items" in text


def test_unknown_task_and_non_tau_trace_are_errors(tmp_path: Path) -> None:
    _write_trace(tmp_path / "a", task_id="99", reward=1.0, tools=[])
    with pytest.raises(AssertionsInputError, match="no expectations"):
        build_assertion_report(tmp_path / "a", _EXPECTATIONS)
    _write_trace(tmp_path / "b", task_id="1", reward=1.0, tools=[], benchmark=None)
    with pytest.raises(AssertionsInputError, match="not a τ²-bench trace"):
        build_assertion_report(tmp_path / "b", _EXPECTATIONS)


def test_committed_expectations_cover_the_eligible_pool_and_gate_subset() -> None:
    expectations = load_expectations(_REPO / "data" / "tau" / "expectations.json")
    assert len(expectations.domains["retail"].tasks) == 29
    assert len(expectations.domains["airline"].tasks) == 19
    subsets = json.loads((_REPO / "data" / "tau" / "subsets.json").read_text(encoding="utf-8"))
    for domain, info in subsets["domains"].items():
        assert set(info["gate"]) <= set(expectations.domains[domain].tasks)
