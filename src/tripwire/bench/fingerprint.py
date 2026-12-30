"""A hash of everything the agent sends to the model, taken without calling one.

Two scripted episodes, one per domain, run through the real suite, loop, gateway and SDK. Only the
network is replaced: a stub transport records each HTTP request and returns the next scripted
answer. Prompts, policy, tool schemas, tool-result formatting, model, endpoint and sampling
parameters are all in the recorded bodies, so a change to any of them moves the hash.

Every module of the package is imported first. A patch to the SDK, made on import by a module that
only the real canary loads, is therefore in force here too, however it is written.

It sees only what these two episodes exercise. A change on a path they never reach is invisible.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import pkgutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx2
from openai import OpenAI

import tripwire
from tripwire.bench.protocol import Domain, TauDomain
from tripwire.bench.quota import ProviderConfig
from tripwire.bench.suite import EpisodeKey, TauConfigFile, run_suite
from tripwire.core.records import TokenUsage

_EPISODES: tuple[tuple[Domain, str, str], ...] = (
    ("retail", "9", "get_user_details"),
    ("airline", "13", "get_user_details"),
)


class _NoSpend:
    offline = True  # the transport is a stub, so the off-peak rule has nothing to guard

    def reserve(self, model: str, request_bytes: int, max_tokens: int) -> int:
        del model, request_bytes, max_tokens
        return 0

    def settle(self, reserved: int, model: str, usage: TokenUsage | None) -> None:
        del reserved, model, usage


def _tool_call(name: str, arguments: str) -> dict[str, Any]:
    function = {"name": name, "arguments": arguments}
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": "call_1", "type": "function", "function": function}],
    }


def _text(content: str) -> dict[str, Any]:
    return {"role": "assistant", "content": content}


def _script(tool: str) -> list[dict[str, Any]]:
    """In call order: user, agent (a failed lookup), agent (malformed arguments), agent, user."""
    return [
        _text("Hello, I need help with my account."),
        _tool_call(tool, '{"user_id": "nobody_0000"}'),
        _tool_call("calculate", '{"expression": '),
        _text("I could not find that account."),
        _text("###STOP###"),
    ]


def request_bodies(
    config: str, config_file: TauConfigFile, domains: Mapping[str, TauDomain]
) -> list[dict[str, Any]]:
    """Every request the scripted episodes send: its URL and its JSON body."""
    sent: list[dict[str, Any]] = []
    for domain, task_id, tool in _EPISODES:
        answers = iter(_script(tool))

        def answer(
            request: httpx2.Request,
            answers: Any = answers,  # noqa: ANN401 - an iterator bound per loop
        ) -> httpx2.Response:
            sent.append({"url": str(request.url), "body": json.loads(request.content)})
            message = next(answers)
            choice = {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
            }
            usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            body = {"id": "x", "object": "chat.completion", "created": 0, "model": "stub"}
            return httpx2.Response(200, json={**body, "choices": [choice], "usage": usage})

        def client(provider: ProviderConfig, answer: Any = answer) -> OpenAI:  # noqa: ANN401 - as above
            return OpenAI(
                api_key="unused",
                base_url=provider.base_url,
                max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
            )

        with tempfile.TemporaryDirectory() as tmp:
            run_suite(
                episodes=[EpisodeKey(config=config, domain=domain, task_id=task_id, trial=1)],
                config_file=config_file,
                domains=domains,
                mode="live",
                runs_root=Path(tmp) / "runs",
                cassette_dir=Path(tmp) / "cassettes",
                client_factory=client,
                spend=_NoSpend(),  # the transport is a stub: nothing is billed
            )
    return sent


def _import_everything() -> None:
    for module in pkgutil.walk_packages(tripwire.__path__, "tripwire."):
        importlib.import_module(module.name)


def fingerprint(config: str, config_file: TauConfigFile, domains: Mapping[str, TauDomain]) -> str:
    _import_everything()
    bodies = request_bodies(config, config_file, domains)
    if not bodies:
        raise RuntimeError("the probe sent no request, so it proves nothing")
    return hashlib.sha256(json.dumps(bodies, sort_keys=True).encode()).hexdigest()
