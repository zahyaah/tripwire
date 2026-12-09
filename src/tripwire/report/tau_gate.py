"""The τ²-bench regression gate (SPEC-tau-gate.md).

Compares one config's tasks in a candidate metrics report against a committed baseline report.
It fails when pass^4 drops by more than `max_pass4_drop` after the flake rule, when agent tokens
per task rise by more than `max_token_rise`, or when the candidate does not cover every baseline
task with at least 4 trials. Latency and pass^1 are reported, never gated. Updating the baseline
is a separate, explicit action.
"""

from __future__ import annotations

from pathlib import Path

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
    violations: list[GateViolation] = []

    missing = sorted(key for key in base if key not in cand)
    short = sorted(key for key, t in cand.items() if key in base and t.trials < GATE_K)
    if missing or short:
        parts = []
        if missing:
            parts.append("missing " + ", ".join(f"{d}/{t}" for d, t in missing))
        if short:
            parts.append(
                f"fewer than {GATE_K} trials on " + ", ".join(f"{d}/{t}" for d, t in short)
            )
        violations.append(
            GateViolation(
                check="coverage",
                baseline=f"{len(base)} tasks",
                current=f"{len(cand)} tasks",
                delta="incomplete",
                detail="candidate cannot be gated: " + "; ".join(parts),
            )
        )

    # Flake rule: compare only tasks both sides cover with enough trials.
    shared = {k: cand[k] for k in base if k in cand and cand[k].trials >= GATE_K}
    base_shared = {k: base[k] for k in shared if base[k].trials >= GATE_K}
    shared = {k: shared[k] for k in base_shared}
    adjusted = {k: t.successes for k, t in shared.items()}
    candidates = [k for k, t in shared.items() if base_shared[k].successes - t.successes == 1]

    def impact(key: tuple[str, str]) -> float:
        t = shared[key]
        return pass_hat_k(t.trials, t.successes + 1, GATE_K) - pass_hat_k(
            t.trials, t.successes, GATE_K
        )

    forgiven_keys = sorted(candidates, key=lambda k: (-impact(k), k))[: thresholds.max_flaky_tasks]
    for key in forgiven_keys:
        adjusted[key] += 1
    forgiven = [
        ForgivenTask(
            domain=key[0],
            task_id=key[1],
            baseline_successes=base_shared[key].successes,
            candidate_successes=shared[key].successes,
            trials=shared[key].trials,
        )
        for key in sorted(forgiven_keys)
    ]

    base_pass4 = _mean_pass(base_shared, GATE_K)
    cand_pass4 = _mean_pass(shared, GATE_K, adjusted)
    if base_pass4 is not None and cand_pass4 is not None:
        drop = base_pass4 - cand_pass4
        if drop > thresholds.max_pass4_drop + 1e-9:
            violations.append(
                GateViolation(
                    check="pass^4",
                    baseline=f"{base_pass4:.3f}",
                    current=f"{cand_pass4:.3f}",
                    delta=f"-{drop:.3f}",
                    detail=(
                        f"pass^4 dropped by {drop:.3f} (limit {thresholds.max_pass4_drop:.3f}, "
                        f"after forgiving {len(forgiven)} flaky task(s)). If the agent changed on "
                        "purpose, re-record with `tripwire tau run --mode record`, commit the "
                        "cassettes, and update the baseline with `tripwire tau gate --update`."
                    ),
                )
            )

    base_tokens = _summary(baseline_config, base).mean_agent_tokens_per_task
    cand_tokens = _summary(candidate_config, cand).mean_agent_tokens_per_task
    if base_tokens > 0:
        rise = cand_tokens / base_tokens - 1
        if rise > thresholds.max_token_rise + 1e-9:
            violations.append(
                GateViolation(
                    check="agent tokens per task",
                    baseline=f"{base_tokens:.0f}",
                    current=f"{cand_tokens:.0f}",
                    delta=f"+{rise:.0%}",
                    detail=(
                        f"agent tokens per task rose {rise:.0%} "
                        f"(limit {thresholds.max_token_rise:.0%})"
                    ),
                )
            )

    return TauGateResult(
        passed=not violations,
        baseline=_summary(baseline_config, base),
        candidate=_summary(candidate_config, cand),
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
        f"  baseline  {b.config} ({b.agent_model}): {b.tasks} tasks, pass^1 {_fmt(b.pass_1)}, "
        f"pass^4 {_fmt(b.pass_4)}, agent tokens/task {b.mean_agent_tokens_per_task:.0f}",
        f"  candidate {c.config} ({c.agent_model}): {c.tasks} tasks, pass^1 {_fmt(c.pass_1)}, "
        f"pass^4 {_fmt(c.pass_4)} ({_fmt(result.candidate_pass_4_after_flake_rule)} after "
        f"flake rule), agent tokens/task {c.mean_agent_tokens_per_task:.0f}",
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


def update_tau_baseline(report: MetricsReport, baseline_path: Path) -> None:
    """The only writer of the baseline file; called only by `tripwire tau gate --update`."""
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
