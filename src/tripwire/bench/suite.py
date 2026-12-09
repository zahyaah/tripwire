"""Resumable τ²-bench suite runs (SPEC-tau-adapter.md § Resumable suites).

A suite is a list of episodes, each `(config, domain, task_id, trial)`, with one trace per
episode at `<runs_root>/<config>/<domain>/<task_id>/trial-<n>/trace.jsonl`. A record or live run
skips every episode whose trace is finished; a replay run re-runs everything. When a free
tier's daily quota is reached it deletes the cut episode's partial trace (its cassettes stay,
so the next run replays that prefix for free),
reports how many episodes remain and when the quota resets, and stops. Running the same command
the next day continues.

Like `tripwire.assertions.runner`, this is the orchestrator that executes the agent under test,
so it imports `agents.tau`; the agent never imports it back.
"""

from __future__ import annotations

import json
import shutil
import time
import tomllib
from collections.abc import Callable, Mapping
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from openai import OpenAI
from openai.types.chat import ChatCompletion
from pydantic import BaseModel, ConfigDict, Field

from agents.tau.loop import EpisodeConfig, EpisodeResult, run_episode
from tripwire.bench.protocol import Domain, TauDomain
from tripwire.bench.quota import (
    DEFAULT_PROVIDERS,
    DailyQuotaReached,
    ProviderConfig,
    QuotaTracker,
    call_with_rate_limit_retry,
    make_client,
)
from tripwire.core import TraceReader, TraceWriter, new_run_id
from tripwire.cost.prices import PRICE_TABLE, PriceEntry
from tripwire.llm.cassettes import CassetteStore
from tripwire.llm.gateway import ModelGateway

Mode = Literal["live", "record", "replay"]


class ConfigError(Exception):
    """`data/tau/configs.toml` or a command-line override is incomplete or inconsistent."""


class AgentSetup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model: str = ""
    model_from: str | None = None
    temperature: float | None = 0.0
    prompt_file: str = "prompt.md"
    strip_tool_descriptions: bool = False


class UserSetup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider: str
    model: str = ""
    temperature: float | None = 0.0


class TauConfigFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    max_steps: int = Field(default=30, ge=1)
    agent_max_tokens: int = Field(default=8_192, ge=1)
    user_max_tokens: int = Field(default=2_000, ge=1)
    user: UserSetup
    configs: dict[str, AgentSetup]


def load_configs(path: Path) -> TauConfigFile:
    return TauConfigFile.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))


def resolve_config(
    file: TauConfigFile,
    name: str,
    *,
    agent_model: str | None = None,
    user_model: str | None = None,
) -> EpisodeConfig:
    """One named config as an `EpisodeConfig`. `agent_model` fills in the baseline's model
    (and therefore every config that takes `model_from = "baseline"`) when the file leaves it
    empty; it never overrides a model the file names."""
    if name not in file.configs:
        raise ConfigError(f"unknown config {name!r} (have: {sorted(file.configs)})")

    def model_of(config_name: str, seen: tuple[str, ...] = ()) -> str:
        if config_name in seen:
            raise ConfigError(f"model_from cycle: {' -> '.join((*seen, config_name))}")
        setup = file.configs[config_name]
        if setup.model_from is not None:
            if setup.model:
                raise ConfigError(f"{config_name}: set model or model_from, not both")
            return model_of(setup.model_from, (*seen, config_name))
        if setup.model:
            return setup.model
        if agent_model:
            return agent_model
        raise ConfigError(
            f"{config_name}: no agent model yet — it is chosen at the pilot; pass --model or set "
            "it in data/tau/configs.toml"
        )

    setup = file.configs[name]
    resolved_user = file.user.model or user_model
    if not resolved_user:
        raise ConfigError(
            "no simulated-user model yet — it is chosen at the pilot; pass --user-model or set "
            "[user].model in data/tau/configs.toml"
        )
    return EpisodeConfig(
        name=name,
        agent_model=model_of(name),
        agent_provider=setup.provider,
        agent_temperature=setup.temperature,
        user_model=resolved_user,
        user_provider=file.user.provider,
        user_temperature=file.user.temperature,
        prompt_file=setup.prompt_file,
        strip_tool_descriptions=setup.strip_tool_descriptions,
        max_steps=file.max_steps,
        agent_max_tokens=file.agent_max_tokens,
        user_max_tokens=file.user_max_tokens,
    )


class EpisodeKey(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    domain: Domain
    task_id: str
    trial: int = Field(ge=1)

    def directory(self, runs_root: Path) -> Path:
        return runs_root / self.config / self.domain / self.task_id / f"trial-{self.trial}"

    def trace_path(self, runs_root: Path) -> Path:
        return self.directory(runs_root) / "trace.jsonl"


def load_subset(path: Path) -> dict[Domain, list[str]]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {domain: list(info["gate"]) for domain, info in raw["domains"].items()}


def plan_episodes(
    *, configs: list[str], subset: Mapping[Domain, list[str]], trials: list[int]
) -> list[EpisodeKey]:
    """Episodes in recording order: trial by trial, so an early stop still leaves complete
    trials across every task rather than all trials of a few tasks; domains interleaved."""
    episodes = []
    for config in configs:
        for trial in trials:
            pairs = [(domain, task_id) for domain, ids in subset.items() for task_id in ids]
            # Interleave retail and airline so a short run covers both.
            by_domain: dict[str, list[tuple[Domain, str]]] = {}
            for domain, task_id in pairs:
                by_domain.setdefault(domain, []).append((domain, task_id))
            columns = list(by_domain.values())
            for index in range(max(len(c) for c in columns)):
                for column in columns:
                    if index < len(column):
                        domain, task_id = column[index]
                        episodes.append(
                            EpisodeKey(config=config, domain=domain, task_id=task_id, trial=trial)
                        )
    return episodes


def parse_trials(spec: str) -> list[int]:
    """`"1-4"` -> [1, 2, 3, 4]; `"1,3"` -> [1, 3]."""
    trials: list[int] = []
    for part in spec.split(","):
        if "-" in part:
            low, high = part.split("-", 1)
            trials.extend(range(int(low), int(high) + 1))
        else:
            trials.append(int(part))
    if not trials or min(trials) < 1:
        raise ValueError(f"trials must be positive integers, got {spec!r}")
    return sorted(set(trials))


def is_finished(trace_path: Path) -> bool:
    if not trace_path.exists():
        return False
    try:
        run, _ = TraceReader.load(trace_path)
    except Exception:
        return False
    return run.finished_at is not None


def free_price_table(models: list[str], today: date) -> Mapping[str, PriceEntry]:
    """`PRICE_TABLE` plus an explicit zero-price row for each free model it lacks. Every model
    TripWire's τ²-bench runs call is free (SPEC-tau-adapter.md § Budget), so zero is the
    documented price, not a guess; list-price estimates are computed separately in reports."""
    table = dict(PRICE_TABLE)
    for model in models:
        table.setdefault(
            model,
            PriceEntry(
                model=model,
                as_of=today,
                prompt_micro_dollars_per_million=0,
                completion_micro_dollars_per_million=0,
                billable=False,
            ),
        )
    return table


class SuiteOutcome(BaseModel):
    model_config = ConfigDict(frozen=True)

    finished: list[EpisodeResult]
    skipped: int
    remaining: list[EpisodeKey]
    stopped_by: str | None = None
    resets_at: datetime | None = None


def run_suite(
    *,
    episodes: list[EpisodeKey],
    config_file: TauConfigFile,
    domains: Mapping[str, TauDomain],
    mode: Mode,
    runs_root: Path,
    cassette_dir: Path,
    quota: QuotaTracker | None = None,
    providers: Mapping[str, ProviderConfig] = DEFAULT_PROVIDERS,
    client_factory: Callable[[ProviderConfig], OpenAI] = make_client,
    agent_model: str | None = None,
    user_model: str | None = None,
    suite_run_id: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    today: date | None = None,
    on_episode: Callable[[EpisodeKey, EpisodeResult], None] | None = None,
) -> SuiteOutcome:
    configs = {
        name: resolve_config(config_file, name, agent_model=agent_model, user_model=user_model)
        for name in sorted({e.config for e in episodes})
    }
    for config in configs.values():
        for provider in (config.agent_provider, config.user_provider):
            if provider not in providers:
                raise ConfigError(f"unknown provider {provider!r} in config {config.name!r}")
    price_table = free_price_table(
        sorted({m for c in configs.values() for m in (c.agent_model, c.user_model)}),
        today or date.today(),
    )
    cassettes = CassetteStore(base_dir=cassette_dir)
    clients: dict[str, OpenAI] = {}

    def client_for(provider: str) -> OpenAI | None:
        if mode == "replay":
            return None
        if provider not in clients:
            clients[provider] = client_factory(providers[provider])
        return clients[provider]

    finished: list[EpisodeResult] = []
    skipped = 0
    for index, key in enumerate(episodes):
        trace_path = key.trace_path(runs_root)
        # Replay is free and is the check that recordings still reproduce, so it always re-runs;
        # only quota-spending modes skip finished episodes.
        if mode != "replay" and is_finished(trace_path):
            skipped += 1
            continue
        config = configs[key.config]
        directory = key.directory(runs_root)
        if directory.exists():
            shutil.rmtree(directory)  # a partial trace from a crash or a quota cut
        run_id = new_run_id()
        writer = TraceWriter(trace_path)

        def gateway(
            provider: str,
            model: str,
            role: Literal["agent", "user_sim"],
            run_id: str = run_id,
            writer: TraceWriter = writer,
            trial: int = key.trial,
            scope: str = f"tau2/{key.domain}/{key.task_id}",
        ) -> ModelGateway:
            return ModelGateway(
                run_id=run_id,
                writer=writer,
                mode=mode,
                client=client_for(provider),
                cassettes=cassettes,
                price_table=price_table,
                role=role,
                trial=trial,
                cassette_scope=scope,
                before_call=quota.hook(provider, model) if quota and mode != "replay" else None,
                reuse_cassettes=mode == "record",
            )

        def retry(provider: str, model: str) -> Callable[[Callable[[], ChatCompletion]], Any]:
            return lambda fn: call_with_rate_limit_retry(
                fn,
                provider=provider,
                model=model,
                resets_at=quota.resets_at(provider) if quota else None,
                sleep=sleep,
            )

        assert config.agent_provider is not None and config.user_provider is not None
        domain = domains[key.domain]
        try:
            result = run_episode(
                domain=domain,
                task=domain.load_task(key.task_id),
                trial=key.trial,
                config=config,
                agent_gateway=gateway(config.agent_provider, config.agent_model, "agent"),
                user_gateway=gateway(config.user_provider, config.user_model, "user_sim"),
                writer=writer,
                run_id=run_id,
                suite_run_id=suite_run_id,
                agent_call=retry(config.agent_provider, config.agent_model),
                user_call=retry(config.user_provider, config.user_model),
            )
        except DailyQuotaReached as stop:
            writer.close()
            shutil.rmtree(directory)
            return SuiteOutcome(
                finished=finished,
                skipped=skipped,
                remaining=episodes[index:],
                stopped_by=str(stop),
                resets_at=stop.resets_at,
            )
        finally:
            writer.close()
        finished.append(result)
        if on_episode is not None:
            on_episode(key, result)
    return SuiteOutcome(finished=finished, skipped=skipped, remaining=[])
