"""Resumable τ²-bench suite runs (SPEC-tau-adapter.md § Resumable suites).

One trace per episode at `<runs_root>/<config>/<domain>/<task_id>/trial-<n>/trace.jsonl`. Record
and live runs skip finished episodes; replay re-runs everything (it is free, and it is the check
that recordings still reproduce). At a free tier's daily quota the cut episode's partial trace is
deleted (its cassettes stay, so the next run replays that prefix for free) and the suite stops;
running the same command after the reset continues.

This is the orchestrator that runs the agent under test, so it imports `agents.tau`; the agent
never imports it back.
"""

from __future__ import annotations

import json
import shutil
import time
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from itertools import chain, zip_longest
from pathlib import Path
from typing import Literal, assert_never

from openai import OpenAI
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agents.tau.loop import EpisodeConfig, EpisodeResult, Seat, run_episode
from tripwire.bench.protocol import Domain, TauDomain
from tripwire.bench.quota import (
    DEFAULT_PROVIDERS,
    EPISODE_STOPS,
    DailyQuotaReached,
    ProviderConfig,
    QuotaTracker,
    call_with_rate_limit_retry,
    make_client,
)
from tripwire.core.ids import new_run_id
from tripwire.core.store import TraceError, TraceWriter, load_trace
from tripwire.cost.prices import PRICE_TABLE, PriceEntry
from tripwire.llm.gateway import CassetteStore, Live, Mode, ModelGateway, Record, Replay

type ModeName = Literal["live", "record", "replay"]
# Transient errors (timeout, connection, 5xx) on this many episodes in a row mean the network or
# provider is down: stop rather than spend quota on more failed starts.
MAX_TRANSIENT_IN_A_ROW = 2


class ConfigError(Exception):
    """`data/tau/configs.toml` is incomplete or inconsistent."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class AgentSetup(_Frozen):
    provider: str
    # Exactly one: a model, or the name of the config whose model this one reuses, so an
    # injected regression changes only the thing it injects.
    model: str | None = None
    model_from: str | None = None
    temperature: float | None = 0.0
    prompt_file: str = "prompt.md"
    strip_tool_descriptions: bool = False

    @model_validator(mode="after")
    def _one_model_source(self) -> AgentSetup:
        if (self.model is None) == (self.model_from is None):
            raise ValueError("set exactly one of model and model_from")
        return self


class UserSetup(_Frozen):
    provider: str
    model: str
    temperature: float | None = 0.0


class TauConfigFile(_Frozen):
    max_steps: int = Field(default=30, ge=1)
    agent_max_tokens: int = Field(default=8_192, ge=1)
    user_max_tokens: int = Field(default=2_000, ge=1)
    user: UserSetup
    configs: dict[str, AgentSetup]


def load_configs(path: Path) -> TauConfigFile:
    try:
        return TauConfigFile.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def resolve_config(file: TauConfigFile, name: str) -> EpisodeConfig:
    setup = file.configs.get(name)
    if setup is None:
        raise ConfigError(f"unknown config {name!r} (have: {sorted(file.configs)})")
    source = file.configs.get(setup.model_from) if setup.model_from else setup
    if source is None or source.model is None:
        raise ConfigError(f"{name}: model_from={setup.model_from!r} names no config with a model")
    return EpisodeConfig(
        name=name,
        agent_model=source.model,
        agent_provider=setup.provider,
        agent_temperature=setup.temperature,
        user_model=file.user.model,
        user_provider=file.user.provider,
        user_temperature=file.user.temperature,
        prompt_file=setup.prompt_file,
        strip_tool_descriptions=setup.strip_tool_descriptions,
        max_steps=file.max_steps,
        agent_max_tokens=file.agent_max_tokens,
        user_max_tokens=file.user_max_tokens,
    )


class EpisodeKey(_Frozen):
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
    """Trial by trial, so an early stop still leaves complete trials across every task; retail
    and airline interleaved, so a short run covers both."""
    columns = [[(domain, task_id) for task_id in ids] for domain, ids in subset.items()]
    interleaved = [pair for pair in chain.from_iterable(zip_longest(*columns)) if pair is not None]
    return [
        EpisodeKey(config=config, domain=domain, task_id=task_id, trial=trial)
        for config in configs
        for trial in trials
        for domain, task_id in interleaved
    ]


def parse_trials(spec: str) -> list[int]:
    """`"1-4"` -> [1, 2, 3, 4]; `"1,3"` -> [1, 3]."""
    trials: set[int] = set()
    for part in spec.split(","):
        low, _, high = part.partition("-")
        trials.update(range(int(low), int(high or low) + 1))
    if not trials or min(trials) < 1:
        raise ValueError(f"trials must be positive integers, got {spec!r}")
    return sorted(trials)


def is_finished(trace_path: Path) -> bool:
    try:
        return load_trace(trace_path)[0].finished_at is not None
    except (OSError, TraceError):
        return False


def free_price_table(models: list[str], today: date) -> Mapping[str, PriceEntry]:
    """`PRICE_TABLE` plus a zero-price row for each model it lacks: every model these runs call
    is free (ADR-0005), so zero is the documented price, not a guess."""
    free = {
        m: PriceEntry(
            model=m,
            as_of=today,
            prompt_micro_dollars_per_million=0,
            completion_micro_dollars_per_million=0,
            billable=False,
        )
        for m in models
    }
    return free | dict(PRICE_TABLE)


class SuiteOutcome(_Frozen):
    finished: list[EpisodeResult]
    skipped: int
    remaining: list[EpisodeKey]
    stopped_by: str | None = None
    resets_at: datetime | None = None


@dataclass
class _Seats:
    """Builds each episode's agent and user seats: one client per provider, the quota hook, and
    429 retry around every call."""

    mode: ModeName
    cassettes: CassetteStore
    price_table: Mapping[str, PriceEntry]
    providers: Mapping[str, ProviderConfig]
    client_factory: Callable[[ProviderConfig], OpenAI]
    quota: QuotaTracker | None
    sleep: Callable[[float], None]
    clients: dict[str, OpenAI] = field(default_factory=dict)

    def _mode(self, provider: str, model: str) -> Mode:
        if self.mode == "replay":
            return Replay()
        if provider not in self.clients:
            self.clients[provider] = self.client_factory(self.providers[provider])
        hook = self.quota.hook(provider, model) if self.quota else None
        match self.mode:
            case "record":
                return Record(self.clients[provider], hook)
            case "live":
                return Live(self.clients[provider], hook)
            case _:
                assert_never(self.mode)

    def seat(
        self,
        writer: TraceWriter,
        run_id: str,
        key: EpisodeKey,
        provider: str,
        model: str,
        role: Literal["agent", "user_sim"],
    ) -> Seat:
        resets_at = self.quota.resets_at(provider) if self.quota else None
        gateway = ModelGateway(
            run_id=run_id,
            writer=writer,
            mode=self._mode(provider, model),
            cassettes=self.cassettes,
            price_table=self.price_table,
            role=role,
            trial=key.trial,
            cassette_scope=f"tau2/{key.domain}/{key.task_id}",
        )
        return Seat(
            gateway,
            lambda fn: call_with_rate_limit_retry(
                fn, provider=provider, model=model, resets_at=resets_at, sleep=self.sleep
            ),
        )


def _run_one(
    key: EpisodeKey,
    config: EpisodeConfig,
    domain: TauDomain,
    seats: _Seats,
    *,
    trace: Path,
    suite_run_id: str | None,
) -> EpisodeResult | Exception:
    """The episode's result, or the quota stop or transient error that cut it short."""
    run_id = new_run_id()
    assert config.agent_provider is not None
    assert config.user_provider is not None
    with TraceWriter(trace) as writer:
        try:
            return run_episode(
                domain=domain,
                task=domain.load_task(key.task_id),
                trial=key.trial,
                config=config,
                agent=seats.seat(
                    writer, run_id, key, config.agent_provider, config.agent_model, "agent"
                ),
                user=seats.seat(
                    writer, run_id, key, config.user_provider, config.user_model, "user_sim"
                ),
                writer=writer,
                run_id=run_id,
                suite_run_id=suite_run_id,
            )
        except EPISODE_STOPS as stop:
            return stop


def run_suite(  # noqa: PLR0913 - dependencies are injected so tests need no network
    *,
    episodes: list[EpisodeKey],
    config_file: TauConfigFile,
    domains: Mapping[str, TauDomain],
    mode: ModeName,
    runs_root: Path,
    cassette_dir: Path,
    quota: QuotaTracker | None = None,
    providers: Mapping[str, ProviderConfig] = DEFAULT_PROVIDERS,
    client_factory: Callable[[ProviderConfig], OpenAI] = make_client,
    suite_run_id: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    today: date | None = None,
    on_episode: Callable[[EpisodeKey, EpisodeResult], None] | None = None,
) -> SuiteOutcome:
    configs = {
        name: resolve_config(config_file, name) for name in sorted({e.config for e in episodes})
    }
    used = {p for c in configs.values() for p in (c.agent_provider, c.user_provider)}
    if unknown := sorted(str(p) for p in used - set(providers)):
        raise ConfigError(f"unknown provider(s) {unknown}")
    models = sorted({m for c in configs.values() for m in (c.agent_model, c.user_model)})
    seats = _Seats(
        mode=mode,
        cassettes=CassetteStore(cassette_dir),
        price_table=free_price_table(models, today or datetime.now(UTC).date()),
        providers=providers,
        client_factory=client_factory,
        quota=quota,
        sleep=sleep,
    )
    finished: list[EpisodeResult] = []
    discarded: list[EpisodeKey] = []  # cut by a transient error: retried on the next run
    skipped = 0
    transient_in_a_row = 0
    for index, key in enumerate(episodes):
        trace = key.trace_path(runs_root)
        if mode != "replay" and is_finished(trace):
            skipped += 1
            continue
        shutil.rmtree(key.directory(runs_root), ignore_errors=True)  # a partial trace
        result = _run_one(
            key,
            configs[key.config],
            domains[key.domain],
            seats,
            trace=trace,
            suite_run_id=suite_run_id,
        )
        if isinstance(result, EpisodeResult):
            transient_in_a_row = 0
            finished.append(result)
            if on_episode is not None:
                on_episode(key, result)
            continue
        # A quota stop or a transient error: never a finished episode. Discard the partial
        # trace (its cassettes stay, so a retry replays that prefix for free).
        shutil.rmtree(key.directory(runs_root))
        transient_in_a_row += 1
        if isinstance(result, DailyQuotaReached) or transient_in_a_row >= MAX_TRANSIENT_IN_A_ROW:
            reason = (
                str(result)
                if isinstance(result, DailyQuotaReached)
                else f"{MAX_TRANSIENT_IN_A_ROW} transient errors in a row, last: "
                f"{type(result).__name__}: {result}"
            )
            return SuiteOutcome(
                finished=finished,
                skipped=skipped,
                remaining=[*discarded, *episodes[index:]],
                stopped_by=reason,
                resets_at=result.resets_at if isinstance(result, DailyQuotaReached) else None,
            )
        discarded.append(key)
    return SuiteOutcome(finished=finished, skipped=skipped, remaining=discarded)
