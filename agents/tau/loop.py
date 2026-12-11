"""One τ²-bench episode through TripWire's own loop (SPEC-tau-adapter.md § Episode loop).

Turns alternate: the simulated user speaks, then the agent calls tools until it sends a message.
Every step is one model call through the gateway, so each is recorded and replayable. The user
sees only agent messages (as `user` turns, its own replies as `assistant`), never tool calls.

The episode ends on a user stop token (completed, then scored by τ²-bench's reward), max steps,
or an error. `DailyQuotaReached` and transient provider errors (timeout, connection, 5xx)
propagate: an episode cut short by quota or the network is not an agent failure, so the suite
runner discards it instead of scoring it.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from openai.types.chat import ChatCompletion, ChatCompletionMessageToolCallUnion
from pydantic import BaseModel, ConfigDict, Field

from tripwire.bench.protocol import TauDomain, TauEnv, TauTask, is_user_stop
from tripwire.bench.quota import EPISODE_STOPS
from tripwire.core.ids import new_span_id
from tripwire.core.records import AgentRunSpan, RunRecord, ToolCallSpan
from tripwire.core.store import TraceWriter
from tripwire.cost.prices import price_call
from tripwire.llm.gateway import ModelGateway, ModelRequest, usage_from_completion

HARNESS_VERSION = "0.1.0"
_RESULT_TRUNCATE_BYTES = 16_384

type Outcome = Literal["completed", "budget_exceeded", "error"]
type Speaker = Literal["user", "agent"]
type CallWrapper = Callable[[Callable[[], ChatCompletion]], ChatCompletion]
type Message = dict[str, Any]


class EpisodeError(Exception):
    """The episode cannot continue: a cut-off user reply or an unknown finish reason."""


class EpisodeConfig(BaseModel):
    """One agent configuration under test, plus the shared simulated user."""

    model_config = ConfigDict(frozen=True)

    name: str = "baseline"
    agent_model: str
    agent_provider: str | None = None
    agent_temperature: float | None = 0.0
    user_model: str
    user_provider: str | None = None
    user_temperature: float | None = 0.0
    prompt_file: str = "prompt.md"
    # The "removed tool description" regression: drop every tool's function-level description.
    strip_tool_descriptions: bool = False
    max_steps: int = Field(default=30, ge=1)  # model calls, agent and user together
    # A reasoning agent spends tokens thinking before it answers; a reply cut off by our own limit
    # must not count against it. The simulated user does not reason.
    agent_max_tokens: int = Field(default=8_192, ge=1)
    user_max_tokens: int = Field(default=2_000, ge=1)


class EpisodeResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    outcome: Outcome
    reward: float | None
    step_count: int
    agent_calls: int
    user_calls: int
    error: str | None = None


@dataclass(frozen=True)
class Seat:
    """One side of the conversation: its gateway, and an optional wrapper around each call (the
    suite runner passes 429 retry there)."""

    gateway: ModelGateway
    wrap: CallWrapper | None = None


def _tools(env: TauEnv, *, strip_descriptions: bool) -> list[dict[str, Any]]:
    return [
        {**s, "function": {k: v for k, v in s["function"].items() if k != "description"}}
        if strip_descriptions
        else s
        for s in env.tool_schemas()
    ]


@dataclass
class _Conversation:
    config: EpisodeConfig
    env: TauEnv
    tools: list[dict[str, Any]]
    writer: TraceWriter
    run_id: str
    root: str
    transcript: list[Message]
    agent_messages: list[Message]
    user_messages: list[Message]
    calls: dict[Speaker, int] = field(default_factory=lambda: {"user": 0, "agent": 0})
    agent_micro_dollars: int = 0

    def _call(
        self, speaker: Speaker, seat: Seat, request: ModelRequest, step: int
    ) -> ChatCompletion:
        def make() -> ChatCompletion:
            return seat.gateway.create(request, step_index=step, parent_span_id=self.root)

        self.calls[speaker] += 1
        return seat.wrap(make) if seat.wrap is not None else make()

    def user_turn(self, seat: Seat, step: int) -> bool:
        """The user's reply; True when it ends the episode."""
        request = ModelRequest(
            model=self.config.user_model,
            messages=list(self.user_messages),
            max_tokens=self.config.user_max_tokens,
            temperature=self.config.user_temperature,
        )
        choice = self._call("user", seat, request, step).choices[0]
        text = choice.message.content or ""
        if choice.finish_reason == "length" and not text.strip():
            # A reasoning model can spend its whole budget thinking; scoring the agent on a turn
            # the user never took would be wrong.
            raise EpisodeError(f"simulated user hit max_tokens={self.config.user_max_tokens}")
        self.user_messages.append({"role": "assistant", "content": text})
        self.transcript.append({"role": "user", "content": text})
        self.agent_messages.append({"role": "user", "content": text})
        return is_user_stop(text)

    def agent_turn(self, seat: Seat, step: int) -> bool:
        """One agent call; True when the agent sent a message (the user's turn next)."""
        request = ModelRequest(
            model=self.config.agent_model,
            messages=list(self.agent_messages),
            tools=self.tools,
            max_tokens=self.config.agent_max_tokens,
            temperature=self.config.agent_temperature,
        )
        completion = self._call("agent", seat, request, step)
        self.agent_micro_dollars += price_call(
            self.config.agent_model,
            usage_from_completion(completion),
            table=seat.gateway.price_table,
        )
        choice = completion.choices[0]
        message = choice.message
        # Echo back as raw a dict as the API accepts, minus nulls: Gemini needs its thought
        # signatures kept and rejects explicit nulls.
        echoed = message.model_dump(mode="json")
        self.agent_messages.append({k: v for k, v in echoed.items() if v is not None})
        if message.tool_calls:  # decides even when a provider says finish_reason="stop"
            self._run_tools(message.content, message.tool_calls, step)
            return False
        if choice.finish_reason not in ("stop", None):
            raise EpisodeError(f"unhandled finish_reason={choice.finish_reason!r}")
        text = message.content or ""
        self.transcript.append({"role": "assistant", "content": text})
        self.user_messages.append({"role": "user", "content": text})
        return True

    def _run_tools(
        self, content: str | None, tool_calls: list[ChatCompletionMessageToolCallUnion], step: int
    ) -> None:
        parsed = [(tc.id, *_parse_tool_call(tc)) for tc in tool_calls]
        calls = [{"id": i, "name": n, "arguments": a} for i, n, a in parsed]
        self.transcript.append({"role": "assistant", "content": content, "tool_calls": calls})
        for call_id, name, arguments in parsed:
            started_at, start = datetime.now(UTC), time.monotonic()
            result = self.env.call_tool(call_id, name, arguments)
            encoded = result.content.encode()
            self.writer.append(
                ToolCallSpan(
                    span_id=new_span_id(),
                    parent_span_id=self.root,
                    run_id=self.run_id,
                    step_index=step,
                    started_at=started_at,
                    latency_ms=int((time.monotonic() - start) * 1000),
                    is_error=result.error,
                    tool_name=name,
                    arguments=arguments,
                    result_summary=encoded[:_RESULT_TRUNCATE_BYTES].decode(errors="ignore"),
                    result_bytes=len(encoded),
                )
            )
            tool_message = {"role": "tool", "tool_call_id": call_id, "content": result.content}
            self.agent_messages.append(tool_message)
            self.transcript.append({**tool_message, "error": result.error})


def _play(conversation: _Conversation, user: Seat, agent: Seat) -> tuple[Outcome, str | None]:
    speaker: Speaker = "user"
    try:
        for step in range(conversation.config.max_steps):
            if speaker == "user":
                if conversation.user_turn(user, step):
                    return "completed", None
                speaker = "agent"
            elif conversation.agent_turn(agent, step):
                speaker = "user"
    except EPISODE_STOPS:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure ends the episode; a failed call already wrote its span
        return "error", f"{type(exc).__name__}: {exc}"
    return "budget_exceeded", None


def run_episode(  # noqa: PLR0913 - every argument is a distinct dependency of one episode
    *,
    domain: TauDomain,
    task: TauTask,
    trial: int,
    config: EpisodeConfig,
    agent: Seat,
    user: Seat,
    writer: TraceWriter,
    run_id: str,
    suite_run_id: str | None = None,
) -> EpisodeResult:
    """Run one episode and write its trace. Raises `DailyQuotaReached` and transient provider
    errors unchanged."""
    env = domain.new_env(task)
    template = (Path(__file__).parent / config.prompt_file).read_text(encoding="utf-8")
    # str.replace, not str.format: domain policies are free text and may contain braces.
    system_prompt = template.replace("{policy}", domain.policy_text())
    run = RunRecord(
        run_id=run_id,
        suite_run_id=suite_run_id,
        agent_name="tau",
        model=config.agent_model,
        prompt_hash=hashlib.sha256(system_prompt.encode()).hexdigest(),
        harness_version=HARNESS_VERSION,
        llm_mode=agent.gateway.mode.kind,
        started_at=datetime.now(UTC),
        benchmark="tau2",
        domain=task.domain,
        task_id=task.task_id,
        trial=trial,
        config=config.name,
        agent_provider=config.agent_provider,
        user_model=config.user_model,
        user_provider=config.user_provider,
        agent_temperature=config.agent_temperature,
        user_temperature=config.user_temperature,
    )
    writer.write_run(run)
    started = time.monotonic()
    opener: Message = {"role": "assistant", "content": task.agent_opener}
    conversation = _Conversation(
        config=config,
        env=env,
        tools=_tools(env, strip_descriptions=config.strip_tool_descriptions),
        writer=writer,
        run_id=run_id,
        root=new_span_id(),
        transcript=[opener],
        agent_messages=[{"role": "system", "content": system_prompt}, opener],
        user_messages=[
            {"role": "system", "content": task.user_system_prompt},
            {"role": "user", "content": task.agent_opener},
        ],
    )
    outcome, error = _play(conversation, user, agent)
    reward: float | None = None
    if outcome == "completed":
        try:
            reward = env.reward(conversation.transcript)
        except Exception as exc:  # noqa: BLE001 - τ²-bench's checker may raise anything
            outcome, error = "error", f"reward failed: {type(exc).__name__}: {exc}"

    steps = sum(conversation.calls.values())
    writer.append(
        AgentRunSpan(
            span_id=conversation.root,
            parent_span_id=None,
            run_id=run_id,
            step_index=0,
            started_at=datetime.now(UTC),
            latency_ms=int((time.monotonic() - started) * 1000),
            step_count=steps,
            total_micro_dollars=conversation.agent_micro_dollars,
        )
    )
    finished = {"finished_at": datetime.now(UTC), "outcome": outcome, "error": error}
    writer.write_run(run.model_copy(update={**finished, "reward": reward}))
    return EpisodeResult(
        run_id=run_id,
        outcome=outcome,
        reward=reward,
        step_count=steps,
        agent_calls=conversation.calls["agent"],
        user_calls=conversation.calls["user"],
        error=error,
    )


def _parse_tool_call(tc: ChatCompletionMessageToolCallUnion) -> tuple[str, dict[str, Any]]:
    """Name and parsed arguments. Malformed or non-object arguments become `{}`: the environment
    returns its own error for them, and τ²-bench's replay sees the same `{}` and the same error."""
    if tc.type != "function":
        return "unsupported_tool_call", {}
    try:
        parsed = json.loads(tc.function.arguments or "{}")
    except json.JSONDecodeError:
        parsed = {}
    return tc.function.name, parsed if isinstance(parsed, dict) else {}
