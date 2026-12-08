"""The simulated user: τ²-bench's user prompt, TripWire's gateway.

The system prompt comes from τ²-bench (rendered by the binding into `TauTask.user_system_prompt`)
so the user behaves as τ²-bench's own simulator would. Only the model call differs: it goes
through `ModelGateway` with `role="user_sim"`, so it is recorded, replayable, and kept out of the
agent's cost and token figures.

Role flip, as in τ²-bench: the simulated user's model sees the agent's messages as `user` turns
and its own earlier replies as `assistant` turns. It never sees tool calls or tool results.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openai.types.chat import ChatCompletion

from tripwire.llm.gateway import ModelGateway, ModelRequest

CallWrapper = Callable[[Callable[[], ChatCompletion]], ChatCompletion]


class UserSimTruncatedError(Exception):
    """The simulated user's reply was cut off at max_tokens with no visible text."""


class UserSimulator:
    def __init__(
        self,
        *,
        gateway: ModelGateway,
        model: str,
        system_prompt: str,
        temperature: float | None,
        max_tokens: int,
    ) -> None:
        self._gateway = gateway
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]

    def hear(self, agent_text: str) -> None:
        """Record an agent message the user can see."""
        self._messages.append({"role": "user", "content": agent_text})

    def respond(
        self, *, step_index: int, parent_span_id: str, call: CallWrapper | None = None
    ) -> str:
        """The user's next message. An empty reply is returned as an empty string, not None,
        so it can be sent on to the agent without a null field the provider would reject."""
        request = ModelRequest(
            model=self._model,
            # A copy: the request owns its message list (see ModelRequest's docstring).
            messages=list(self._messages),
            max_tokens=self._max_tokens,
            temperature=self._temperature,
        )

        def make_call() -> ChatCompletion:
            return self._gateway.create(
                request, step_index=step_index, parent_span_id=parent_span_id
            )

        completion = call(make_call) if call is not None else make_call()
        choice = completion.choices[0]
        text = choice.message.content or ""
        if choice.finish_reason == "length" and not text.strip():
            # A reasoning model (qwen3) can spend the whole token budget thinking and return no
            # reply. Passing "" to the agent would score the agent on a turn the user never took.
            raise UserSimTruncatedError(
                f"simulated user hit max_tokens={self._max_tokens} before replying"
            )
        self._messages.append({"role": "assistant", "content": text})
        return text
