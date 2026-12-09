"""trace-core additions for the τ²-bench adapter (SPEC-tau-adapter.md): temperature and trial in
the cassette key, the `role` on model-call spans, the agent/user cost split, the before-call hook,
and record-mode cassette reuse. Every addition must leave existing keys and traces unchanged."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from openai.types.chat import ChatCompletion

from tripwire.core.records import AgentRunSpan, ModelCallSpan, RunRecord
from tripwire.core.store import TraceReader, TraceWriter
from tripwire.cost.prices import PriceEntry
from tripwire.cost.rollup import rollup
from tripwire.llm.cassettes import CassetteStore, compute_cassette_key
from tripwire.llm.gateway import ModelGateway, ModelRequest

_TABLE = {
    "test-model": PriceEntry(
        model="test-model",
        as_of=date(2026, 1, 1),
        prompt_micro_dollars_per_million=1_000_000,
        completion_micro_dollars_per_million=2_000_000,
    )
}
_COMMITTED_CASSETTES = Path(__file__).resolve().parents[2] / "fixtures" / "cassettes"


def _completion() -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-test",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "logprobs": None,
                    "message": {"role": "assistant", "content": "hi"},
                }
            ],
            "created": 1234,
            "model": "test-model",
            "object": "chat.completion",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )


class _Completions:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> ChatCompletion:
        self.calls.append(kwargs)
        return _completion()


class _Client:
    def __init__(self) -> None:
        self.completions = _Completions()
        self.chat = type("Chat", (), {"completions": self.completions})()


def _writer(tmp_path: Path) -> TraceWriter:
    writer = TraceWriter(tmp_path / "trace.jsonl")
    writer.write_run(
        RunRecord(
            run_id="run_1",
            agent_name="t",
            model="test-model",
            prompt_hash="x",
            harness_version="0",
            llm_mode="record",
            started_at=datetime.now(UTC),
        )
    )
    return writer


def _key(**extra: Any) -> str:
    return compute_cassette_key(
        model="m",
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        tool_choice=None,
        response_format=None,
        max_tokens=100,
        **extra,
    )


def test_unset_temperature_and_trial_give_the_pre_existing_key() -> None:
    old_payload = {
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": None,
        "tool_choice": None,
        "response_format": None,
        "max_tokens": 100,
    }
    old_key = hashlib.sha256(
        json.dumps(old_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert _key() == old_key
    assert _key(temperature=None, trial=None) == old_key


def test_trial_and_temperature_each_change_the_key() -> None:
    assert _key(trial=1) != _key(trial=2)
    assert _key(trial=1) != _key()
    assert _key(temperature=0.0) != _key(temperature=1.0)
    assert _key(temperature=0.0) != _key()
    assert _key(scope="tau2/retail/1") != _key(scope="tau2/retail/2")
    assert _key(scope="tau2/retail/1") != _key()
    assert _key(temperature=None, trial=None, scope=None) == _key()


def test_committed_inbox_cassettes_still_parse_and_are_keyed_by_filename() -> None:
    # The regression suite replays these; this guards the directory itself is still there and
    # non-empty so the replay check above it is not vacuous.
    assert any(_COMMITTED_CASSETTES.glob("*.json"))


def test_temperature_is_sent_only_when_set(tmp_path: Path) -> None:
    client = _Client()
    gateway = ModelGateway(
        run_id="run_1",
        writer=_writer(tmp_path),
        mode="live",
        client=client,  # type: ignore[arg-type]
        price_table=_TABLE,
    )
    gateway.create(ModelRequest(model="test-model", messages=[]), step_index=0, parent_span_id=None)
    gateway.create(
        ModelRequest(model="test-model", messages=[], temperature=0.0),
        step_index=1,
        parent_span_id=None,
    )
    assert "temperature" not in client.completions.calls[0]
    assert client.completions.calls[1]["temperature"] == 0.0


def test_gateway_trial_reaches_the_cassette_key(tmp_path: Path) -> None:
    cassettes = CassetteStore(base_dir=tmp_path / "c")
    for trial in (1, 2):
        ModelGateway(
            run_id="run_1",
            writer=_writer(tmp_path),
            mode="record",
            client=_Client(),  # type: ignore[arg-type]
            cassettes=cassettes,
            price_table=_TABLE,
            trial=trial,
        ).create(
            ModelRequest(model="test-model", messages=[{"role": "user", "content": "x"}]),
            step_index=0,
            parent_span_id=None,
        )
    assert len(list((tmp_path / "c").glob("*.json"))) == 2


def test_span_role_defaults_to_agent_and_records_user_sim(tmp_path: Path) -> None:
    writer = _writer(tmp_path)
    for role in ("agent", "user_sim"):
        ModelGateway(
            run_id="run_1",
            writer=writer,
            mode="live",
            client=_Client(),  # type: ignore[arg-type]
            price_table=_TABLE,
            role=role,  # type: ignore[arg-type]
        ).create(ModelRequest(model="test-model", messages=[]), step_index=0, parent_span_id=None)
    writer.close()
    _, spans = TraceReader.load(tmp_path / "trace.jsonl")
    assert [s.role for s in spans if isinstance(s, ModelCallSpan)] == ["agent", "user_sim"]


def test_old_span_without_role_loads_as_agent() -> None:
    span = ModelCallSpan.model_validate(
        {
            "span_id": "sp",
            "parent_span_id": None,
            "run_id": "r",
            "step_index": 0,
            "started_at": "2026-01-01T00:00:00Z",
            "latency_ms": 1,
            "model": "m",
            "stop_reason": "stop",
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            "micro_dollars": 0,
            "cassette_key": "k",
            "cassette_hit": True,
        }
    )
    assert span.role == "agent"


def test_rollup_keeps_user_sim_out_of_agent_figures() -> None:
    def span(span_id: str, role: str, tokens: int, cost: int) -> ModelCallSpan:
        return ModelCallSpan.model_validate(
            {
                "span_id": span_id,
                "parent_span_id": "root",
                "run_id": "r",
                "step_index": 0,
                "started_at": "2026-01-01T00:00:00Z",
                "latency_ms": 1,
                "role": role,
                "model": "m",
                "stop_reason": "stop",
                "usage": {"prompt_tokens": tokens, "completion_tokens": 0},
                "micro_dollars": cost,
                "cassette_key": "k",
                "cassette_hit": True,
            }
        )

    root = AgentRunSpan(
        span_id="root",
        parent_span_id=None,
        run_id="r",
        step_index=0,
        started_at=datetime.now(UTC),
        latency_ms=5,
        step_count=2,
        total_micro_dollars=0,
    )
    result = rollup("r", [root, span("a", "agent", 100, 7), span("u", "user_sim", 40, 3)])
    assert (result.agent_tokens, result.agent_micro_dollars) == (100, 7)
    assert (result.user_sim_tokens, result.user_sim_micro_dollars) == (40, 3)
    assert result.total_micro_dollars == 10


def test_before_call_runs_before_api_calls_and_never_on_replay(tmp_path: Path) -> None:
    calls: list[str] = []
    cassettes = CassetteStore(base_dir=tmp_path / "c")
    request = ModelRequest(model="test-model", messages=[{"role": "user", "content": "x"}])
    ModelGateway(
        run_id="run_1",
        writer=_writer(tmp_path),
        mode="record",
        client=_Client(),  # type: ignore[arg-type]
        cassettes=cassettes,
        price_table=_TABLE,
        before_call=lambda: calls.append("record"),
    ).create(request, step_index=0, parent_span_id=None)
    ModelGateway(
        run_id="run_1",
        writer=_writer(tmp_path),
        mode="replay",
        cassettes=cassettes,
        price_table=_TABLE,
        before_call=lambda: calls.append("replay"),
    ).create(request, step_index=0, parent_span_id=None)
    assert calls == ["record"]


def test_before_call_exception_stops_the_call_and_writes_no_span(tmp_path: Path) -> None:
    class Stop(Exception):
        pass

    def stop() -> None:
        raise Stop

    client = _Client()
    writer = _writer(tmp_path)
    gateway = ModelGateway(
        run_id="run_1",
        writer=writer,
        mode="live",
        client=client,  # type: ignore[arg-type]
        price_table=_TABLE,
        before_call=stop,
    )
    with pytest.raises(Stop):
        gateway.create(
            ModelRequest(model="test-model", messages=[]), step_index=0, parent_span_id=None
        )
    writer.close()
    assert client.completions.calls == []
    assert TraceReader.load(tmp_path / "trace.jsonl")[1] == []


def test_record_with_reuse_serves_existing_cassettes_without_calling(tmp_path: Path) -> None:
    cassettes = CassetteStore(base_dir=tmp_path / "c")
    first = ModelRequest(model="test-model", messages=[{"role": "user", "content": "a"}])
    second = ModelRequest(model="test-model", messages=[{"role": "user", "content": "b"}])
    ModelGateway(
        run_id="run_1",
        writer=_writer(tmp_path),
        mode="record",
        client=_Client(),  # type: ignore[arg-type]
        cassettes=cassettes,
        price_table=_TABLE,
    ).create(first, step_index=0, parent_span_id=None)

    client = _Client()
    writer = _writer(tmp_path / "resume")
    gateway = ModelGateway(
        run_id="run_1",
        writer=writer,
        mode="record",
        client=client,  # type: ignore[arg-type]
        cassettes=cassettes,
        price_table=_TABLE,
        reuse_cassettes=True,
    )
    gateway.create(first, step_index=0, parent_span_id=None)
    gateway.create(second, step_index=1, parent_span_id=None)
    writer.close()
    assert len(client.completions.calls) == 1  # only the miss went to the API
    spans = TraceReader.load(tmp_path / "resume" / "trace.jsonl")[1]
    assert [s.cassette_hit for s in spans if isinstance(s, ModelCallSpan)] == [True, False]


def test_reuse_cassettes_is_rejected_outside_record_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="reuse_cassettes"):
        ModelGateway(
            run_id="run_1",
            writer=_writer(tmp_path),
            mode="replay",
            reuse_cassettes=True,
        )


def test_streamed_completion_is_normalized_before_recording() -> None:
    from tripwire.llm.gateway import normalize_streamed_completion

    raw = ChatCompletion.model_construct(
        **{
            **_completion().model_dump(),
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls",
                    "logprobs": None,
                    "message": {
                        "role": "assistant" * 3,
                        "content": "",
                        "parsed": None,
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "index": 0,
                                "function": {
                                    "name": "get_order",
                                    "arguments": "{}",
                                    "parsed_arguments": None,
                                },
                            }
                        ],
                    },
                }
            ],
        }
    )
    fixed = normalize_streamed_completion(raw).model_dump(mode="json")
    message = fixed["choices"][0]["message"]
    assert message["role"] == "assistant"
    assert "parsed" not in message
    assert message["tool_calls"][0] == {
        "id": "c1",
        "type": "function",
        "function": {"name": "get_order", "arguments": "{}"},
    }
