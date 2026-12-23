"""The τ²-bench regression gate. The rules are written down in docs/gate_rules.md.

Compares one config's tasks in a candidate metrics report against a committed baseline report:

1. **Per task.** Two-sided Fisher exact test on trial-level pass/fail, baseline against
   candidate. A task is flagged when p < 0.05 and its pass rate moved by more than 0.25. A flagged
   *stable* baseline task (it always passed, or always failed) that got worse is escalated: both
   sides are re-run for 20 fresh trials (candidate trials 101-120, baseline trials 201-220) and the
   two samples are compared with the same Fisher test. Confirmed only if that test is significant
   *and* a Beta-posterior check says the candidate is worse with probability above 0.95.
   Until both re-runs are recorded the gate warns ("escalation required") and does not fail.
2. **Aggregate.** Mean pass^4 may not fall below the baseline's by more than max(0.05, 2 x sigma),
   sigma being the bootstrap standard deviation of the baseline's own mean pass^4. Re-run trials
   are pooled with the first sample on both sides, never substituted for it.
3. **Cost.** Agent tokens per task may not rise by more than `max_token_rise`; also in dollars.

The constants below are fixed by design and were not tuned on any injected regression. Updating
the baseline is a separate, explicit action.
"""

from __future__ import annotations

import random
import statistics
from math import comb
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from tripwire.metrics.passk import (
    BASELINE_RERUN_FIRST_TRIAL,
    ESCALATION_FIRST_TRIAL,
    EscalationMetrics,
    MetricsReport,
    TaskMetrics,
    pass_hat_k,
)

GATE_K = 4
FISHER_ALPHA = 0.05
MIN_RATE_DELTA = 0.25
ESCALATION_TRIALS = 20
_EVIDENCE_CHARS = 300  # per failed trial in the report; the trace has the rest
MIN_TOLERANCE = 0.05
TOLERANCE_SIGMAS = 2
BOOTSTRAP_RESAMPLES = 1000
BOOTSTRAP_SEED = 20261224
POSTERIOR_THRESHOLD = 0.95
POSTERIOR_DRAWS = 20_000
POSTERIOR_SEED = 20261225


class TauGateThresholds(BaseModel):
    """Only the cost limit is configurable; the statistical constants above are fixed."""

    model_config = ConfigDict(frozen=True)

    max_token_rise: float = Field(default=0.25, ge=0)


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


type Escalation = Literal["none", "required", "reverted", "confirmed"]


class TaskReport(BaseModel):
    """One gated task. `escalation`: none (not flagged, or not a stable-task regression),
    required (flagged, no re-run recorded yet), reverted (re-run matched the baseline: a
    flake) or confirmed (re-run still below it: a regression)."""

    model_config = ConfigDict(frozen=True)

    domain: str
    task_id: str
    stability: Literal["stable", "flaky"]
    baseline_successes: int
    baseline_trials: int
    candidate_successes: int
    candidate_trials: int
    baseline_pass_k: float
    candidate_pass_k: float
    delta: float
    fisher_p: float
    flagged: bool
    escalation: Escalation
    escalation_successes: int | None = None  # the candidate's re-run
    escalation_trials: int | None = None
    escalated_pass_k: float | None = None
    baseline_rerun_successes: int | None = None
    baseline_rerun_trials: int | None = None
    baseline_rerun_pass_k: float | None = None
    escalation_p: float | None = None  # Fisher, candidate re-run against baseline re-run
    escalation_posterior: float | None = None  # P(candidate rate < baseline rate)
    pooled_baseline_pass_k: float | None = None
    pooled_candidate_pass_k: float | None = None
    evidence: list[str] = []

    @property
    def name(self) -> str:
        return f"{self.domain}/{self.task_id}"


class SideSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    tasks: int
    trials: int
    pass_1: float | None
    pass_4: float | None
    mean_agent_tokens_per_task: float
    mean_agent_dollars_per_task: float


class TauGateResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    passed: bool  # False only on `fail`; `warn` is a merge state that needs a person to confirm
    status: Literal["pass", "warn", "fail"]
    baseline: SideSummary
    candidate: SideSummary
    tolerance: float
    sigma: float
    aggregate_baseline_pass_4: float | None  # pooled with any re-run trials
    aggregate_candidate_pass_4: float | None
    margin: float | None  # candidate - (baseline - tolerance): negative fails
    tasks: list[TaskReport]
    escalations_required: list[str]
    recorded_trials: int  # candidate trials gated, plus every re-run trial used
    violations: list[GateViolation]
    warnings: list[GateViolation] = []


def fisher_two_sided(a_successes: int, a_trials: int, b_successes: int, b_trials: int) -> float:
    """Two-sided Fisher exact p-value for two groups of pass/fail trials: the total probability of
    every table (same margins) no more likely than the observed one."""
    successes = a_successes + b_successes
    total = comb(a_trials + b_trials, successes)

    def prob(x: int) -> float:
        return comb(a_trials, x) * comb(b_trials, successes - x) / total

    observed = prob(a_successes)
    low, high = max(0, successes - b_trials), min(a_trials, successes)
    p = sum(q for x in range(low, high + 1) if (q := prob(x)) <= observed * (1 + 1e-9))
    return min(1.0, p)


def prob_candidate_worse(
    cand_successes: int, cand_trials: int, base_successes: int, base_trials: int
) -> float:
    """P(candidate pass rate < baseline pass rate) under independent Beta(1, 1) priors, by seeded
    Monte Carlo over both posteriors."""
    rng = random.Random(POSTERIOR_SEED)
    worse = sum(
        rng.betavariate(1 + cand_successes, 1 + cand_trials - cand_successes)
        < rng.betavariate(1 + base_successes, 1 + base_trials - base_successes)
        for _ in range(POSTERIOR_DRAWS)
    )
    return worse / POSTERIOR_DRAWS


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


type TaskKey = tuple[str, str]


def _mean_pass(tasks: list[TaskMetrics], k: int) -> float | None:
    values = [pass_hat_k(t.trials, t.successes, k) for t in tasks if t.trials >= k]
    return sum(values) / len(values) if values else None


def _summary(config: str, tasks: dict[TaskKey, TaskMetrics]) -> SideSummary:
    members = list(tasks.values())
    return SideSummary(
        config=config,
        agent_model=members[0].agent_model,
        tasks=len(members),
        trials=sum(t.trials for t in members),
        pass_1=_mean_pass(members, 1),
        pass_4=_mean_pass(members, GATE_K),
        mean_agent_tokens_per_task=sum(t.mean_agent_tokens for t in members) / len(members),
        mean_agent_dollars_per_task=sum(t.mean_agent_micro_dollars for t in members)
        / len(members)
        / 1_000_000,
    )


def bootstrap_sigma(baseline: list[TaskMetrics]) -> float:
    """Standard deviation of the baseline's mean pass^4 under resampling: tasks with replacement,
    then each task's trials with replacement (a task's resampled successes are binomial)."""
    rng = random.Random(BOOTSTRAP_SEED)
    means = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        total = 0.0
        for t in rng.choices(baseline, k=len(baseline)):
            rate = t.successes / t.trials
            c = sum(rng.random() < rate for _ in range(t.trials))
            total += pass_hat_k(t.trials, c, GATE_K)
        means.append(total / len(baseline))
    return statistics.pstdev(means)


def _coverage(
    base: dict[TaskKey, TaskMetrics], cand: dict[TaskKey, TaskMetrics]
) -> GateViolation | None:
    missing = [f"{d}/{t}" for d, t in sorted(base.keys() - cand.keys())]
    short = [
        f"{d}/{t}"
        for (d, t), task in sorted(cand.items())
        if (d, t) in base and min(task.trials, base[(d, t)].trials) < GATE_K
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


def _task_report(
    base: TaskMetrics,
    cand: TaskMetrics,
    cand_rerun: EscalationMetrics | None,
    base_rerun: EscalationMetrics | None,
) -> TaskReport:
    base_rate, cand_rate = base.successes / base.trials, cand.successes / cand.trials
    p = fisher_two_sided(base.successes, base.trials, cand.successes, cand.trials)
    flagged = p < FISHER_ALPHA and abs(cand_rate - base_rate) > MIN_RATE_DELTA
    fields: dict[str, object] = {}
    escalation: Escalation = "none"
    if flagged and cand_rate < base_rate and not base.flaky:
        escalation = "required"
        if (
            cand_rerun is not None
            and base_rerun is not None
            and min(cand_rerun.trials, base_rerun.trials) >= ESCALATION_TRIALS
        ):
            c, b = cand_rerun, base_rerun
            rerun_p = fisher_two_sided(b.successes, b.trials, c.successes, c.trials)
            posterior = prob_candidate_worse(c.successes, c.trials, b.successes, b.trials)
            worse = c.successes / c.trials < b.successes / b.trials
            confirmed = worse and rerun_p < FISHER_ALPHA and posterior > POSTERIOR_THRESHOLD
            escalation = "confirmed" if confirmed else "reverted"
            fields = {
                "escalation_successes": c.successes,
                "escalation_trials": c.trials,
                "escalated_pass_k": pass_hat_k(c.trials, c.successes, GATE_K),
                "baseline_rerun_successes": b.successes,
                "baseline_rerun_trials": b.trials,
                "baseline_rerun_pass_k": pass_hat_k(b.trials, b.successes, GATE_K),
                "escalation_p": rerun_p,
                "escalation_posterior": posterior,
                "pooled_baseline_pass_k": pass_hat_k(
                    base.trials + b.trials, base.successes + b.successes, GATE_K
                ),
                "pooled_candidate_pass_k": pass_hat_k(
                    cand.trials + c.trials, cand.successes + c.successes, GATE_K
                ),
            }
    base_pass = pass_hat_k(base.trials, base.successes, GATE_K)
    cand_pass = pass_hat_k(cand.trials, cand.successes, GATE_K)
    return TaskReport(
        domain=base.domain,
        task_id=base.task_id,
        stability="flaky" if base.flaky else "stable",
        baseline_successes=base.successes,
        baseline_trials=base.trials,
        candidate_successes=cand.successes,
        candidate_trials=cand.trials,
        baseline_pass_k=base_pass,
        candidate_pass_k=cand_pass,
        delta=cand_pass - base_pass,
        fisher_p=p,
        flagged=flagged,
        escalation=escalation,
        **fields,  # type: ignore[arg-type]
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


def _task_violation(t: TaskReport) -> GateViolation | None:
    """A confirmed regression: both re-runs are in and the candidate is significantly worse."""
    if t.escalation != "confirmed":
        return None
    return GateViolation(
        check="task regression",
        baseline=f"{t.baseline_rerun_successes}/{t.baseline_rerun_trials}",
        current=f"{t.escalation_successes}/{t.escalation_trials}",
        delta=f"{t.delta:+.3f}",
        detail=(
            f"{t.name} went {t.baseline_successes}/{t.baseline_trials} -> "
            f"{t.candidate_successes}/{t.candidate_trials} (Fisher p {t.fisher_p:.3f}); re-run "
            f"{t.escalation_successes}/{t.escalation_trials} against baseline "
            f"{t.baseline_rerun_successes}/{t.baseline_rerun_trials} (Fisher p "
            f"{t.escalation_p:.3f}, P(candidate worse) {t.escalation_posterior:.3f}): a "
            "confirmed regression"
        ),
    )


def rerun_commands(t: TaskReport, candidate_config: str, baseline_config: str) -> list[str]:
    cand_last = ESCALATION_FIRST_TRIAL + ESCALATION_TRIALS - 1
    base_last = BASELINE_RERUN_FIRST_TRIAL + ESCALATION_TRIALS - 1
    return [
        (
            f"tripwire run --config {candidate_config} --tasks {t.name} "
            f"--trials {ESCALATION_FIRST_TRIAL}-{cand_last} --mode record"
        ),
        (
            f"tripwire run --config {baseline_config} --tasks {t.name} "
            f"--trials {BASELINE_RERUN_FIRST_TRIAL}-{base_last} --mode record"
        ),
        "tripwire metrics",
    ]


def _task_warning(
    t: TaskReport, candidate_config: str, baseline_config: str
) -> GateViolation | None:
    """Flagged, but the re-runs that would settle it are not recorded yet."""
    if t.escalation != "required":
        return None
    return GateViolation(
        check="escalation required",
        baseline=f"{t.baseline_successes}/{t.baseline_trials}",
        current=f"{t.candidate_successes}/{t.candidate_trials}",
        delta=f"{t.delta:+.3f}",
        detail=(
            f"{t.name} went {t.baseline_successes}/{t.baseline_trials} -> "
            f"{t.candidate_successes}/{t.candidate_trials} (Fisher p {t.fisher_p:.3f}). Confirm "
            f"with {ESCALATION_TRIALS} fresh trials on each side: "
            + "; ".join(rerun_commands(t, candidate_config, baseline_config))
        ),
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
    cand_reruns = {
        (e.domain, e.task_id): e for e in candidate.escalations if e.config == candidate_config
    }
    # Baseline re-runs are recorded while a pull request is gated, so they arrive with the
    # candidate's report; the baseline file may carry some too.
    base_reruns = {
        (e.domain, e.task_id): e
        for e in [*baseline.baseline_reruns, *candidate.baseline_reruns]
        if e.config == baseline_config
    }
    gated = sorted(
        (k for k in base if k in cand and min(base[k].trials, cand[k].trials) >= GATE_K),
        key=lambda k: (k[0], int(k[1]) if k[1].isdigit() else 0, k[1]),
    )
    reports = [
        _task_report(base[k], cand[k], cand_reruns.get(k), base_reruns.get(k)) for k in gated
    ]

    base_members = [base[k] for k in gated]
    # Re-run trials are pooled with the first sample, on both sides, never substituted for it.
    resolved = {(r.domain, r.task_id) for r in reports if r.escalation in ("confirmed", "reverted")}

    def pooled(task: TaskMetrics, rerun: EscalationMetrics | None, key: TaskKey) -> TaskMetrics:
        if key not in resolved or rerun is None:
            return task
        return task.model_copy(
            update={
                "trials": task.trials + rerun.trials,
                "successes": task.successes + rerun.successes,
            }
        )

    base_pass4 = _mean_pass([pooled(base[k], base_reruns.get(k), k) for k in gated], GATE_K)
    cand_pass4 = _mean_pass([pooled(cand[k], cand_reruns.get(k), k) for k in gated], GATE_K)
    sigma = bootstrap_sigma(base_members) if base_members else 0.0
    tolerance = max(MIN_TOLERANCE, TOLERANCE_SIGMAS * sigma)

    base_summary, cand_summary = _summary(baseline_config, base), _summary(candidate_config, cand)
    violations = [
        v
        for v in [
            _coverage(base, cand),
            *(_task_violation(t) for t in reports),
            _token_rise(
                base_summary.mean_agent_tokens_per_task,
                cand_summary.mean_agent_tokens_per_task,
                thresholds.max_token_rise,
            ),
        ]
        if v is not None
    ]
    if base_pass4 is not None and cand_pass4 is not None and cand_pass4 < base_pass4 - tolerance:
        violations.insert(
            0,
            GateViolation(
                check="pass^4",
                baseline=f"{base_pass4:.3f}",
                current=f"{cand_pass4:.3f}",
                delta=f"-{base_pass4 - cand_pass4:.3f}",
                detail=(
                    f"pass^4 dropped by {base_pass4 - cand_pass4:.3f} (tolerance {tolerance:.3f} "
                    f"= max({MIN_TOLERANCE}, {TOLERANCE_SIGMAS} x bootstrap sigma {sigma:.3f})). "
                    "If the agent changed on purpose, re-record with `tripwire run --mode "
                    "record`, commit the cassettes, and update the baseline with "
                    "`tripwire gate --update`."
                ),
            ),
        )
    warnings = [
        w for t in reports if (w := _task_warning(t, candidate_config, baseline_config)) is not None
    ]
    used = [
        r
        for t in reports
        if t.escalation in ("confirmed", "reverted")
        for r in (cand_reruns[(t.domain, t.task_id)], base_reruns[(t.domain, t.task_id)])
    ]
    return TauGateResult(
        passed=not violations,
        status="fail" if violations else "warn" if warnings else "pass",
        baseline=base_summary,
        candidate=cand_summary,
        tolerance=tolerance,
        sigma=sigma,
        aggregate_baseline_pass_4=base_pass4,
        aggregate_candidate_pass_4=cand_pass4,
        margin=None
        if base_pass4 is None or cand_pass4 is None
        else cand_pass4 - base_pass4 + tolerance,
        tasks=reports,
        escalations_required=[t.name for t in reports if t.escalation == "required"],
        recorded_trials=cand_summary.trials + sum(r.trials for r in used),
        violations=violations,
        warnings=warnings,
    )


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def _outcome(t: TaskReport) -> str:
    match t.escalation:
        case "confirmed":
            return "REGRESSION (confirmed by re-runs)"
        case "reverted":
            return "flake (re-runs did not confirm)"
        case "required":
            return "ESCALATION REQUIRED (warn)"
        case "none":
            return "flagged, not escalated" if t.flagged else "ok"


def format_tau_gate(result: TauGateResult) -> str:
    b, c = result.baseline, result.candidate
    lines = [
        f"τ²-bench gate: {result.status.upper()}",
        (
            f"  baseline  {b.config} ({b.agent_model}): {b.tasks} tasks, {b.trials} trials, "
            f"pass^1 {_fmt(b.pass_1)}, pass^4 {_fmt(b.pass_4)}, agent tokens/task "
            f"{b.mean_agent_tokens_per_task:.0f}, ${b.mean_agent_dollars_per_task:.4f}/task"
        ),
        (
            f"  candidate {c.config} ({c.agent_model}): {c.tasks} tasks, {c.trials} trials, "
            f"pass^1 {_fmt(c.pass_1)}, pass^4 {_fmt(c.pass_4)}, agent tokens/task "
            f"{c.mean_agent_tokens_per_task:.0f}, ${c.mean_agent_dollars_per_task:.4f}/task"
        ),
        (
            f"  aggregate pass^4 {_fmt(result.aggregate_baseline_pass_4)} -> "
            f"{_fmt(result.aggregate_candidate_pass_4)}, tolerance {result.tolerance:.3f} "
            f"(bootstrap sigma {result.sigma:.3f}), margin {_fmt(result.margin)}"
        ),
        (
            f"  trials recorded for this gate: {result.recorded_trials}; cost delta "
            f"{c.mean_agent_dollars_per_task - b.mean_agent_dollars_per_task:+.4f} $/task "
            f"({c.mean_agent_tokens_per_task / b.mean_agent_tokens_per_task - 1:+.0%} tokens)"
        ),
        "  task            stability  base  cand  pass^4 b -> c  delta   Fisher p  outcome",
    ]
    for t in result.tasks:
        row = (
            f"  {t.name:<15} {t.stability:<10} {t.baseline_successes}/{t.baseline_trials:<3} "
            f"{t.candidate_successes}/{t.candidate_trials:<3} "
            f"{t.baseline_pass_k:.2f} -> {t.candidate_pass_k:.2f}  {t.delta:+.2f}   "
            f"{t.fisher_p:.3f}     {_outcome(t)}"
        )
        lines.append(row)
        if t.escalation_trials is not None and t.escalation_p is not None:
            lines.append(
                f"      re-run: candidate {t.escalation_successes}/{t.escalation_trials} "
                f"(pass^4 {_fmt(t.escalated_pass_k)}) vs baseline "
                f"{t.baseline_rerun_successes}/{t.baseline_rerun_trials} "
                f"(pass^4 {_fmt(t.baseline_rerun_pass_k)}): Fisher p {t.escalation_p:.3f}, "
                f"P(candidate worse) {t.escalation_posterior:.3f}; pooled pass^4 "
                f"{_fmt(t.pooled_baseline_pass_k)} -> {_fmt(t.pooled_candidate_pass_k)}"
            )
        lines += [f"      {e}" for e in t.evidence]
    lines += [
        f"  VIOLATION {v.check}: baseline {v.baseline}, current {v.current}, delta {v.delta}. "
        f"{v.detail}"
        for v in result.violations
    ]
    lines += [
        f"  WARNING {w.check}: baseline {w.baseline}, current {w.current}, delta {w.delta}. "
        f"{w.detail}"
        for w in result.warnings
    ]
    return "\n".join(lines)


def attach_evidence(
    result: TauGateResult,
    *,
    config: str,
    runs_dir: Path,
    expectations_path: Path,
    scores_path: Path,
) -> TauGateResult:
    """Name, for each task that got worse, its failed trials' tool-call diff and the judge's
    rationale (when that episode was scored). Only tasks that matter to the verdict get it: a
    confirmed or pending regression, or any lost trial when the gate failed."""
    from tripwire.assertions.tau import build_assertion_report, load_expectations
    from tripwire.core.store import read_jsonl
    from tripwire.judge.policy import PolicyScore, list_episodes

    wanted = {
        t.name
        for t in result.tasks
        if t.escalation in ("confirmed", "required")
        or (not result.passed and t.candidate_successes < t.baseline_successes)
    }
    if not wanted:
        return result
    checks = {
        (e.domain, e.task_id, e.trial): e
        for e in build_assertion_report(runs_dir, load_expectations(expectations_path)).episodes
        if e.config == config
    }
    runs = {
        (e.domain, e.task_id, e.trial): e for e in list_episodes(runs_dir) if e.config == config
    }
    scores = (
        {s.run_id: s for s in read_jsonl(scores_path, PolicyScore)} if scores_path.exists() else {}
    )
    updated = []
    for t in result.tasks:
        if t.name not in wanted:
            updated.append(t)
            continue
        notes = []
        for (domain, task_id, trial), run in sorted(runs.items(), key=lambda kv: kv[0][2]):
            if (domain, task_id) != (t.domain, t.task_id) or run.succeeded:
                continue
            failed = (
                checks[(domain, task_id, trial)].failed
                if (domain, task_id, trial) in checks
                else []
            )
            diff = "; ".join(c.detail for c in failed) or "no tool-call assertion failed"
            diff = diff if len(diff) <= _EVIDENCE_CHARS else diff[:_EVIDENCE_CHARS] + "..."
            score = scores.get(run.run_id)
            judge = score.verdict.policy_violation_rationale if score else "not scored by the judge"
            notes.append(f"trial {trial}: tool calls: {diff} | judge: {judge}")
        updated.append(t.model_copy(update={"evidence": notes}))
    return result.model_copy(update={"tasks": updated})
