"""Run the live canary: fresh model calls for one config, under a hard spend cap.

Every answer is saved in this run's own directory, never in the committed recordings, and the
directory must start empty: a canary that could find an old recording would not be fresh.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from openai import OpenAI
from pydantic import BaseModel, ConfigDict

from tripwire.bench.injection import InjectedDomain
from tripwire.bench.protocol import Domain, TauDomain
from tripwire.bench.quota import ProviderConfig, make_client
from tripwire.bench.suite import EpisodeKey, TauConfigFile, run_suite
from tripwire.cost.budget import SpendLedger

# Fixed by docs/evaluation_protocol.md. Ten gate tasks minus the two that already fail.
TASKS: tuple[tuple[Domain, str], ...] = (
    ("retail", "9"),
    ("retail", "26"),
    ("retail", "64"),
    ("retail", "65"),
    ("retail", "79"),
    ("airline", "13"),
    ("airline", "30"),
    ("airline", "35"),
)
TRIALS = 4
PROBE_TASKS: tuple[tuple[Domain, str], ...] = (("retail", "65"), ("airline", "13"))
PROBE_TRIALS = 2
DEFAULT_CAP_MICRO_DOLLARS = 250_000
WORKERS = 8
_ATTEMPTS = 3  # per episode, after a network or provider error
_RETRY_DELAY_S = 5.0


class CanaryRun(BaseModel):
    """What was planned and what stopped it. Scoring reads the traces, not this."""

    model_config = ConfigDict(frozen=True)

    config: str
    directory: str
    planned: int
    finished: int
    spent_micro_dollars: int
    cap_micro_dollars: int
    model_calls: int
    stopped_by: str | None

    @property
    def complete(self) -> bool:
        return self.stopped_by is None and self.finished == self.planned


def scored_dir(directory: Path) -> Path:
    return directory / "scored"


def probe_dir(directory: Path) -> Path:
    return directory / "probe"


def cassette_dir(directory: Path) -> Path:
    return directory / "cassettes"


def run_canary(  # noqa: PLR0913 - dependencies are injected so tests need no network
    *,
    config: str,
    config_file: TauConfigFile,
    domains: Mapping[str, TauDomain],
    directory: Path,
    ledger: SpendLedger,
    client_factory: Callable[[ProviderConfig], OpenAI] = make_client,
    sleep: Callable[[float], None] = time.sleep,
    workers: int = WORKERS,
) -> CanaryRun:
    if directory.exists() and any(directory.iterdir()):
        raise ValueError(f"{directory} is not empty: a canary must start with no recordings")
    probes: dict[str, TauDomain] = {name: InjectedDomain(d) for name, d in domains.items()}
    jobs = [
        (EpisodeKey(config=config, domain=d, task_id=t, trial=n), domains, scored_dir(directory))
        for n in range(1, TRIALS + 1)
        for d, t in TASKS
    ] + [
        (EpisodeKey(config=config, domain=d, task_id=t, trial=n), probes, probe_dir(directory))
        for n in range(1, PROBE_TRIALS + 1)
        for d, t in PROBE_TASKS
    ]
    stops: list[str] = []

    def play(job: tuple[EpisodeKey, Mapping[str, TauDomain], Path]) -> bool:
        key, played, runs_root = job
        for attempt in range(_ATTEMPTS):
            if stops:
                return False
            outcome = run_suite(
                episodes=[key],
                config_file=config_file,
                domains=played,
                mode="record",
                runs_root=runs_root,
                # Probe answers are kept apart: a probe's first calls match a scored episode's.
                cassette_dir=cassette_dir(directory) / runs_root.name,
                client_factory=client_factory,
                sleep=sleep,
                spend=ledger,
            )
            if outcome.finished:
                return True
            if outcome.stopped_by:
                stops.append(outcome.stopped_by)
                return False
            sleep(_RETRY_DELAY_S * (attempt + 1))
        stops.append(f"{key.domain}/{key.task_id} trial {key.trial}: provider errors")
        return False

    with ThreadPoolExecutor(max_workers=workers) as pool:
        finished = sum(pool.map(play, jobs))
    return CanaryRun(
        config=config,
        directory=str(directory),
        planned=len(jobs),
        finished=finished,
        spent_micro_dollars=ledger.spent,
        cap_micro_dollars=ledger.cap,
        model_calls=ledger.calls,
        stopped_by=stops[0] if stops else None,
    )
