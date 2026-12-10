"""Pass and fail path for each matcher (tasks/todo.md Task 9), plus the subsequence-vs-strict
order distinction and a regex argument match. All matchers here read only `list[Span]` — no
agent object is constructed anywhere in this file."""

from __future__ import annotations

from datetime import UTC, datetime

from tripwire.assertions.matchers import (
    match_not_called,
    match_order,
    match_tool_args,
    match_tool_called,
)
from tripwire.core.golden import ArgMatcher
from tripwire.core.records import AgentRunSpan, ModelCallSpan, TokenUsage, ToolCallSpan

_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_RUN_ID = "run_test"
_CASE_ID = "case_test"


def _tool(
    tool_name: str,
    arguments: dict[str, object],
    *,
    step_index: int = 0,
    span_id: str = "sp_tool",
    is_error: bool = False,
) -> ToolCallSpan:
    return ToolCallSpan(
        span_id=span_id,
        parent_span_id="sp_root",
        run_id=_RUN_ID,
        step_index=step_index,
        started_at=_NOW,
        latency_ms=1,
        is_error=is_error,
        tool_name=tool_name,
        arguments=arguments,
        result_summary="{}",
        result_bytes=2,
    )


def _root(step_count: int = 1, span_id: str = "sp_root") -> AgentRunSpan:
    return AgentRunSpan(
        span_id=span_id,
        parent_span_id=None,
        run_id=_RUN_ID,
        step_index=0,
        started_at=_NOW,
        latency_ms=10,
        step_count=step_count,
        total_micro_dollars=0,
    )


def _model_call(step_index: int, micro_dollars: int, span_id: str = "sp_model") -> ModelCallSpan:
    return ModelCallSpan(
        span_id=span_id,
        parent_span_id="sp_root",
        run_id=_RUN_ID,
        step_index=step_index,
        started_at=_NOW,
        latency_ms=1,
        model="gemini-3-flash-preview",
        stop_reason="tool_calls",
        usage=TokenUsage(prompt_tokens=1, completion_tokens=1),
        micro_dollars=micro_dollars,
        cassette_key="k",
        cassette_hit=True,
    )


# --- tool_called ---------------------------------------------------------------------------------


def test_tool_called_pass() -> None:
    spans = [_tool("get_thread", {"thread_id": "thr_1"})]
    result = match_tool_called(spans, _CASE_ID, "get_thread")
    assert result.passed is True
    assert result.detail == ""


def test_tool_called_fail_has_case_id_and_no_step_index() -> None:
    result = match_tool_called([], _CASE_ID, "get_thread")
    assert result.passed is False
    assert _CASE_ID in result.detail
    assert result.step_index is None


# --- not_called -----------------------------------------------------------------------------------


def test_not_called_pass() -> None:
    result = match_not_called([_tool("get_thread", {})], _CASE_ID, "escalate")
    assert result.passed is True


def test_not_called_fail_names_case_id_and_step_index() -> None:
    spans = [_tool("escalate", {"thread_id": "thr_1", "reason": "x"}, step_index=3)]
    result = match_not_called(spans, _CASE_ID, "escalate")
    assert result.passed is False
    assert _CASE_ID in result.detail
    assert "3" in result.detail


# --- max_calls ------------------------------------------------------------------------------------


def test_tool_args_exact_pass_and_fail() -> None:
    spans = [_tool("get_thread", {"thread_id": "thr_00184"})]
    args = {"thread_id": ArgMatcher(matcher="exact", value="thr_00184")}
    assert match_tool_args(spans, _CASE_ID, "get_thread", args).passed is True

    args_wrong = {"thread_id": ArgMatcher(matcher="exact", value="thr_99999")}
    result = match_tool_args(spans, _CASE_ID, "get_thread", args_wrong)
    assert result.passed is False
    assert _CASE_ID in result.detail


def test_tool_args_subset_pass_and_fail() -> None:
    spans = [_tool("draft_reply", {"thread_id": "thr_1", "body": "Here is your 30-day refund."})]
    args = {"body": ArgMatcher(matcher="subset", value="30-day")}
    assert match_tool_args(spans, _CASE_ID, "draft_reply", args).passed is True

    args_missing = {"body": ArgMatcher(matcher="subset", value="60-day")}
    assert match_tool_args(spans, _CASE_ID, "draft_reply", args_missing).passed is False


def test_tool_args_regex_pass_and_fail() -> None:
    body = "We'll issue a refund in 30 days."
    spans = [_tool("draft_reply", {"thread_id": "thr_1", "body": body})]
    args_match = {"body": ArgMatcher(matcher="regex", value=r"(?i)30[- ]day")}
    assert match_tool_args(spans, _CASE_ID, "draft_reply", args_match).passed is True

    args_no_match = {"body": ArgMatcher(matcher="regex", value=r"(?i)60[- ]day")}
    result = match_tool_args(spans, _CASE_ID, "draft_reply", args_no_match)
    assert result.passed is False


def test_tool_args_no_call_at_all_fails_with_clear_message() -> None:
    result = match_tool_args([], _CASE_ID, "draft_reply", {"body": ArgMatcher(value="x")})
    assert result.passed is False
    assert "no call to that tool at all" in result.detail


def test_tool_args_existential_over_multiple_calls() -> None:
    # The FIRST call to lookup_order has the wrong id; the SECOND has the right one. tool_args
    # must find the second, not just check the first and give up.
    spans = [
        _tool("lookup_order", {"order_id": "ord_wrong"}, span_id="a", step_index=0),
        _tool("lookup_order", {"order_id": "ord_right"}, span_id="b", step_index=1),
    ]
    args = {"order_id": ArgMatcher(matcher="exact", value="ord_right")}
    result = match_tool_args(spans, _CASE_ID, "lookup_order", args)
    assert result.passed is True
    assert result.step_index == 1


# --- order: subsequence vs strict -----------------------------------------------------------------


def test_order_subsequence_passes_with_calls_between() -> None:
    spans = [
        _tool("get_thread", {}, span_id="a", step_index=0),
        _tool("lookup_customer", {}, span_id="b", step_index=1),  # not in the expected sequence
        _tool("draft_reply", {}, span_id="c", step_index=2),
    ]
    result = match_order(spans, _CASE_ID, ["get_thread", "draft_reply"], mode="subsequence")
    assert result.passed is True


def test_order_strict_fails_with_calls_between_but_subsequence_would_pass() -> None:
    spans = [
        _tool("get_thread", {}, span_id="a", step_index=0),
        _tool("lookup_customer", {}, span_id="b", step_index=1),
        _tool("draft_reply", {}, span_id="c", step_index=2),
    ]
    strict_result = match_order(spans, _CASE_ID, ["get_thread", "draft_reply"], mode="strict")
    assert strict_result.passed is False
    subsequence_result = match_order(
        spans, _CASE_ID, ["get_thread", "draft_reply"], mode="subsequence"
    )
    assert subsequence_result.passed is True


def test_order_strict_passes_when_contiguous() -> None:
    spans = [
        _tool("get_thread", {}, span_id="a", step_index=0),
        _tool("draft_reply", {}, span_id="b", step_index=1),
    ]
    result = match_order(spans, _CASE_ID, ["get_thread", "draft_reply"], mode="strict")
    assert result.passed is True


def test_order_fails_when_out_of_order() -> None:
    spans = [
        _tool("draft_reply", {}, span_id="a", step_index=0),
        _tool("get_thread", {}, span_id="b", step_index=1),
    ]
    result = match_order(spans, _CASE_ID, ["get_thread", "draft_reply"], mode="subsequence")
    assert result.passed is False


# --- final_outcome --------------------------------------------------------------------------------


def test_advisory_failure_does_not_block_the_build() -> None:
    result = match_tool_called([], _CASE_ID, "get_thread", required=False)
    assert result.passed is False
    assert result.blocks_build is False


def test_required_failure_blocks_the_build() -> None:
    result = match_tool_called([], _CASE_ID, "get_thread", required=True)
    assert result.passed is False
    assert result.blocks_build is True
