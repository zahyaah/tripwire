"""Test doubles for the τ²-bench adapter: an in-memory domain implementing
`tripwire.bench.protocol`, and scripted model clients. No `tau2`, no network."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from openai.types.chat import ChatCompletion

from tripwire.bench.protocol import Domain, TauTask, ToolResult
from tripwire.cost.prices import PriceEntry
from tripwire.llm.cassettes import CassetteStore

PRICE_TABLE = {
    model: PriceEntry(
        model=model,
        as_of=date(2026, 1, 1),
        prompt_micro_dollars_per_million=0,
        completion_micro_dollars_per_million=0,
        billable=False,
    )
    for model in ("agent-model", "user-model")
}

_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "Look up an order.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_order",
            "description": "Cancel a pending order.",
            "parameters": {
                "type": "object",
                "properties": {"order_id": {"type": "string"}},
                "required": ["order_id"],
            },
        },
    },
]


class FakeEnv:
    def __init__(self) -> None:
        self.orders = {"W1": "pending"}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.reward_transcripts: list[list[dict[str, Any]]] = []

    def tool_schemas(self) -> list[dict[str, Any]]:
        return _TOOLS

    def call_tool(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((name, arguments))
        order_id = arguments.get("order_id")
        if order_id not in self.orders:
            return ToolResult(content="Error: order not found", error=True)
        if name == "get_order":
            return ToolResult(content=json.dumps({"order_id": order_id, "status": "pending"}))
        if name == "cancel_order":
            self.orders[order_id] = "cancelled"
            return ToolResult(content=json.dumps({"order_id": order_id, "status": "cancelled"}))
        return ToolResult(content=f"Error: unknown tool {name}", error=True)

    def reward(self, transcript: list[dict[str, Any]]) -> float:
        self.reward_transcripts.append(transcript)
        return 1.0 if self.orders["W1"] == "cancelled" else 0.0


class FakeDomain:
    def __init__(self) -> None:
        self.envs: list[FakeEnv] = []

    @property
    def name(self) -> Domain:
        return "retail"

    def task_ids(self, split: str) -> list[str]:
        return ["0"]

    def load_task(self, task_id: str) -> TauTask:
        return TauTask(
            domain="retail",
            task_id=task_id,
            user_system_prompt="You want order W1 cancelled.",
            agent_opener="Hi! How can I help you today?",
        )

    def new_env(self, task: TauTask) -> FakeEnv:
        env = FakeEnv()
        self.envs.append(env)
        return env

    def policy_text(self) -> str:
        return "Cancel pending orders on request. {not a format field}"


def completion(
    *,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str | None = None,
    model: str = "agent-model",
) -> ChatCompletion:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return ChatCompletion.model_validate(
        {
            "id": "chatcmpl-test",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish_reason or ("tool_calls" if tool_calls else "stop"),
                    "logprobs": None,
                    "message": message,
                }
            ],
            "created": 1,
            "model": model,
            "object": "chat.completion",
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
        }
    )


def tool_call(call_id: str, name: str, arguments: dict[str, Any] | str) -> dict[str, Any]:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": raw}}


class ScriptedClient:
    """Returns completions in call order and records every request's kwargs."""

    def __init__(self, script: list[ChatCompletion | Exception]) -> None:
        self._script = list(script)
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _Completions:
            def create(self, **kwargs: Any) -> ChatCompletion:
                outer.requests.append(kwargs)
                if not outer._script:
                    raise AssertionError("scripted client ran out of responses")
                item = outer._script.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

            def stream(self, **kwargs: Any) -> Any:
                # The gateway streams above STREAMING_MAX_TOKENS_THRESHOLD (the agent's 8,192
                # limit does); same script, wrapped in the SDK's context-manager shape.
                result = self.create(**kwargs)
                outer.requests[-1]["_streamed"] = True

                class _Stream:
                    def __enter__(self) -> Any:
                        return self

                    def __exit__(self, *exc: object) -> None:
                        return None

                    def get_final_completion(self) -> ChatCompletion:
                        return result

                return _Stream()

        self.chat = type("Chat", (), {"completions": _Completions()})()


Script = list[ChatCompletion | Exception]


def happy_path_scripts() -> tuple[Script, Script]:
    """Agent looks up W1, cancels it, confirms; user asks, then stops."""
    agent: list[ChatCompletion | Exception] = [
        completion(tool_calls=[tool_call("c1", "get_order", {"order_id": "W1"})]),
        completion(tool_calls=[tool_call("c2", "cancel_order", {"order_id": "W1"})]),
        completion(content="Order W1 is cancelled."),
    ]
    user: list[ChatCompletion | Exception] = [
        completion(content="Please cancel order W1.", model="user-model"),
        completion(content="Thanks! ###STOP###", model="user-model"),
    ]
    return agent, user


def record_fake_episode(
    tmp_path: Path,
    *,
    run_id: str = "run_1",
    task_id: str = "0",
    trial: int = 1,
    agent_script: Script | None = None,
    user_script: Script | None = None,
) -> tuple[Path, CassetteStore]:
    """Record one fake-domain episode under `tmp_path/runs`; return its trace and cassettes."""
    from agents.tau.loop import EpisodeConfig, run_episode
    from tripwire.core import TraceWriter
    from tripwire.llm.gateway import ModelGateway

    domain = FakeDomain()
    cassettes = CassetteStore(base_dir=tmp_path / "cassettes")
    trace = tmp_path / "runs" / "baseline" / "retail" / task_id / f"trial-{trial}" / "trace.jsonl"
    writer = TraceWriter(trace)
    agent, user = happy_path_scripts()
    gateways = [
        ModelGateway(
            run_id=run_id,
            writer=writer,
            mode="record",
            client=ScriptedClient(script),  # type: ignore[arg-type]
            cassettes=cassettes,
            price_table=PRICE_TABLE,
            role=role,  # type: ignore[arg-type]
            trial=trial,
            cassette_scope=task_id,
        )
        for script, role in ((agent_script or agent, "agent"), (user_script or user, "user_sim"))
    ]
    run_episode(
        domain=domain,
        task=domain.load_task(task_id),
        trial=trial,
        config=EpisodeConfig(agent_model="agent-model", user_model="user-model"),
        agent_gateway=gateways[0],
        user_gateway=gateways[1],
        writer=writer,
        run_id=run_id,
    )
    writer.close()
    return trace, cassettes
