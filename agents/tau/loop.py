"""One τ²-bench episode through TripWire's own loop (SPEC-tau-adapter.md § Episode loop).

```
agent opener -> user_sim
loop:
    user_sim call -> message, or a stop token -> end episode (completed)
    agent calls until it sends a message:
        tool_calls -> env.call_tool for each, one role="tool" message each, continue agent
        message    -> hand to user_sim
stop on: user stop token | max_steps | error; DailyQuotaReached propagates to the caller
reward = env.reward(transcript) only when the episode ended on a user stop token
```

A step is one model call, agent or user. `DailyQuotaReached` is deliberately not caught: an
episode cut by a free tier's quota is not an agent failure, so the suite runner discards it
instead of scoring it.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict, Field

from agents.tau.user_sim import CallWrapper, UserSimulator
from tripwire.bench.protocol import TauDomain, TauTask, is_user_stop
from tripwire.bench.quota import DailyQuotaReached
from tripwire.core import (
    AgentRunSpan,
    ToolCallSpan,
    TraceWriter,
    finish_run,
    new_span_id,
    start_run,
)
from tripwire.cost.prices import price_call
from tripwire.llm.gateway import ModelGateway, ModelRequest, usage_from_completion

HARNESS_VERSION = "0.1.0"
_PROMPT_DIR = Path(__file__).parent
_RESULT_TRUNCATE_BYTES = 16_384

Outcome = Literal["completed", "budget_exceeded", "error"]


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
    # The "removed tool description" regression: drop every tool's function-level description,
    # keeping names and parameter schemas.
    strip_tool_descriptions: bool = False
    max_steps: int = Field(default=30, ge=1)  # model calls, agent and user together
    # Separate limits: a reasoning agent (Nemotron) spends tokens thinking before it answers, and
    # a reply cut off by our own limit must not count against it. 8,192 is free on every provider
    # in use; the simulated user does not reason and keeps 2,000.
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


def load_system_prompt(prompt_file: str, policy: str) -> str:
    template = (_PROMPT_DIR / prompt_file).read_text(encoding="utf-8")
    # str.replace, not str.format: domain policies are free text and may contain braces.
    return template.replace("{policy}", policy)


def agent_tool_schemas(
    schemas: list[dict[str, Any]], *, strip_descriptions: bool
) -> list[dict[str, Any]]:
    if not strip_descriptions:
        return schemas
    stripped = []
    for schema in schemas:
        function = {k: v for k, v in schema["function"].items() if k != "description"}
        stripped.append({**schema, "function": function})
    return stripped


def run_episode(
    *,
    domain: TauDomain,
    task: TauTask,
    trial: int,
    config: EpisodeConfig,
    agent_gateway: ModelGateway,
    user_gateway: ModelGateway,
    writer: TraceWriter,
    run_id: str,
    suite_run_id: str | None = None,
    agent_call: CallWrapper | None = None,
    user_call: CallWrapper | None = None,
) -> EpisodeResult:
    """Run one episode and write its trace. `agent_call` / `user_call` wrap each model call
    (the suite runner passes 429 retry there). Raises `DailyQuotaReached` unchanged."""
    env = domain.new_env(task)
    system_prompt = load_system_prompt(config.prompt_file, domain.policy_text())
    tools = agent_tool_schemas(
        env.tool_schemas(), strip_descriptions=config.strip_tool_descriptions
    )

    run = start_run(
        run_id=run_id,
        agent_name="tau",
        model=config.agent_model,
        system_prompt=system_prompt,
        harness_version=HARNESS_VERSION,
        llm_mode=agent_gateway.mode,
        suite_run_id=suite_run_id,
        case_id=f"{task.domain}/{task.task_id}",
    ).model_copy(
        update={
            "benchmark": "tau2",
            "domain": task.domain,
            "task_id": task.task_id,
            "trial": trial,
            "config": config.name,
            "agent_provider": config.agent_provider,
            "user_model": config.user_model,
            "user_provider": config.user_provider,
            "agent_temperature": config.agent_temperature,
            "user_temperature": config.user_temperature,
        }
    )
    writer.write_run(run)

    root_span_id = new_span_id()
    started = time.monotonic()
    user = UserSimulator(
        gateway=user_gateway,
        model=config.user_model,
        system_prompt=task.user_system_prompt,
        temperature=config.user_temperature,
        max_tokens=config.user_max_tokens,
    )
    transcript: list[dict[str, Any]] = [{"role": "assistant", "content": task.agent_opener}]
    agent_messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "assistant", "content": task.agent_opener},
    ]
    user.hear(task.agent_opener)

    outcome: Outcome = "completed"
    error: str | None = None
    step = 0
    agent_calls = 0
    user_calls = 0
    agent_micro_dollars = 0

    try:
        while True:
            if step >= config.max_steps:
                outcome = "budget_exceeded"
                break
            user_text = user.respond(step_index=step, parent_span_id=root_span_id, call=user_call)
            step += 1
            user_calls += 1
            transcript.append({"role": "user", "content": user_text})
            if is_user_stop(user_text):
                break
            agent_messages.append({"role": "user", "content": user_text})

            agent_text: str | None = None
            while agent_text is None:
                if step >= config.max_steps:
                    outcome = "budget_exceeded"
                    break
                request = ModelRequest(
                    model=config.agent_model,
                    messages=list(agent_messages),
                    tools=tools,
                    max_tokens=config.agent_max_tokens,
                    temperature=config.agent_temperature,
                )
                completion = _call(agent_gateway, request, step, root_span_id, agent_call)
                agent_calls += 1
                agent_micro_dollars += price_call(
                    config.agent_model,
                    usage_from_completion(completion),
                    table=agent_gateway.price_table,
                )
                choice = completion.choices[0]
                message = choice.message
                # Echo back as raw a dict as the API accepts, minus nulls (see
                # agents/inbox_triage/loop.py: Gemini needs thought signatures kept and rejects
                # explicit nulls).
                agent_messages.append(
                    {k: v for k, v in message.model_dump(mode="json").items() if v is not None}
                )
                if message.tool_calls:
                    # Some providers report finish_reason="stop" alongside tool calls, so the
                    # presence of tool calls decides, not finish_reason.
                    calls_for_transcript = []
                    results = []
                    for tc in message.tool_calls:
                        name, arguments = _parse_tool_call(tc)
                        result = _run_tool(
                            env=env,
                            writer=writer,
                            run_id=run_id,
                            parent_span_id=root_span_id,
                            step_index=step,
                            call_id=tc.id,
                            name=name,
                            arguments=arguments,
                        )
                        calls_for_transcript.append(
                            {"id": tc.id, "name": name, "arguments": arguments}
                        )
                        results.append((tc.id, result))
                    transcript.append(
                        {
                            "role": "assistant",
                            "content": message.content,
                            "tool_calls": calls_for_transcript,
                        }
                    )
                    for call_id, result in results:
                        agent_messages.append(
                            {"role": "tool", "tool_call_id": call_id, "content": result.content}
                        )
                        transcript.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "content": result.content,
                                "error": result.error,
                            }
                        )
                    step += 1
                elif choice.finish_reason in ("stop", None):
                    agent_text = message.content or ""
                    transcript.append({"role": "assistant", "content": agent_text})
                    step += 1
                else:
                    outcome = "error"
                    error = f"unhandled finish_reason={choice.finish_reason!r}"
                    step += 1
                    break
            if outcome != "completed":
                break
            assert agent_text is not None
            user.hear(agent_text)
    except DailyQuotaReached:
        raise
    except Exception as exc:
        # Broad on purpose, as in inbox_triage: record and stop. The gateway already wrote an
        # is_error span for a failed model call before raising.
        outcome = "error"
        error = f"{type(exc).__name__}: {exc}"

    reward: float | None = None
    if outcome == "completed":
        try:
            reward = env.reward(transcript)
        except Exception as exc:
            outcome = "error"
            error = f"reward failed: {type(exc).__name__}: {exc}"

    writer.append(
        AgentRunSpan(
            span_id=root_span_id,
            parent_span_id=None,
            run_id=run_id,
            step_index=0,
            started_at=datetime.now(UTC),
            latency_ms=int((time.monotonic() - started) * 1000),
            step_count=step,
            total_micro_dollars=agent_micro_dollars,
        )
    )
    writer.write_run(
        finish_run(run, outcome=outcome, error=error).model_copy(update={"reward": reward})
    )
    return EpisodeResult(
        run_id=run_id,
        outcome=outcome,
        reward=reward,
        step_count=step,
        agent_calls=agent_calls,
        user_calls=user_calls,
        error=error,
    )


def _call(
    gateway: ModelGateway,
    request: ModelRequest,
    step: int,
    parent_span_id: str,
    wrapper: Callable[[Callable[[], ChatCompletion]], ChatCompletion] | None,
) -> ChatCompletion:
    def make_call() -> ChatCompletion:
        return gateway.create(request, step_index=step, parent_span_id=parent_span_id)

    return wrapper(make_call) if wrapper is not None else make_call()


def _parse_tool_call(tc: Any) -> tuple[str, dict[str, Any]]:
    """Name and parsed arguments. Malformed or non-object arguments become `{}`: the environment
    then returns its own error for the missing arguments, and the transcript records exactly the
    `{}` it received, so τ²-bench's replay of the episode sees the same call and the same error."""
    if getattr(tc, "type", "function") != "function":
        return "unsupported_tool_call", {}
    try:
        parsed = json.loads(tc.function.arguments or "{}")
    except json.JSONDecodeError:
        return tc.function.name, {}
    return tc.function.name, parsed if isinstance(parsed, dict) else {}


def _run_tool(
    *,
    env: Any,
    writer: TraceWriter,
    run_id: str,
    parent_span_id: str,
    step_index: int,
    call_id: str,
    name: str,
    arguments: dict[str, Any],
) -> Any:
    started_at = datetime.now(UTC)
    start = time.monotonic()
    result = env.call_tool(call_id, name, arguments)
    encoded = result.content.encode("utf-8")
    writer.append(
        ToolCallSpan(
            span_id=new_span_id(),
            parent_span_id=parent_span_id,
            run_id=run_id,
            step_index=step_index,
            started_at=started_at,
            latency_ms=int((time.monotonic() - start) * 1000),
            is_error=result.error,
            tool_name=name,
            arguments=arguments,
            result_summary=encoded[:_RESULT_TRUNCATE_BYTES].decode("utf-8", errors="ignore"),
            result_bytes=len(encoded),
        )
    )
    return result
