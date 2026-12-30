"""ModelGateway: each mode, cassette keys and storage, error spans, usage and cost."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from openai.types.chat import ChatCompletion

from tripwire.core.records import ModelCallSpan, RunRecord, Span, TokenUsage
from tripwire.core.store import TraceWriter, load_trace
from tripwire.cost.prices import PriceEntry, UnknownModelError
from tripwire.llm.gateway import (
    CassetteRecord,
    CassetteStore,
    GatewayError,
    Live,
    Mode,
    ModelGateway,
    ModelRequest,
    Record,
    Replay,
    compute_cassette_key,
    usage_from_completion,
)

_PRICES = {
    "test-model": PriceEntry(
        model="test-model",
        as_of=date(2026, 1, 1),
        prompt_micro_dollars_per_million=1_000_000,
        completion_micro_dollars_per_million=2_000_000,
    )
}


def _completion(prompt: int = 10, completion: int = 5, total: int | None = None) -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "c",
            "created": 1,
            "model": "test-model",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "hi"},
                }
            ],
            "usage": {
                "prompt_tokens": prompt,
                "completion_tokens": completion,
                "total_tokens": total if total is not None else prompt + completion,
            },
        }
    )


class _Client:
    """Duck-types `OpenAI` far enough for the gateway: `client.chat.completions.create`."""

    def __init__(self, response: ChatCompletion | None = None, error: Exception | None = None):
        self.chat = self
        self.completions = self
        self._response = response
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> ChatCompletion:
        self.calls.append(kwargs)
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


def _request(**overrides: Any) -> ModelRequest:
    return ModelRequest(
        **{"model": "test-model", "messages": [{"role": "user", "content": "hi"}], **overrides}
    )


def _call(
    tmp_path: Path,
    mode: Mode,
    request: ModelRequest | None = None,
    *,
    prices: dict[str, PriceEntry] = _PRICES,
    rubric_version: str | None = None,
) -> tuple[ChatCompletion, list[Span]]:
    trace = tmp_path / f"trace-{len(list(tmp_path.glob('trace-*')))}.jsonl"
    with TraceWriter(trace) as writer:
        writer.write_run(
            RunRecord(
                run_id="r",
                agent_name="a",
                model="test-model",
                prompt_hash="h",
                harness_version="0",
                llm_mode=mode.kind,
                started_at=datetime.now(UTC),
            )
        )
        gateway = ModelGateway(
            run_id="r",
            writer=writer,
            mode=mode,
            cassettes=CassetteStore(tmp_path / "c"),
            price_table=prices,
        )
        completion = gateway.create(
            request or _request(), step_index=0, parent_span_id=None, rubric_version=rubric_version
        )
    return completion, load_trace(trace)[1]


def _spans_after_error(
    tmp_path: Path, mode: Mode, error: type[Exception], **kwargs: Any
) -> list[Span]:
    with pytest.raises(error):
        _call(tmp_path, mode, **kwargs)
    return load_trace(sorted(tmp_path.glob("trace-*.jsonl"))[-1])[1]


def test_record_then_replay_reproduces_content_usage_and_cost(tmp_path: Path) -> None:
    client = _Client(_completion())
    recorded, (first,) = _call(tmp_path, Record(client))  # type: ignore[arg-type]
    replayed, (second,) = _call(tmp_path, Replay())
    assert replayed.choices[0].message.content == recorded.choices[0].message.content
    assert isinstance(first, ModelCallSpan) and isinstance(second, ModelCallSpan)
    assert (first.cassette_hit, second.cassette_hit) == (False, True)
    assert second.usage == first.usage and second.micro_dollars == first.micro_dollars == 20
    assert len(client.calls) == 1


def test_record_reuses_an_existing_cassette_without_calling(tmp_path: Path) -> None:
    client = _Client(_completion())
    _call(tmp_path, Record(client))  # type: ignore[arg-type]
    calls: list[str] = []
    _call(tmp_path, Record(client, before_call=lambda: calls.append("x")))  # type: ignore[arg-type]
    assert len(client.calls) == 1 and calls == []


def test_live_never_saves_and_runs_before_call(tmp_path: Path) -> None:
    calls: list[str] = []
    _call(tmp_path, Live(_Client(_completion()), before_call=lambda: calls.append("x")))  # type: ignore[arg-type]
    assert calls == ["x"] and not (tmp_path / "c").exists()


def test_replay_miss_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(GatewayError, match="no cassette"):
        _call(tmp_path, Replay())


def test_api_error_writes_an_error_span_with_zero_usage(tmp_path: Path) -> None:
    error = openai.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))
    (span,) = _spans_after_error(tmp_path, Live(_Client(error=error)), openai.APIConnectionError)  # type: ignore[arg-type]
    assert isinstance(span, ModelCallSpan)
    assert (span.is_error, span.usage.prompt_tokens, span.micro_dollars) == (True, 0, 0)


def test_length_finish_reason_error_also_writes_a_span(tmp_path: Path) -> None:
    # A sibling of APIError, not a subclass: a plain `except openai.APIError` would miss it.
    error = openai.LengthFinishReasonError(completion=_completion())
    (span,) = _spans_after_error(
        tmp_path, Live(_Client(error=error)), openai.LengthFinishReasonError
    )  # type: ignore[arg-type]
    assert span.is_error


def test_unpriced_model_writes_real_usage_then_raises(tmp_path: Path) -> None:
    mode = Live(_Client(_completion(prompt=42)))  # type: ignore[arg-type]
    (span,) = _spans_after_error(tmp_path, mode, UnknownModelError, prices={})
    assert isinstance(span, ModelCallSpan)
    assert (span.is_error, span.usage.prompt_tokens, span.micro_dollars) == (True, 42, 0)


def test_rubric_version_makes_a_judge_span(tmp_path: Path) -> None:
    _, (span,) = _call(tmp_path, Live(_Client(_completion())), rubric_version="v1")  # type: ignore[arg-type]
    assert isinstance(span, ModelCallSpan) and (span.role, span.rubric_version) == ("judge", "v1")


def test_only_set_parameters_are_sent(tmp_path: Path) -> None:
    client = _Client(_completion())
    _call(tmp_path, Live(client), _request(max_tokens=10))  # type: ignore[arg-type]
    assert client.calls == [
        {"model": "test-model", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}
    ]


def test_reasoning_tokens_are_the_gap_and_are_priced(tmp_path: Path) -> None:
    usage = usage_from_completion(_completion(prompt=55, completion=16, total=119))
    assert (usage.reasoning_tokens, usage.total_tokens) == (48, 119)
    assert usage_from_completion(_completion()).reasoning_tokens == 0
    _, (span,) = _call(tmp_path, Live(_Client(_completion(55, 16, 119))))  # type: ignore[arg-type]
    assert isinstance(span, ModelCallSpan) and span.micro_dollars == 55 + (16 + 48) * 2


def test_cassette_key_depends_on_the_question_only() -> None:
    base = compute_cassette_key(_request())
    reordered = ModelRequest(messages=[{"content": "hi", "role": "user"}], model="test-model")
    assert compute_cassette_key(reordered) == base
    for changed in (
        _request(max_tokens=5),
        _request(tools=[{"type": "function"}]),
        _request(temperature=0.5),
    ):
        assert compute_cassette_key(changed) != base
    assert compute_cassette_key(_request(), trial=1) != compute_cassette_key(_request(), trial=2)
    assert compute_cassette_key(_request(), scope="a") != base


def test_cassette_store_round_trip_corrupt_file_and_atomic_save(tmp_path: Path) -> None:
    store = CassetteStore(tmp_path)
    record = CassetteRecord(completion={"id": "x"}, latency_ms=3)
    store.save("k", record)
    assert store.load("k") == record
    assert store.load("missing") is None
    assert [p.name for p in tmp_path.iterdir()] == ["k.json"]  # no temp file left
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    with pytest.raises(GatewayError, match="corrupt"):
        store.load("bad")


def test_role_is_stamped_and_before_call_can_stop_a_call(tmp_path: Path) -> None:
    class Stop(Exception):
        pass

    def stop() -> None:
        raise Stop

    with TraceWriter(tmp_path / "t.jsonl") as writer:
        writer.write_run(
            RunRecord(
                run_id="r",
                agent_name="a",
                model="m",
                prompt_hash="h",
                harness_version="0",
                llm_mode="live",
                started_at=datetime.now(UTC),
            )
        )
        user = ModelGateway(
            run_id="r",
            writer=writer,
            mode=Live(_Client(_completion())),
            cassettes=CassetteStore(tmp_path),
            price_table=_PRICES,
            role="user_sim",
        )  # type: ignore[arg-type]
        user.create(_request(), step_index=0, parent_span_id=None)
        client = _Client(_completion())
        stopped = ModelGateway(
            run_id="r",
            writer=writer,
            mode=Live(client, before_call=stop),
            cassettes=CassetteStore(tmp_path),
            price_table=_PRICES,
        )  # type: ignore[arg-type]
        with pytest.raises(Stop):
            stopped.create(_request(), step_index=1, parent_span_id=None)
    (span,) = load_trace(tmp_path / "t.jsonl")[1]  # the stopped call wrote nothing
    assert isinstance(span, ModelCallSpan) and span.role == "user_sim"
    assert client.calls == []


def test_deepseek_requests_switch_thinking_off() -> None:
    # Thinking is on by default and then ignores temperature; other providers get no extra field.
    from types import SimpleNamespace

    from tripwire.llm.gateway import _send

    seen: list[dict[str, Any]] = []

    def create(**kwargs: Any) -> str:
        seen.append(kwargs)
        return "completion"

    def fake(base_url: str) -> Any:
        return SimpleNamespace(
            base_url=base_url, chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )

    request = ModelRequest(model="deepseek-flash", messages=[], max_tokens=100)
    _send(fake("https://api.deepseek.com/"), request)
    _send(fake("https://openrouter.ai/api/v1/"), request)
    assert seen[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "extra_body" not in seen[1]


class _Guard:
    def __init__(self) -> None:
        self.settled: list[TokenUsage | None] = []

    def reserve(self, model: str, request_bytes: int, max_tokens: int) -> int:
        assert request_bytes > 0 and max_tokens == 100
        return 7

    def settle(self, reserved: int, model: str, usage: TokenUsage | None) -> None:
        assert reserved == 7
        self.settled.append(usage)


def test_a_capped_call_reserves_then_settles_even_when_it_fails() -> None:
    from types import SimpleNamespace

    from tripwire.llm.gateway import _call_api

    def failing(**_: Any) -> None:
        raise ConnectionError("dropped")

    client: Any = SimpleNamespace(
        base_url="x", chat=SimpleNamespace(completions=SimpleNamespace(create=failing))
    )
    guard = _Guard()
    with pytest.raises(ConnectionError):
        _call_api(client, ModelRequest(model="m", messages=[], max_tokens=100), guard)
    assert guard.settled == [None]  # unknown usage: the ledger keeps the full reservation


def test_a_capped_call_without_max_tokens_is_refused() -> None:
    from tripwire.llm.gateway import _call_api

    with pytest.raises(GatewayError, match="max_tokens"):
        _call_api(None, ModelRequest(model="m", messages=[]), _Guard())  # type: ignore[arg-type]
