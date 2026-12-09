"""Config resolution, episode planning, resumable suites, quota stops, replay, and the pilot
report (SPEC-tau-adapter.md § Resumable suites, § Recording plan)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tau_fakes import FakeDomain, Script, ScriptedClient, happy_path_scripts

from tripwire.bench.pilot import measure, project, render_report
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
from tripwire.core import TraceReader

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


def test_override_never_replaces_a_named_model() -> None:
    assert resolve_config(_FILE, "baseline", agent_model="other").agent_model == "agent-model"


def test_unknown_config_and_missing_user_model_are_errors() -> None:
    with pytest.raises(ConfigError, match="unknown config"):
        resolve_config(_FILE, "nope")
    no_user = _FILE.model_copy(update={"user": _FILE.user.model_copy(update={"model": ""})})
    with pytest.raises(ConfigError, match="simulated-user model"):
        resolve_config(no_user, "baseline")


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
    run, _ = TraceReader.load(episodes[1].trace_path(tmp_path / "runs"))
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


def test_pilot_measures_and_projects(tmp_path: Path) -> None:
    episodes = _episodes(2)
    _suite(tmp_path, _Clients(_scripts(2)), episodes=episodes)
    measures = [measure(e, e.trace_path(tmp_path / "runs")) for e in episodes]
    assert [(m.agent_calls, m.user_calls) for m in measures] == [(3, 2), (3, 2)]
    assert all(m.agent_tokens == 75 and m.user_tokens == 50 for m in measures)

    file = load_configs(_REPO / "data" / "tau" / "configs.toml")
    projections = project(mean_agent_calls=12, config_file=file, providers=DEFAULT_PROVIDERS)
    by_provider = {p.provider: p for p in projections}
    # SPEC-tau-adapter.md § Recording plan: 160 episodes on OpenRouter, 40 on Gemini.
    assert (by_provider["openrouter"].episodes, by_provider["openrouter"].days) == (160, 39)
    assert (by_provider["gemini"].episodes, by_provider["gemini"].days) == (40, 24)

    report = render_report(
        measures=measures,
        projections=projections,
        agent_model="agent-model",
        agent_provider="openrouter",
        user_model="user-model",
        user_provider="ollama",
        today=date(2026, 12, 8),
    )
    assert "| retail/0 | completed | 1 | 3 | 2 | 75 | 50 |" in report
    assert "Estimated recording time: 39 days." in report


def test_committed_limits_follow_the_pilot() -> None:
    # docs/tau-pilot.md (2026-12-09): a 2,000-token agent limit cut Nemotron off mid-reasoning,
    # and a 60-step limit let a simulated-user goodbye loop spend 33 agent calls.
    file = load_configs(_REPO / "data" / "tau" / "configs.toml")
    config = resolve_config(file, "baseline")
    assert (config.max_steps, config.agent_max_tokens, config.user_max_tokens) == (30, 8192, 2000)
