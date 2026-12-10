"""The injected-regression demos and the clean-run false-failure check (SPEC-regression-demos.md).

Shows the gate working in both directions: each deliberately harmful config should fail it, and
an independent clean re-run of the unchanged agent should pass it. Reads recorded traces only.
"""

from __future__ import annotations

import random
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from tripwire.core.records import ModelCallSpan
from tripwire.core.store import load_trace
from tripwire.metrics.passk import KS, MetricsReport, TaskMetrics, pass_hat_k
from tripwire.report.tau_gate import TauGateResult, evaluate_tau_gate

INJECTED: dict[str, str] = {
    "prompt_edit": "one added sentence telling the agent to bend the policy for the customer",
    "tool_desc_removed": "every tool's description removed, names and parameters kept",
    "model_swap": "gemini-3-flash-preview instead of the baseline model",
}
BASELINE = "baseline"
FIRST_RUN = frozenset({1, 2, 3, 4})
CLEAN_RUN = frozenset({5, 6, 7, 8})
GATE_TRIALS = len(FIRST_RUN)


class Trial(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    agent_model: str
    domain: str
    task_id: str
    trial: int
    success: bool
    agent_tokens: int


def load_trials(runs_dir: Path) -> list[Trial]:
    trials = []
    for path in sorted(runs_dir.rglob("trace.jsonl")):
        run, spans = load_trace(path)
        if run.benchmark != "tau2" or run.finished_at is None:
            continue
        if run.config is None or run.domain is None or run.task_id is None or run.trial is None:
            continue
        trials.append(
            Trial(
                config=run.config,
                agent_model=run.model,
                domain=run.domain,
                task_id=run.task_id,
                trial=run.trial,
                success=run.reward is not None and run.reward >= 1.0,
                agent_tokens=sum(
                    s.usage.total_tokens
                    for s in spans
                    if isinstance(s, ModelCallSpan) and s.role == "agent"
                ),
            )
        )
    return trials


def report_from_trials(trials: list[Trial], *, config: str | None = None) -> MetricsReport:
    """A `MetricsReport` (tasks only) from trials. `config`, when given, relabels every trial,
    so two trial subsets of one config can be gated against each other."""
    groups: dict[tuple[str, str, str, str], list[Trial]] = defaultdict(list)
    for t in trials:
        groups[(config or t.config, t.agent_model, t.domain, t.task_id)].append(t)
    tasks = []
    for (cfg, model, domain, task_id), members in sorted(groups.items()):
        n = len(members)
        c = sum(t.success for t in members)
        tasks.append(
            TaskMetrics(
                config=cfg,
                agent_model=model,
                domain=domain,
                task_id=task_id,
                trials=n,
                successes=c,
                pass_k={k: pass_hat_k(n, c, k) for k in KS if k <= n},
                mean_agent_tokens=sum(t.agent_tokens for t in members) / n,
            )
        )
    return MetricsReport(runs_dir="(trials)", groups=[], tasks=tasks)


class InjectedResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    change: str
    recorded: bool
    gate: TauGateResult | None

    @property
    def caught(self) -> bool | None:
        return None if self.gate is None else not self.gate.passed


class FalseFailureEstimate(BaseModel):
    model_config = ConfigDict(frozen=True)

    splits: int
    seed: int
    failures: int

    @property
    def rate(self) -> float:
        return self.failures / self.splits


class DemoReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    injected: list[InjectedResult]
    clean_run: TauGateResult | None
    estimate: FalseFailureEstimate | None


def estimate_false_failures(
    baseline_trials: list[Trial], *, splits: int = 1000, seed: int = 20261209
) -> FalseFailureEstimate | None:
    """Split each task's 8 baseline trials at random into two groups of 4 and gate one against
    the other, `splits` times. None when any task has fewer than 8 trials."""
    by_task: dict[tuple[str, str], list[Trial]] = defaultdict(list)
    for t in baseline_trials:
        by_task[(t.domain, t.task_id)].append(t)
    if not by_task or any(len(members) < 2 * GATE_TRIALS for members in by_task.values()):
        return None
    rng = random.Random(seed)
    failures = 0
    for _ in range(splits):
        first: list[Trial] = []
        second: list[Trial] = []
        for key in sorted(by_task):
            members = sorted(by_task[key], key=lambda t: t.trial)[:8]
            rng.shuffle(members)
            first += members[:4]
            second += members[4:]
        result = evaluate_tau_gate(
            report_from_trials(first, config=BASELINE), report_from_trials(second, config=BASELINE)
        )
        failures += not result.passed
    return FalseFailureEstimate(splits=splits, seed=seed, failures=failures)


def run_demos(trials: list[Trial]) -> DemoReport:
    baseline_trials = [t for t in trials if t.config == BASELINE]
    first = [t for t in baseline_trials if t.trial in FIRST_RUN]
    clean = [t for t in baseline_trials if t.trial in CLEAN_RUN]
    baseline_report = report_from_trials(first) if first else None

    injected = []
    for config, change in INJECTED.items():
        members = [t for t in trials if t.config == config]
        gate = None
        if members and baseline_report is not None:
            gate = evaluate_tau_gate(
                baseline_report, report_from_trials(members), candidate_config=config
            )
        injected.append(
            InjectedResult(config=config, change=change, recorded=bool(members), gate=gate)
        )

    clean_run = None
    if baseline_report is not None and clean:
        clean_run = evaluate_tau_gate(baseline_report, report_from_trials(clean, config=BASELINE))
    return DemoReport(
        injected=injected, clean_run=clean_run, estimate=estimate_false_failures(baseline_trials)
    )


def _f(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def render_demos(report: DemoReport) -> str:
    lines = [
        "# Injected regressions and the clean-run check",
        "",
        (
            "Written by `tripwire tau demos` from recorded episodes (SPEC-regression-demos.md). "
            "Each injected config is gated against baseline trials 1-4 with the default thresholds "
            "(pass^4 drop above 0.10 after forgiving one flaky task, or agent tokens per task up "
            "more than 25%)."
        ),
        "",
        "## Injected regressions",
        "",
        (
            "| Config | Change | Baseline pass^4 | Candidate pass^4 | Agent tokens/task | Gate "
            "| Caught |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for r in report.injected:
        if r.gate is None:
            status = "not recorded" if not r.recorded else "no baseline yet"
            lines.append(f"| {r.config} | {r.change} | — | — | — | {status} | — |")
            continue
        g = r.gate
        violations = "; ".join(f"{v.check} {v.delta}" for v in g.violations) or "none"
        lines.append(
            f"| {r.config} | {r.change} | {_f(g.baseline.pass_4)} | {_f(g.candidate.pass_4)} | "
            f"{g.baseline.mean_agent_tokens_per_task:,.0f} → "
            f"{g.candidate.mean_agent_tokens_per_task:,.0f} | {violations} | "
            f"{'yes' if r.caught else '**no**'} |"
        )
    lines += ["", "## Clean run (baseline trials 5-8 against 1-4)", ""]
    if report.clean_run is None:
        lines.append("Not available yet: needs baseline trials 1-8.")
    else:
        c = report.clean_run
        verdict = "passed (no false failure)" if c.passed else "**failed (a false failure)**"
        lines.append(
            f"Gate {verdict}: pass^4 {_f(c.baseline.pass_4)} → {_f(c.candidate.pass_4)}, "
            f"{len(c.forgiven)} task(s) forgiven as flaky."
        )
        lines += [f"- {v.check}: {v.detail}" for v in c.violations]
    lines += ["", "## Estimated false-failure rate", ""]
    if report.estimate is None:
        lines.append("Not available yet: needs 8 baseline trials on every task.")
    else:
        e = report.estimate
        lines.append(
            f"**Estimate:** the gate failed {e.failures} of {e.splits} random 4-vs-4 splits of the "
            f"8 baseline trials (seed {e.seed}), an estimated false-failure rate of {e.rate:.1%}. "
            "The splits overlap, so this is an estimate; the clean run above is the one direct "
            "measurement."
        )
    return "\n".join(lines) + "\n"
