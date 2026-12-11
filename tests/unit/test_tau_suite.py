"""Config resolution, episode planning, resumable suites, quota stops and replay
(SPEC-tau-adapter.md § Resumable suites)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2 as httpx
import openai
import pytest
from tau_fakes import FakeDomain, Script, ScriptedClient, happy_path_scripts

from tripwire.bench.quota import DEFAULT_PROVIDERS, ProviderConfig, QuotaTracker
from tripwire.bench.suite import (
    ConfigError,
    EpisodeKey,
    TauConfigFile,
    load_configs,
    parse_trials,
    plan_episodes,
    resolve_config,
    run_suite,
)
from tripwire.core.store import load_trace

_REPO = Path(__file__).resolve().parents[2]

_FILE = TauConfigFile.model_validate(
    {
        "max_steps": 20,
        "user": {"provider": "ollama", "model": "user-model", "temperature": 0.0},
        "configs": {
            "baseline": {"provider": "openrouter", "model": "agent-model"},
            "prompt_edit": {
                "provider": "openrouter",
                "model_from": "baseline",
                "prompt_file": "prompt_edit.md",
            },
        },
    }
)


def test_committed_configs_resolve_pilot_models_without_flags() -> None:
    file = load_configs(_REPO / "data" / "tau" / "configs.toml")
    assert set(file.configs) == {"baseline", "prompt_edit", "tool_desc_removed", "model_swap"}
    agent = "nvidia/nemotron-3-ultra-550b-a55b:free"
    for name in ("baseline", "prompt_edit", "tool_desc_removed"):
        config = resolve_config(file, name)
        assert (config.agent_model, config.user_model) == (agent, "qwen3:4b-instruct")
    swap = resolve_config(file, "model_swap")
    assert (swap.agent_model, swap.agent_provider) == ("gemini-3-flash-preview", "gemini")
    assert resolve_config(file, "tool_desc_removed").strip_tool_descriptions


def test_model_from_follows_the_named_config() -> None:
    edit = resolve_config(_FILE, "prompt_edit")
    assert (edit.agent_model, edit.prompt_file, edit.name) == (
        "agent-model",
        "prompt_edit.md",
        "prompt_edit",
    )


def test_unknown_config_and_bad_model_source_are_errors(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="unknown config"):
        resolve_config(_FILE, "nope")
    bad = tmp_path / "configs.toml"
    bad.write_text(
        '[user]\nprovider = "ollama"\nmodel = "u"\n'
        '[configs.baseline]\nprovider = "openrouter"\nmodel = "m"\nmodel_from = "x"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="exactly one"):
        load_configs(bad)


def test_parse_trials() -> None:
    assert parse_trials("1-4") == [1, 2, 3, 4]
    assert parse_trials("5-8,1") == [1, 5, 6, 7, 8]
    with pytest.raises(ValueError):
        parse_trials("0")


def test_plan_goes_trial_by_trial_and_interleaves_domains() -> None:
    episodes = plan_episodes(
        configs=["baseline"], subset={"retail": ["1", "2"], "airline": ["7"]}, trials=[1, 2]
    )
    assert [(e.trial, e.domain, e.task_id) for e in episodes] == [
        (1, "retail", "1"),
        (1, "airline", "7"),
        (1, "retail", "2"),
        (2, "retail", "1"),
        (2, "airline", "7"),
        (2, "retail", "2"),
    ]


class _Clients:
    """client_factory double: one scripted client per provider, built from the scripts given."""

    def __init__(self, scripts: dict[str, Script]) -> None:
        self.clients = {name: ScriptedClient(script) for name, script in scripts.items()}

    def __call__(self, provider: ProviderConfig) -> Any:
        return self.clients[provider.name]


def _scripts(episodes: int) -> dict[str, Script]:
    agent: Script = []
    user: Script = []
    for _ in range(episodes):
        a, u = happy_path_scripts()
        agent += a
        user += u
    return {"openrouter": agent, "ollama": user}


def _episodes(n: int) -> list[EpisodeKey]:
    return [
        EpisodeKey(config="baseline", domain="retail", task_id=str(i), trial=1) for i in range(n)
    ]


def _suite(tmp_path: Path, clients: Any, **kwargs: Any) -> Any:
    return run_suite(
        config_file=_FILE,
        domains={"retail": FakeDomain()},
        runs_root=tmp_path / "runs",
        cassette_dir=tmp_path / "cassettes",
        client_factory=clients,
        today=date(2026, 12, 8),
        **{"mode": "record", **kwargs},
    )


def test_suite_records_each_episode_then_skips_finished_ones(tmp_path: Path) -> None:
    episodes = _episodes(2)
    first = _suite(tmp_path, _Clients(_scripts(2)), episodes=episodes)
    assert [r.reward for r in first.finished] == [1.0, 1.0]
    assert first.remaining == [] and first.stopped_by is None
    run, _ = load_trace(episodes[1].trace_path(tmp_path / "runs"))
    assert (run.config, run.task_id, run.trial, run.agent_provider) == (
        "baseline",
        "1",
        1,
        "openrouter",
    )

    again = _Clients(_scripts(0))
    second = _suite(tmp_path, again, episodes=episodes)
    assert (second.skipped, second.finished) == (2, [])
    assert again.clients["openrouter"].requests == []


def test_quota_stop_discards_the_cut_episode_and_resume_finishes_it(tmp_path: Path) -> None:
    clock = [datetime(2026, 12, 8, 10, tzinfo=UTC)]
    providers = {
        **DEFAULT_PROVIDERS,
        "openrouter": DEFAULT_PROVIDERS["openrouter"].model_copy(
            update={"requests_per_day": 4, "requests_per_minute": None}
        ),
    }

    def tracker() -> QuotaTracker:
        return QuotaTracker(tmp_path / "quota.json", providers, clock=lambda: clock[0])

    episodes = _episodes(2)
    day1 = _suite(
        tmp_path, _Clients(_scripts(2)), episodes=episodes, quota=tracker(), providers=providers
    )
    assert [r.reward for r in day1.finished] == [1.0]
    assert day1.remaining == episodes[1:]
    assert "daily quota reached for openrouter/agent-model" in (day1.stopped_by or "")
    assert day1.resets_at == datetime(2026, 12, 9, tzinfo=UTC)
    assert not episodes[1].directory(tmp_path / "runs").exists()  # cut episode discarded

    clock[0] += timedelta(days=1)
    # Episode 2 already spent its first user and agent call; only the rest is new.
    agent, user = happy_path_scripts()
    resume = _Clients({"openrouter": agent[1:], "ollama": user[1:]})
    day2 = _suite(tmp_path, resume, episodes=episodes, quota=tracker(), providers=providers)
    assert (day2.skipped, [r.reward for r in day2.finished]) == (1, [1.0])
    assert len(resume.clients["openrouter"].requests) == 2
    assert tracker().used("openrouter", "agent-model") == 2


def test_replay_suite_needs_no_client_and_reproduces_rewards(tmp_path: Path) -> None:
    episodes = _episodes(2)
    recorded = _suite(tmp_path, _Clients(_scripts(2)), episodes=episodes)

    def no_clients(provider: ProviderConfig) -> Any:
        raise AssertionError("replay must not build a client")

    replayed = run_suite(
        episodes=episodes,
        config_file=_FILE,
        domains={"retail": FakeDomain()},
        mode="replay",
        runs_root=tmp_path / "replay-runs",
        cassette_dir=tmp_path / "cassettes",
        client_factory=no_clients,
        today=date(2026, 12, 8),
    )
    assert [r.reward for r in replayed.finished] == [r.reward for r in recorded.finished]


def test_committed_limits_follow_the_pilot() -> None:
    # docs/tau-pilot.md (2026-12-09): a 2,000-token agent limit cut Nemotron off mid-reasoning,
    # and a 60-step limit let a simulated-user goodbye loop spend 33 agent calls.
    file = load_configs(_REPO / "data" / "tau" / "configs.toml")
    config = resolve_config(file, "baseline")
    assert (config.max_steps, config.agent_max_tokens, config.user_max_tokens) == (30, 8192, 2000)


def _user_opening() -> Any:
    return happy_path_scripts()[1][0]


def _connection_error() -> Exception:
    return openai.APIConnectionError(request=httpx.Request("POST", "https://x"))


def test_one_transient_error_discards_the_episode_and_the_run_continues(tmp_path: Path) -> None:
    episodes = _episodes(2)
    scripts = _scripts(1)
    # The discarded episode's user turn came first, then the agent call failed.
    scripts["ollama"] = [_user_opening(), *scripts["ollama"]]
    scripts["openrouter"] = [_connection_error(), *scripts["openrouter"]]
    outcome = _suite(tmp_path, _Clients(scripts), episodes=episodes)
    assert [r.reward for r in outcome.finished] == [1.0]
    assert not episodes[0].directory(tmp_path / "runs").exists()  # discarded, never "finished"
    assert outcome.remaining == [episodes[0]]  # so tomorrow's run retries it
    assert outcome.stopped_by is None


def test_two_transient_errors_in_a_row_stop_the_run(tmp_path: Path) -> None:
    episodes = _episodes(3)
    scripts = _scripts(1)
    scripts["ollama"] = [_user_opening(), _user_opening(), *scripts["ollama"]]
    scripts["openrouter"] = [_connection_error(), _connection_error(), *scripts["openrouter"]]
    outcome = _suite(tmp_path, _Clients(scripts), episodes=episodes)
    assert outcome.finished == []
    assert "2 transient errors in a row" in (outcome.stopped_by or "")
    assert outcome.remaining == episodes
    assert not any(e.directory(tmp_path / "runs").exists() for e in episodes)
