"""The model gateway: every call writes one span, and calls are recorded to or replayed from
cassettes (ADR-0002).

The mode is a tagged union, so each mode carries exactly what it needs:

- `Replay`: cassettes only; no client, never the network. A miss is an error.
- `Record`: replays a request that already has a cassette and calls the API only on a miss,
  saving the answer. An episode cut off by a daily quota resumes this way for free.
- `Live`: calls the API, saves nothing.

`before_call` runs right before each real API call (never on a cassette hit): the quota tracker
uses it to stop before a free tier's daily cap.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, assert_never, cast

import openai
from openai import OpenAI
from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from tripwire.core.ids import new_span_id
from tripwire.core.records import ModelCallSpan, TokenUsage
from tripwire.core.redact import redact
from tripwire.core.store import TraceWriter
from tripwire.cost.budget import PeakHours, blocked
from tripwire.cost.prices import PRICE_TABLE, PriceEntry, UnknownModelError, price_call


class GatewayError(Exception):
    """A replay request has no cassette, or a cassette file is corrupt."""


# A call to one of these costs money, so it is never sent without a spend guard.
# Gemini is listed because its key may bill, and code cannot see which kind of key it has.
PAID_HOSTS = ("api.deepseek.com", "generativelanguage.googleapis.com")


class SpendGuard(Protocol):
    """Asked before each real API call; raising refuses the call (tripwire.cost.budget)."""

    def reserve(self, model: str, request_bytes: int, max_tokens: int) -> int: ...

    def settle(self, reserved: int, model: str, usage: TokenUsage | None) -> None: ...


@dataclass(frozen=True)
class Replay:
    kind: Literal["replay"] = "replay"


@dataclass(frozen=True)
class Record:
    client: OpenAI
    before_call: Callable[[], None] | None = None
    spend: SpendGuard | None = None
    kind: Literal["record"] = "record"


@dataclass(frozen=True)
class Live:
    client: OpenAI
    before_call: Callable[[], None] | None = None
    spend: SpendGuard | None = None
    kind: Literal["live"] = "live"


type Mode = Replay | Record | Live


class ModelRequest(BaseModel):
    """The SDK's own `chat.completions.create` parameters, so building one is a passthrough.
    The request owns its message list: a shared, mutated list would change the cassette key."""

    model_config = ConfigDict(frozen=True)

    model: str
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None
    max_tokens: int | None = None
    temperature: float | None = None


class CassetteRecord(BaseModel):
    """The raw response and its latency. No cost: cost is always re-derived from usage, so a
    price-table change never leaves stale figures."""

    model_config = ConfigDict(frozen=True)

    completion: dict[str, JsonValue]
    latency_ms: int = Field(ge=0)


def compute_cassette_key(
    request: ModelRequest, *, trial: int | None = None, scope: str | None = None
) -> str:
    """SHA-256 over what determines the answer: every request field, including `max_tokens`
    (a smaller cap can flip finish_reason to "length"). `temperature`, `trial` and `scope` join
    only when set, so older cassettes keep their keys. `trial` separates repeated samples of one
    request (or pass^k would measure one sample k times); `scope` names the benchmark task, so
    two tasks with matching opening turns never share an answer."""
    payload = request.model_dump(exclude={"temperature"}) | {
        k: v
        for k, v in {"temperature": request.temperature, "trial": trial, "scope": scope}.items()
        if v is not None
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class CassetteStore:
    """One JSON file per key. Pass an absolute directory unless running from the repo root."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir

    def load(self, key: str) -> CassetteRecord | None:
        path = self._base_dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            return CassetteRecord.model_validate_json(path.read_text(encoding="utf-8"))
        except ValidationError as exc:
            raise GatewayError(f"{path}: corrupt cassette; delete it and re-record") from exc

    def save(self, key: str, record: CassetteRecord) -> None:
        path = self._base_dir / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write a temp file and rename: a crash mid-write never leaves a half-written cassette.
        tmp = path.with_suffix(f".json.tmp-{os.getpid()}")
        tmp.write_text(redact(record.model_dump_json(indent=2)), encoding="utf-8")
        tmp.replace(path)


class ModelGateway:
    """One gateway per run: `run_id` is stamped on every span. `role` keeps agent and simulated
    user calls apart; `trial` and `cassette_scope` go into every cassette key."""

    def __init__(  # noqa: PLR0913 - all keyword-only configuration
        self,
        *,
        run_id: str,
        writer: TraceWriter,
        mode: Mode,
        cassettes: CassetteStore,
        price_table: Mapping[str, PriceEntry] = PRICE_TABLE,
        role: Literal["agent", "user_sim"] = "agent",
        trial: int | None = None,
        cassette_scope: str | None = None,
    ) -> None:
        self.mode = mode
        self.price_table = price_table
        self._run_id = run_id
        self._writer = writer
        self._cassettes = cassettes
        self._role = role
        self._trial = trial
        self._scope = cassette_scope

    def create(
        self,
        request: ModelRequest,
        *,
        step_index: int,
        parent_span_id: str | None,
        rubric_version: str | None = None,
    ) -> ChatCompletion:
        """One call, one span. A `rubric_version` makes it a judge call. An API failure and an
        unpriced model still write an `is_error` span before raising."""
        key = compute_cassette_key(request, trial=self._trial, scope=self._scope)
        span: dict[str, Any] = {
            "span_id": new_span_id(),
            "parent_span_id": parent_span_id,
            "run_id": self._run_id,
            "step_index": step_index,
            "model": request.model,
            "cassette_key": key,
        }
        cached = None if isinstance(self.mode, Live) else self._cassettes.load(key)
        match self.mode:
            case Replay() | Record() if cached is not None:
                completion = ChatCompletion.model_validate(cached.completion)
                latency_ms = cached.latency_ms
            case Replay():
                raise GatewayError(
                    f"no cassette for {key} in replay mode; re-record with --mode record"
                )
            case Record(client, before_call, spend) | Live(client, before_call, spend):
                if before_call is not None:
                    before_call()
                start = time.monotonic()
                try:
                    completion = _call_api(client, request, spend)
                except (
                    openai.APIError,
                    openai.LengthFinishReasonError,
                    openai.ContentFilterFinishReasonError,
                ):
                    self._write(
                        span, rubric_version, latency_ms=_since(start), usage=None, hit=False
                    )
                    raise
                latency_ms = _since(start)
                if isinstance(self.mode, Record):
                    record = CassetteRecord(
                        completion=completion.model_dump(mode="json"), latency_ms=latency_ms
                    )
                    self._cassettes.save(key, record)
            case _:
                assert_never(self.mode)
        span["stop_reason"] = completion.choices[0].finish_reason if completion.choices else None
        self._write(
            span,
            rubric_version,
            latency_ms=latency_ms,
            usage=usage_from_completion(completion),
            hit=cached is not None,
        )
        return completion

    def _write(
        self,
        span: dict[str, Any],
        rubric_version: str | None,
        *,
        latency_ms: int,
        usage: TokenUsage | None,
        hit: bool,
    ) -> None:
        """A failed call has no usage: it is written as zero with `is_error=True`, which keeps it
        from being misread as a free call. An unpriced model is written, then raises."""
        error: UnknownModelError | None = None
        micro_dollars = 0
        if usage is not None:
            try:
                micro_dollars = price_call(span["model"], usage, table=self.price_table)
            except UnknownModelError as exc:
                error = exc
        fields = span | {
            "started_at": datetime.now(UTC),
            "latency_ms": latency_ms,
            "usage": usage or TokenUsage(prompt_tokens=0, completion_tokens=0),
            "micro_dollars": micro_dollars,
            "cassette_hit": hit,
            "is_error": usage is None or error is not None,
            "stop_reason": span.get("stop_reason"),
        }
        role = self._role if rubric_version is None else "judge"
        self._writer.append(ModelCallSpan(role=role, rubric_version=rubric_version, **fields))
        if error is not None:
            raise error


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _call_api(client: OpenAI, request: ModelRequest, spend: SpendGuard | None) -> ChatCompletion:
    paid = any(host in str(getattr(client, "base_url", "")) for host in PAID_HOSTS)
    # The one place every paid call passes, so the off-peak rule holds for every command and script.
    # `offline` marks the route fingerprint's stub transport, which reaches no network.
    if paid and not getattr(spend, "offline", False) and blocked(_utc_now()):
        raise PeakHours("paid calls are made off-peak only; nothing was sent")
    if spend is None:
        if paid:
            raise GatewayError(
                "refusing a paid call with no spend reservation; pass a SpendLedger (--max-spend)"
            )
        return _send(client, request)
    if request.max_tokens is None:
        raise GatewayError("a capped call needs max_tokens: without it the cost has no bound")
    size = len(request.model_dump_json(exclude_none=True).encode())
    reserved = spend.reserve(request.model, size, request.max_tokens)
    usage: TokenUsage | None = None  # unknown after a failure: the full reservation is charged
    try:
        completion = _send(client, request)
        usage = usage_from_completion(completion) if completion.usage else None
    except openai.RateLimitError:
        usage = TokenUsage(prompt_tokens=0, completion_tokens=0)  # refused, so not billed
        raise
    finally:
        spend.settle(reserved, request.model, usage)
    return completion


def _send(client: OpenAI, request: ModelRequest) -> ChatCompletion:
    kwargs = request.model_dump(exclude_none=True)
    if "api.deepseek.com" in str(getattr(client, "base_url", "")):
        # Thinking is on by default and then ignores `temperature`: turn it off so the
        # temperature-0 setting holds and no reasoning_content must be echoed back.
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    return cast("ChatCompletion", client.chat.completions.create(**kwargs))


def usage_from_completion(completion: ChatCompletion) -> TokenUsage:
    """Reasoning tokens are the gap between the reported total and prompt + completion: Gemini 3
    bills hidden thinking tokens without itemizing them (live, 2026-09-23)."""
    usage = completion.usage
    if usage is None:
        return TokenUsage(prompt_tokens=0, completion_tokens=0)
    details = usage.prompt_tokens_details
    return TokenUsage(
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        reasoning_tokens=max(0, usage.total_tokens - usage.prompt_tokens - usage.completion_tokens),
        cached_prompt_tokens=(details.cached_tokens or 0) if details else 0,
    )


def _since(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
