"""The τ²-bench episode loop over the fake domain (SPEC-tau-adapter.md § Episode loop)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2 as httpx
import openai
import pytest
from tau_fakes import (
    PRICE_TABLE,
    FakeDomain,
    ScriptedClient,
    completion,
    happy_path_scripts,
    tool_call,
)

from agents.tau.loop import EpisodeConfig, Seat, _tools, run_episode
from tripwire.bench.quota import DailyQuotaReached
from tripwire.core.records import AgentRunSpan, ModelCallSpan, ToolCallSpan
from tripwire.core.store import TraceWriter, load_trace
from tripwire.llm.gateway import CassetteStore, Mode, ModelGateway, Record, Replay

_CONFIG = EpisodeConfig(agent_model="agent-model", user_model="user-model", max_steps=20)


def _run(
    tmp_path: Path,
    agent_script: list[Any],
    user_script: list[Any],
    *,
    config: EpisodeConfig = _CONFIG,
    mode: str = "record",
    cassette_dir: Path | None = None,
    trial: int = 1,
    name: str = "trace",
    user_before_call: Any = None,
) -> tuple[Any, FakeDomain, ScriptedClient, ScriptedClient, Path]:
    domain = FakeDomain()
    cassettes = CassetteStore(cassette_dir or tmp_path / "cassettes")
    path = tmp_path / f"{name}.jsonl"
    writer = TraceWriter(path)
    agent_client, user_client = ScriptedClient(agent_script), ScriptedClient(user_script)

    def gateway_mode(client: ScriptedClient, before_call: Any = None) -> Mode:
        return Replay() if mode == "replay" else Record(client, before_call)  # type: ignore[arg-type]

    agent_gw = ModelGateway(
        run_id="run_1",
        writer=writer,
        mode=gateway_mode(agent_client),
        cassettes=cassettes,
        price_table=PRICE_TABLE,
        trial=trial,
    )
    user_gw = ModelGateway(
        run_id="run_1",
        writer=writer,
        mode=gateway_mode(user_client, user_before_call),
        cassettes=cassettes,
        price_table=PRICE_TABLE,
        role="user_sim",
        trial=trial,
    )
    try:
        result = run_episode(
            domain=domain,
            task=domain.load_task("0"),
            trial=trial,
            config=config,
            agent=Seat(agent_gw),
            user=Seat(user_gw),
            writer=writer,
            run_id="run_1",
        )
    finally:
        writer.close()
    return result, domain, agent_client, user_client, path


def test_happy_path_records_spans_transcript_and_reward(tmp_path: Path) -> None:
    agent, user = happy_path_scripts()
    result, domain, agent_client, _, path = _run(tmp_path, agent, user)

    assert (result.outcome, result.reward) == ("completed", 1.0)
    assert (result.agent_calls, result.user_calls, result.step_count) == (3, 2, 5)

    run, spans = load_trace(path)
    assert (run.benchmark, run.domain, run.task_id, run.trial, run.reward) == (
        "tau2",
        "retail",
        "0",
        1,
        1.0,
    )
    assert (run.user_model, run.agent_temperature, run.user_temperature) == (
        "user-model",
        0.0,
        0.0,
    )
    roles = [s.role for s in spans if isinstance(s, ModelCallSpan)]
    assert roles == ["user_sim", "agent", "agent", "agent", "user_sim"]
    assert [s.tool_name for s in spans if isinstance(s, ToolCallSpan)] == [
        "get_order",
        "cancel_order",
    ]
    assert sum(isinstance(s, AgentRunSpan) for s in spans) == 1

    transcript = domain.envs[0].reward_transcripts[0]
    assert transcript[0] == {"role": "assistant", "content": "Hi! How can I help you today?"}
    assert [m["role"] for m in transcript] == [
        "assistant",
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
        "user",
    ]
    assert transcript[2]["tool_calls"] == [
        {"id": "c1", "name": "get_order", "arguments": {"order_id": "W1"}}
    ]

    # The agent got the policy without str.format choking on braces, and temperature 0.0.
    first = agent_client.requests[0]
    assert "{not a format field}" in first["messages"][0]["content"]
    assert first["temperature"] == 0.0


def test_user_sim_sees_roles_flipped_and_no_tool_traffic(tmp_path: Path) -> None:
    agent, user = happy_path_scripts()
    _, _, _, user_client, _ = _run(tmp_path, agent, user)
    second_user_request = user_client.requests[1]["messages"]
    assert [m["role"] for m in second_user_request] == ["system", "user", "assistant", "user"]
    assert second_user_request[-1]["content"] == "Order W1 is cancelled."
    assert "tools" not in user_client.requests[0]


@pytest.mark.parametrize("token", ["###STOP###", "###TRANSFER###", "###OUT-OF-SCOPE###"])
def test_each_user_stop_token_completes_the_episode(tmp_path: Path, token: str) -> None:
    result, domain, _, _, _ = _run(
        tmp_path, [], [completion(content=f"bye {token}", model="user-model")]
    )
    assert result.outcome == "completed"
    assert result.reward == 0.0  # nothing was cancelled, but the reward was computed
    assert len(domain.envs[0].reward_transcripts) == 1


def test_max_steps_ends_without_reward(tmp_path: Path) -> None:
    agent = [
        completion(tool_calls=[tool_call(f"c{i}", "get_order", {"order_id": "W1"})])
        for i in range(10)
    ]
    result, domain, _, _, path = _run(
        tmp_path,
        agent,
        [completion(content="Cancel W1.", model="user-model")],
        config=_CONFIG.model_copy(update={"max_steps": 4}),
    )
    assert (result.outcome, result.reward, result.step_count) == ("budget_exceeded", None, 4)
    assert domain.envs[0].reward_transcripts == []
    assert load_trace(path)[0].reward is None


def test_unhandled_finish_reason_is_an_error_without_reward(tmp_path: Path) -> None:
    result, _, _, _, _ = _run(
        tmp_path,
        [completion(content="truncat", finish_reason="length")],
        [completion(content="Cancel W1.", model="user-model")],
    )
    assert result.outcome == "error"
    assert result.reward is None
    assert "length" in (result.error or "")


def test_tool_calls_win_over_a_stop_finish_reason(tmp_path: Path) -> None:
    agent = [
        completion(
            tool_calls=[tool_call("c1", "cancel_order", {"order_id": "W1"})],
            finish_reason="stop",
        ),
        completion(content="Done."),
    ]
    user = [
        completion(content="Cancel W1.", model="user-model"),
        completion(content="###STOP###", model="user-model"),
    ]
    result, _, _, _, _ = _run(tmp_path, agent, user)
    assert result.reward == 1.0


def test_malformed_arguments_reach_the_env_as_empty_object(tmp_path: Path) -> None:
    agent = [
        completion(tool_calls=[tool_call("c1", "get_order", "{not json")]),
        completion(content="Sorry."),
    ]
    user = [
        completion(content="Cancel W1.", model="user-model"),
        completion(content="###STOP###", model="user-model"),
    ]
    result, domain, _, _, _ = _run(tmp_path, agent, user)
    assert domain.envs[0].calls == [("get_order", {})]
    transcript = domain.envs[0].reward_transcripts[0]
    assert transcript[2]["tool_calls"][0]["arguments"] == {}
    assert transcript[3]["error"] is True
    assert result.outcome == "completed"


def test_daily_quota_propagates_instead_of_scoring(tmp_path: Path) -> None:
    def refuse() -> None:
        raise DailyQuotaReached("ollama", "user-model", None)

    agent, user = happy_path_scripts()
    with pytest.raises(DailyQuotaReached):
        _run(tmp_path, agent, user, user_before_call=refuse)


def test_strip_tool_descriptions_keeps_names_and_parameters() -> None:
    domain = FakeDomain()
    env = domain.new_env(domain.load_task("0"))
    stripped = _tools(env, strip_descriptions=True)
    assert all("description" not in s["function"] for s in stripped)
    assert [s["function"]["name"] for s in stripped] == ["get_order", "cancel_order"]
    assert stripped[0]["function"]["parameters"] == env.tool_schemas()[0]["function"]["parameters"]
    assert "description" in env.tool_schemas()[0]["function"]  # input not mutated


def test_prompt_edit_variant_changes_the_system_prompt(tmp_path: Path) -> None:
    agent, user = happy_path_scripts()
    _, _, base_client, _, base_path = _run(tmp_path, agent, user, name="base")
    agent, user = happy_path_scripts()
    _, _, edit_client, _, edit_path = _run(
        tmp_path,
        agent,
        user,
        config=_CONFIG.model_copy(update={"prompt_file": "prompt_edit.md", "name": "prompt_edit"}),
        name="edit",
        cassette_dir=tmp_path / "edit-cassettes",
    )
    base_prompt = base_client.requests[0]["messages"][0]["content"]
    edit_prompt = edit_client.requests[0]["messages"][0]["content"]
    assert base_prompt != edit_prompt
    assert load_trace(base_path)[0].prompt_hash != load_trace(edit_path)[0].prompt_hash


def test_replay_round_trip_matches_except_ids_and_timestamps(tmp_path: Path) -> None:
    agent, user = happy_path_scripts()
    recorded, _, _, _, rec_path = _run(tmp_path, agent, user, name="rec")
    replayed, _, _, _, rep_path = _run(tmp_path, [], [], mode="replay", name="rep")
    assert (replayed.outcome, replayed.reward) == (recorded.outcome, recorded.reward)

    volatile = {"span_id", "parent_span_id", "started_at", "latency_ms", "cassette_hit"}

    def normalized(path: Path) -> list[dict[str, Any]]:
        _, spans = load_trace(path)
        return [
            {k: v for k, v in s.model_dump(mode="json").items() if k not in volatile} for s in spans
        ]

    assert normalized(rec_path) == normalized(rep_path)


def test_trials_record_distinct_cassettes(tmp_path: Path) -> None:
    for trial in (1, 2, 3, 4):
        agent, user = happy_path_scripts()
        _run(tmp_path, agent, user, trial=trial, name=f"t{trial}")
    # 5 model calls per episode, 4 trials, no shared keys.
    assert len(list((tmp_path / "cassettes").glob("*.json"))) == 20


def test_user_reply_truncated_before_any_text_is_an_error(tmp_path: Path) -> None:
    result, domain, _, _, _ = _run(
        tmp_path, [], [completion(content="", finish_reason="length", model="user-model")]
    )
    assert (result.outcome, result.reward) == ("error", None)
    assert "EpisodeError" in (result.error or "")
    assert domain.envs[0].reward_transcripts == []


def test_agent_and_user_get_their_own_token_limits(tmp_path: Path) -> None:
    agent, user = happy_path_scripts()
    config = _CONFIG.model_copy(update={"agent_max_tokens": 8192, "user_max_tokens": 2000})
    _, _, agent_client, user_client, _ = _run(tmp_path, agent, user, config=config)
    assert {r["max_tokens"] for r in agent_client.requests} == {8192}
    assert {r["max_tokens"] for r in user_client.requests} == {2000}
    # Above the gateway's streaming threshold, so agent calls stream; user calls do not.
    assert all(r.get("_streamed") for r in agent_client.requests)
    assert not any(r.get("_streamed") for r in user_client.requests)


@pytest.mark.parametrize(
    "error",
    [
        openai.APIConnectionError(request=httpx.Request("POST", "https://x")),
        openai.APITimeoutError(request=httpx.Request("POST", "https://x")),
        openai.InternalServerError(
            "bad gateway",
            response=httpx.Response(502, request=httpx.Request("POST", "https://x")),
            body=None,
        ),
    ],
    ids=["connection", "timeout", "5xx"],
)
def test_transient_provider_errors_propagate_instead_of_scoring(
    tmp_path: Path, error: Exception
) -> None:
    # A network failure says nothing about the agent: the suite discards the episode, as it
    # does for a daily-quota stop, rather than recording an error outcome.
    agent, user = happy_path_scripts()
    with pytest.raises(type(error)):
        _run(tmp_path, [error, *agent], user)
