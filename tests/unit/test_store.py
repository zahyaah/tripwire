"""Trace round trip, crash tolerance, and the JSONL helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from tripwire.core.records import RunRecord, TokenUsage, ToolCallSpan
from tripwire.core.store import TraceError, TraceWriter, append_jsonl, load_trace, read_jsonl

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_RUN = RunRecord(
    run_id="r",
    agent_name="a",
    model="m",
    prompt_hash="h",
    harness_version="0",
    llm_mode="replay",
    started_at=_T0,
)
_SPAN = ToolCallSpan(
    span_id="s",
    parent_span_id=None,
    run_id="r",
    step_index=0,
    started_at=_T0,
    latency_ms=1,
    tool_name="t",
    arguments={"x": 1},
    result_summary="{}",
    result_bytes=2,
)


def test_round_trip_keeps_the_last_run_record(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path) as writer:
        writer.write_run(_RUN)
        writer.append(_SPAN)
        writer.write_run(_RUN.model_copy(update={"outcome": "completed"}))
    run, spans = load_trace(path)
    assert run.outcome == "completed"
    assert spans == [_SPAN]


def test_truncated_final_line_is_skipped_with_a_warning(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path) as writer:
        writer.write_run(_RUN)
        writer.append(_SPAN)
    path.write_text(path.read_text() + '{"record_type":"span","span_id"', encoding="utf-8")
    with pytest.warns(UserWarning, match="truncated"):
        _, spans = load_trace(path)
    assert spans == [_SPAN]


def test_malformed_line_mid_file_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    path.write_text("not json\n" + '{"record_type":"run"}\n', encoding="utf-8")
    with pytest.raises(TraceError, match=":1:"):
        load_trace(path)


def test_no_run_record_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path) as writer:
        writer.append(_SPAN)
    with pytest.raises(TraceError, match="no run record"):
        load_trace(path)


def test_jsonl_helpers_append_and_read_back(tmp_path: Path) -> None:
    class Row(BaseModel):
        usage: TokenUsage

    path = tmp_path / "nested" / "rows.jsonl"
    assert read_jsonl(path, Row) == []
    rows = [Row(usage=TokenUsage(prompt_tokens=n, completion_tokens=0)) for n in (1, 2)]
    for row in rows:
        append_jsonl(path, row)
    assert read_jsonl(path, Row) == rows
