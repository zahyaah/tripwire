"""The τ²-bench shape TripWire depends on (SPEC-tau-adapter.md § τ²-bench protocol).

Everything downstream — the episode loop, the suite runner, the tests — uses only these types.
`tau_binding.py` implements them over the real `tau2` package; unit tests implement them with a
small in-memory fake. A change in τ²-bench therefore touches one file.

Transcript format, shared by the loop and `TauEnv.reward`: a list of OpenAI-style message dicts
in conversation order, with no system messages:

- `{"role": "assistant", "content": str | None, "tool_calls": [{"id", "name", "arguments"}]}`
  for an agent turn (`tool_calls` omitted when there are none; `arguments` is the parsed dict
  the environment actually received);
- `{"role": "tool", "tool_call_id": str, "content": str, "error": bool}` for a tool result;
- `{"role": "user", "content": str}` for a simulated-user turn.

The first entry is the agent's opener (`TauTask.agent_opener`), as in τ²-bench itself.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

Domain = Literal["retail", "airline"]


class TauTask(BaseModel):
    """One benchmark task, already rendered into what TripWire's loop needs."""

    model_config = ConfigDict(frozen=True)

    domain: Domain
    task_id: str
    # The simulated user's complete system prompt: τ²-bench's own user guidelines plus this
    # task's scenario, rendered by τ²-bench, never rewritten by TripWire.
    user_system_prompt: str
    # The agent's first message ("Hi! How can I help you today?" unless the task overrides it).
    agent_opener: str


class ToolResult(BaseModel):
    """What the environment returned for one tool call. `content` is passed to the model
    unchanged: τ²-bench's scorer replays the calls and fails on any byte difference."""

    model_config = ConfigDict(frozen=True)

    content: str
    error: bool = False


class TauEnv(Protocol):
    """One episode's environment: a fresh database copy with the task's initial state applied."""

    def tool_schemas(self) -> list[dict[str, Any]]: ...  # OpenAI function-tool format

    def call_tool(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult: ...

    def reward(self, transcript: list[dict[str, Any]]) -> float: ...  # 0.0 or 1.0


class TauDomain(Protocol):
    @property
    def name(self) -> Domain: ...

    def task_ids(self, split: str) -> list[str]: ...  # eligible tasks only

    def load_task(self, task_id: str) -> TauTask: ...

    def new_env(self, task: TauTask) -> TauEnv: ...

    def policy_text(self) -> str: ...  # the domain policy given to the agent


# The simulated user ends the conversation with one of these (τ²-bench
# `tau2.user.user_simulator_base`; checked at commit 65e418bb, and again by the binding tests).
USER_STOP_TOKENS: tuple[str, ...] = ("###STOP###", "###TRANSFER###", "###OUT-OF-SCOPE###")


def is_user_stop(content: str | None) -> bool:
    return content is not None and any(token in content for token in USER_STOP_TOKENS)
