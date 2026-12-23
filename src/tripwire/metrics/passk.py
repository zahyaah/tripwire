"""pass^k and agent cost rollups over recorded τ²-bench traces.

Every grouping field comes from the `RunRecord`, never from a file path. An episode succeeds when
its reward is at least 1.0; a missing reward (error, max steps, budget stop) is a failed trial,
never a missing one.
"""

from __future__ import annotations

from collections import defaultdict
from math import ceil, comb
from pathlib import Path

from pydantic import BaseModel, ConfigDict, computed_field

from tripwire.core.records import ModelCallSpan, RunRecord, Span
from tripwire.core.store import load_trace

KS = (1, 2, 3, 4)
ALL_DOMAINS = "all"
# Trials numbered from 101 are the gate's re-runs of one flagged task: 101-200 are fresh samples
# of the candidate, 201 and up fresh samples of the baseline. They are kept out of every regular
# pass^k and token figure; the gate pools them in on purpose (docs/gate_rules.md).
ESCALATION_FIRST_TRIAL = 101
BASELINE_RERUN_FIRST_TRIAL = 201


class MetricsInputError(Exception):
    """The runs directory holds something that is not a usable τ²-bench trace."""


class TaskMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    domain: str
    task_id: str
    trials: int
    successes: int
    pass_k: dict[int, float]
    mean_agent_tokens: float
    mean_agent_micro_dollars: float = 0.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def flaky(self) -> bool:
        """Mixed results across this report's trials. A task that always passed (or always
        failed) is stable, and the gate never forgives a stable task. Saved with a baseline."""
        return 0 < self.successes < self.trials


class EscalationMetrics(BaseModel):
    """The gate's re-run of one task: `trials` fresh trials, `successes` of them passed."""

    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    domain: str
    task_id: str
    trials: int
    successes: int


class GroupMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    domain: str
    tasks: int
    episodes: int
    pass_k: dict[int, float | None]
    pass_k_tasks: dict[int, int]
    mean_agent_tokens_per_task: float
    p95_agent_call_latency_ms: int
    agent_calls: int


class MetricsReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    runs_dir: str
    groups: list[GroupMetrics]
    tasks: list[TaskMetrics]
    escalations: list[EscalationMetrics] = []
    baseline_reruns: list[EscalationMetrics] = []


class Episode(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    domain: str
    task_id: str
    trial: int
    success: bool
    agent_tokens: int
    agent_micro_dollars: int = 0
    agent_latencies_ms: list[int] = []


def p95_nearest_rank(values: list[int]) -> int:
    """Nearest-rank p95: the ceil(0.95 n)-th smallest value. For n <= 20 that is the maximum,
    so one abnormally slow call stays visible instead of being averaged away."""
    return sorted(values)[ceil(0.95 * len(values)) - 1] if values else 0


def pass_hat_k(n: int, c: int, k: int) -> float:
    """Unbiased estimate of P(k independently drawn trials all succeed): C(c, k) / C(n, k)."""
    if not 1 <= k <= n:
        raise ValueError(f"pass^k needs 1 <= k <= n, got k={k}, n={n}")
    if not 0 <= c <= n:
        raise ValueError(f"successes must be in 0..n, got c={c}, n={n}")
    return comb(c, k) / comb(n, k)


def build_report(runs_dir: Path) -> MetricsReport:
    paths = sorted(runs_dir.rglob("trace.jsonl"))
    if not paths:
        raise MetricsInputError(f"no trace.jsonl under {runs_dir}")

    episodes: dict[tuple[str, str, str, str, int], Episode] = {}
    for path in paths:
        run, spans = load_trace(path)
        episode = read_episode(run, spans, path)
        key = (episode.config, episode.agent_model, episode.domain, episode.task_id, episode.trial)
        if key in episodes:
            raise MetricsInputError(f"duplicate trial {key} at {path}")
        episodes[key] = episode

    everything = list(episodes.values())
    regular = [e for e in everything if e.trial < ESCALATION_FIRST_TRIAL]
    by_task = _by_task(regular)
    tasks = task_metrics(regular)
    by_group: dict[tuple[str, str, str], list[TaskMetrics]] = defaultdict(list)
    for task in tasks:
        by_group[(task.config, task.agent_model, task.domain)].append(task)
        by_group[(task.config, task.agent_model, ALL_DOMAINS)].append(task)
    groups = [
        _group_metrics(key, members, by_task)
        for key, members in sorted(by_group.items(), key=lambda item: item[0])
    ]
    return MetricsReport(
        runs_dir=str(runs_dir),
        groups=groups,
        tasks=tasks,
        escalations=escalation_metrics(everything),
        baseline_reruns=escalation_metrics(everything, baseline=True),
    )


def _by_task(episodes: list[Episode]) -> dict[tuple[str, str, str, str], list[Episode]]:
    by_task: dict[tuple[str, str, str, str], list[Episode]] = defaultdict(list)
    for e in episodes:
        by_task[(e.config, e.agent_model, e.domain, e.task_id)].append(e)
    return by_task


def escalation_metrics(
    episodes: list[Episode], *, baseline: bool = False
) -> list[EscalationMetrics]:
    """One row per config, model and task that has re-run trials: the candidate's (101-200), or
    with `baseline=True` the baseline's (201 and up)."""
    low, high = (
        (BASELINE_RERUN_FIRST_TRIAL, 10**9)
        if baseline
        else (ESCALATION_FIRST_TRIAL, BASELINE_RERUN_FIRST_TRIAL)
    )
    rows = []
    for (config, agent_model, domain, task_id), trials in _by_task(
        [e for e in episodes if low <= e.trial < high]
    ).items():
        rows.append(
            EscalationMetrics(
                config=config,
                agent_model=agent_model,
                domain=domain,
                task_id=task_id,
                trials=len(trials),
                successes=sum(e.success for e in trials),
            )
        )
    return sorted(rows, key=lambda r: (r.config, r.domain, task_sort_key(r.task_id)))


def task_metrics(episodes: list[Episode]) -> list[TaskMetrics]:
    """One row per config, model and task, in report order. Escalation trials are not counted."""
    regular = [e for e in episodes if e.trial < ESCALATION_FIRST_TRIAL]
    return sorted(
        (_task_metrics(trials) for trials in _by_task(regular).values()),
        key=lambda t: (t.config, t.agent_model, t.domain, task_sort_key(t.task_id)),
    )


def render_table(report: MetricsReport) -> str:
    header = [
        "config",
        "agent model",
        "domain",
        "tasks",
        "episodes",
        *(f"pass^{k}" for k in KS),
        "agent tokens/task",
        "p95 agent ms",
    ]
    rows = [header]
    for group in report.groups:
        cells = [
            group.config,
            group.agent_model,
            group.domain,
            str(group.tasks),
            str(group.episodes),
        ]
        for k in KS:
            value = group.pass_k[k]
            covered = group.pass_k_tasks[k]
            if value is None:
                cells.append("—")
            elif covered < group.tasks:
                cells.append(f"{value:.3f} ({covered}/{group.tasks})")
            else:
                cells.append(f"{value:.3f}")
        cells.append(f"{group.mean_agent_tokens_per_task:.0f}")
        cells.append(str(group.p95_agent_call_latency_ms))
        rows.append(cells)
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        for row in rows
    )


def read_episode(run: RunRecord, spans: list[Span], path: Path) -> Episode:
    if run.benchmark != "tau2":
        raise MetricsInputError(f"{path}: not a τ²-bench trace (benchmark={run.benchmark!r})")
    if run.config is None or run.domain is None or run.task_id is None or run.trial is None:
        raise MetricsInputError(f"{path}: run record lacks config, domain, task_id or trial")
    agent_calls = [s for s in spans if isinstance(s, ModelCallSpan) and s.role == "agent"]
    return Episode(
        config=run.config,
        agent_model=run.model,
        domain=run.domain,
        task_id=run.task_id,
        trial=run.trial,
        success=run.reward is not None and run.reward >= 1.0,
        agent_tokens=sum(s.usage.total_tokens for s in agent_calls),
        agent_micro_dollars=sum(s.micro_dollars for s in agent_calls),
        agent_latencies_ms=[s.latency_ms for s in agent_calls],
    )


def _task_metrics(trials: list[Episode]) -> TaskMetrics:
    first = trials[0]
    n = len(trials)
    c = sum(e.success for e in trials)
    return TaskMetrics(
        config=first.config,
        agent_model=first.agent_model,
        domain=first.domain,
        task_id=first.task_id,
        trials=n,
        successes=c,
        pass_k={k: pass_hat_k(n, c, k) for k in KS if k <= n},
        mean_agent_tokens=sum(e.agent_tokens for e in trials) / n,
        mean_agent_micro_dollars=sum(e.agent_micro_dollars for e in trials) / n,
    )


def _group_metrics(
    key: tuple[str, str, str],
    tasks: list[TaskMetrics],
    by_task: dict[tuple[str, str, str, str], list[Episode]],
) -> GroupMetrics:
    config, agent_model, domain = key
    pass_k: dict[int, float | None] = {}
    pass_k_tasks: dict[int, int] = {}
    for k in KS:
        values = [t.pass_k[k] for t in tasks if k in t.pass_k]
        pass_k[k] = sum(values) / len(values) if values else None
        pass_k_tasks[k] = len(values)
    episodes = [e for t in tasks for e in by_task[(t.config, t.agent_model, t.domain, t.task_id)]]
    latencies = [ms for e in episodes for ms in e.agent_latencies_ms]
    return GroupMetrics(
        config=config,
        agent_model=agent_model,
        domain=domain,
        tasks=len(tasks),
        episodes=len(episodes),
        pass_k=pass_k,
        pass_k_tasks=pass_k_tasks,
        mean_agent_tokens_per_task=sum(t.mean_agent_tokens for t in tasks) / len(tasks),
        p95_agent_call_latency_ms=p95_nearest_rank(latencies),
        agent_calls=len(latencies),
    )


def task_sort_key(task_id: str) -> tuple[int, int, str]:
    return (0, int(task_id), "") if task_id.isdigit() else (1, 0, task_id)
