"""The τ²-bench regression gate (SPEC-tau-gate.md).

Compares one config's tasks in a candidate metrics report against a committed baseline report.
It fails when pass^4 drops by more than `max_pass4_drop` after the flake rule, when agent tokens
per task rise by more than `max_token_rise`, or when the candidate does not cover every baseline
task with at least 4 trials. Latency and pass^1 are reported, never gated. Updating the baseline
is a separate, explicit action.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from tripwire.metrics.passk import MetricsReport, TaskMetrics, pass_hat_k

GATE_K = 4


class TauGateThresholds(BaseModel):
    """Defaults are this project's own choice: with 10 gate tasks, one task going from 4/4 to
    0/4 moves pass^4 by exactly 0.10, which passes; two such tasks fail."""

    model_config = ConfigDict(frozen=True)

    max_pass4_drop: float = Field(default=0.10, ge=0)
    max_token_rise: float = Field(default=0.25, ge=0)
    max_flaky_tasks: int = Field(default=1, ge=0)


DEFAULT_TAU_THRESHOLDS = TauGateThresholds()


class TauGateInputError(Exception):
    """A report lacks the config to compare, or holds it for more than one agent model."""


class GateViolation(BaseModel):
    model_config = ConfigDict(frozen=True)

    check: str
    baseline: str
    current: str
    delta: str
    detail: str


class ForgivenTask(BaseModel):
    model_config = ConfigDict(frozen=True)

    domain: str
    task_id: str
    baseline_successes: int
    candidate_successes: int
    trials: int


class SideSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    tasks: int
    pass_1: float | None
    pass_4: float | None
    mean_agent_tokens_per_task: float


class TauGateResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool
    baseline: SideSummary
    candidate: SideSummary
    candidate_pass_4_after_flake_rule: float | None
    forgiven: list[ForgivenTask]
    violations: list[GateViolation]


def _tasks_for(report: MetricsReport, config: str, side: str) -> dict[tuple[str, str], TaskMetrics]:
    tasks = [t for t in report.tasks if t.config == config]
    if not tasks:
        raise TauGateInputError(f"{side} report has no tasks for config {config!r}")
    models = sorted({t.agent_model for t in tasks})
    if len(models) > 1:
        raise TauGateInputError(
            f"{side} report has config {config!r} under several agent models: {models}"
        )
    return {(t.domain, t.task_id): t for t in tasks}


def _mean_pass(
    tasks: dict[tuple[str, str], TaskMetrics],
    k: int,
    successes: dict[tuple[str, str], int] | None = None,
) -> float | None:
    values = []
    for key, t in tasks.items():
        if t.trials < k:
            continue
        c = successes[key] if successes is not None else t.successes
        values.append(pass_hat_k(t.trials, c, k))
    return sum(values) / len(values) if values else None


def _summary(config: str, tasks: dict[tuple[str, str], TaskMetrics]) -> SideSummary:
    return SideSummary(
        config=config,
        agent_model=next(iter(tasks.values())).agent_model,
        tasks=len(tasks),
        pass_1=_mean_pass(tasks, 1),
        pass_4=_mean_pass(tasks, GATE_K),
        mean_agent_tokens_per_task=sum(t.mean_agent_tokens for t in tasks.values()) / len(tasks),
    )


type TaskKey = tuple[str, str]


def _coverage(
    base: dict[TaskKey, TaskMetrics], cand: dict[TaskKey, TaskMetrics]
) -> GateViolation | None:
    missing = [f"{d}/{t}" for d, t in sorted(base.keys() - cand.keys())]
    short = [
        f"{d}/{t}"
        for (d, t), task in sorted(cand.items())
        if (d, t) in base and task.trials < GATE_K
    ]
    parts = [f"missing {', '.join(missing)}"] * bool(missing) + [
        f"fewer than {GATE_K} trials on {', '.join(short)}"
    ] * bool(short)
    if not parts:
        return None
    return GateViolation(
        check="coverage",
        baseline=f"{len(base)} tasks",
        current=f"{len(cand)} tasks",
        delta="incomplete",
        detail="candidate cannot be gated: " + "; ".join(parts),
    )


def _forgive_flaky(
    base: dict[TaskKey, TaskMetrics], cand: dict[TaskKey, TaskMetrics], max_flaky: int
) -> list[ForgivenTask]:
    """Up to `max_flaky` tasks that lost exactly one trial count as noise, biggest pass^4 impact
    first."""

    def impact(key: TaskKey) -> float:
        t = cand[key]
        return pass_hat_k(t.trials, t.successes + 1, GATE_K) - pass_hat_k(
            t.trials, t.successes, GATE_K
        )

    one_lost = [k for k in cand if base[k].successes - cand[k].successes == 1]
    chosen = sorted(one_lost, key=lambda k: (-impact(k), k))[:max_flaky]
    return [
        ForgivenTask(
            domain=k[0],
            task_id=k[1],
            baseline_successes=base[k].successes,
            candidate_successes=cand[k].successes,
            trials=cand[k].trials,
        )
        for k in sorted(chosen)
    ]


def _pass4_drop(
    base: float | None, cand: float | None, limit: float, forgiven: int
) -> GateViolation | None:
    if base is None or cand is None or base - cand <= limit + 1e-9:
        return None
    return GateViolation(
        check="pass^4",
        baseline=f"{base:.3f}",
        current=f"{cand:.3f}",
        delta=f"-{base - cand:.3f}",
        detail=(
            f"pass^4 dropped by {base - cand:.3f} (limit {limit:.3f}, after forgiving {forgiven} "
            "flaky task(s)). If the agent changed on purpose, re-record with `tripwire tau run "
            "--mode record`, commit the cassettes, and update the baseline with "
            "`tripwire tau gate --update`."
        ),
    )


def _token_rise(base: float, cand: float, limit: float) -> GateViolation | None:
    rise = cand / base - 1 if base > 0 else 0.0
    if rise <= limit + 1e-9:
        return None
    return GateViolation(
        check="agent tokens per task",
        baseline=f"{base:.0f}",
        current=f"{cand:.0f}",
        delta=f"+{rise:.0%}",
        detail=f"agent tokens per task rose {rise:.0%} (limit {limit:.0%})",
    )


def evaluate_tau_gate(
    baseline: MetricsReport,
    candidate: MetricsReport,
    *,
    baseline_config: str = "baseline",
    candidate_config: str = "baseline",
    thresholds: TauGateThresholds = DEFAULT_TAU_THRESHOLDS,
) -> TauGateResult:
    base = _tasks_for(baseline, baseline_config, "baseline")
    cand = _tasks_for(candidate, candidate_config, "candidate")
    # The flake rule and pass^4 compare only tasks both sides ran with enough trials.
    gated = [k for k in base if k in cand and min(base[k].trials, cand[k].trials) >= GATE_K]
    base_gated = {k: base[k] for k in gated}
    cand_gated = {k: cand[k] for k in gated}
    forgiven = _forgive_flaky(base_gated, cand_gated, thresholds.max_flaky_tasks)
    adjusted = {k: t.successes for k, t in cand_gated.items()} | {
        (f.domain, f.task_id): f.candidate_successes + 1 for f in forgiven
    }
    base_pass4 = _mean_pass(base_gated, GATE_K)
    cand_pass4 = _mean_pass(cand_gated, GATE_K, adjusted)
    base_summary = _summary(baseline_config, base)
    cand_summary = _summary(candidate_config, cand)
    checks = [
        _coverage(base, cand),
        _pass4_drop(base_pass4, cand_pass4, thresholds.max_pass4_drop, len(forgiven)),
        _token_rise(
            base_summary.mean_agent_tokens_per_task,
            cand_summary.mean_agent_tokens_per_task,
            thresholds.max_token_rise,
        ),
    ]
    violations = [v for v in checks if v is not None]
    return TauGateResult(
        passed=not violations,
        baseline=base_summary,
        candidate=cand_summary,
        candidate_pass_4_after_flake_rule=cand_pass4,
        forgiven=forgiven,
        violations=violations,
    )


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def format_tau_gate(result: TauGateResult) -> str:
    b, c = result.baseline, result.candidate
    lines = [
        f"τ²-bench gate: {'PASS' if result.passed else 'FAIL'}",
        (
            f"  baseline  {b.config} ({b.agent_model}): {b.tasks} tasks, pass^1 {_fmt(b.pass_1)}, "
            f"pass^4 {_fmt(b.pass_4)}, agent tokens/task {b.mean_agent_tokens_per_task:.0f}"
        ),
        (
            f"  candidate {c.config} ({c.agent_model}): {c.tasks} tasks, pass^1 {_fmt(c.pass_1)}, "
            f"pass^4 {_fmt(c.pass_4)} ({_fmt(result.candidate_pass_4_after_flake_rule)} after "
            f"flake rule), agent tokens/task {c.mean_agent_tokens_per_task:.0f}"
        ),
    ]
    lines += [
        f"  forgiven as flaky: {f.domain}/{f.task_id} "
        f"({f.baseline_successes}/{f.trials} -> {f.candidate_successes}/{f.trials})"
        for f in result.forgiven
    ]
    lines += [
        f"  VIOLATION {v.check}: baseline {v.baseline}, current {v.current}, delta {v.delta}. "
        f"{v.detail}"
        for v in result.violations
    ]
    return "\n".join(lines)
