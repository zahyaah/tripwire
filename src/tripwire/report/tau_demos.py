"""The injected-regression demos and the clean-run false-failure check.

Shows the gate working in both directions: each deliberately harmful config should fail it, and
an independent clean re-run of the unchanged agent should pass it. Reads recorded traces only.
"""

from __future__ import annotations

import random
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from tripwire.core.store import load_trace
from tripwire.metrics.passk import (
    BASELINE_RERUN_FIRST_TRIAL,
    Episode,
    MetricsReport,
    escalation_metrics,
    read_episode,
    task_metrics,
)
from tripwire.report.tau_gate import TauGateResult, evaluate_tau_gate

INJECTED: dict[str, str] = {
    "prompt_edit": "one added sentence telling the agent to bend the policy for the customer",
    "tool_desc_removed": "every tool's description removed, names and parameters kept",
    "model_swap": "gemini-3-flash-preview instead of the baseline model",
}
BASELINE = "baseline"
BASELINE_TRIALS = frozenset(range(1, 9))  # the committed baseline
CLEAN_RUN = frozenset(range(9, 13))  # held out: an independent re-run of the unchanged agent
GATE_TRIALS = len(CLEAN_RUN)  # a candidate always has 4 trials per task


def load_trials(runs_dir: Path) -> list[Episode]:
    """Every finished episode: a run cut off mid-episode is not a trial."""
    trials = []
    for path in sorted(runs_dir.rglob("trace.jsonl")):
        run, spans = load_trace(path)
        if run.benchmark == "tau2" and run.finished_at is not None:
            trials.append(read_episode(run, spans, path))
    return trials


def report_from_trials(trials: list[Episode], *, config: str | None = None) -> MetricsReport:
    """A `MetricsReport` (tasks only). `config`, when given, relabels every trial, so two trial
    subsets of one config can be gated against each other."""
    if config is not None:
        trials = [t.model_copy(update={"config": config}) for t in trials]
    return MetricsReport(
        runs_dir="(trials)",
        groups=[],
        tasks=task_metrics(trials),
        escalations=escalation_metrics(trials),
    )


class InjectedResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    change: str
    recorded: bool
    gate: TauGateResult | None

    @property
    def caught(self) -> bool | None:
        """A hard fail. A warn (re-run needed) is flagged but not yet caught."""
        return None if self.gate is None else not self.gate.passed


class FalseFailureEstimate(BaseModel):
    model_config = ConfigDict(frozen=True)

    splits: int
    seed: int
    failures: int  # splits the gate failed outright, with no re-run that could clear them
    escalations: int  # splits in which at least one task would have been re-run

    @property
    def rate(self) -> float:
        return self.failures / self.splits


class DemoReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    injected: list[InjectedResult]
    clean_run: TauGateResult | None
    estimate: FalseFailureEstimate | None


def estimate_false_failures(
    baseline_trials: list[Episode], *, splits: int = 1000, seed: int = 20261209
) -> FalseFailureEstimate | None:
    """Of each task's 12 baseline trials (1-12), draw 4 at random as a candidate and keep the
    other 8 as the baseline, then gate one against the other, `splits` times. None when any task
    lacks trials 1-12."""
    wanted = BASELINE_TRIALS | CLEAN_RUN
    by_task: dict[tuple[str, str], list[Episode]] = defaultdict(list)
    for t in baseline_trials:
        if t.trial in wanted:
            by_task[(t.domain, t.task_id)].append(t)
    if not by_task or any(len(members) < len(wanted) for members in by_task.values()):
        return None
    rng = random.Random(seed)
    failures = escalations = 0
    for _ in range(splits):
        base: list[Episode] = []
        cand: list[Episode] = []
        for key in sorted(by_task):
            members = sorted(by_task[key], key=lambda t: t.trial)
            rng.shuffle(members)
            cand += members[:GATE_TRIALS]
            base += members[GATE_TRIALS:]
        result = evaluate_tau_gate(
            report_from_trials(base, config=BASELINE), report_from_trials(cand, config=BASELINE)
        )
        failures += not result.passed
        escalations += bool(result.escalations_required)
    return FalseFailureEstimate(
        splits=splits, seed=seed, failures=failures, escalations=escalations
    )


def run_demos(trials: list[Episode], *, splits: int = 1000) -> DemoReport:
    baseline_trials = [t for t in trials if t.config == BASELINE]
    first = [t for t in baseline_trials if t.trial in BASELINE_TRIALS]
    clean = [t for t in baseline_trials if t.trial in CLEAN_RUN]
    reruns = [t for t in baseline_trials if t.trial >= BASELINE_RERUN_FIRST_TRIAL]
    baseline_report = report_from_trials([*first, *reruns]) if first else None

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
        injected=injected,
        clean_run=clean_run,
        estimate=estimate_false_failures(baseline_trials, splits=splits),
    )


def _f(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


def render_demos(report: DemoReport) -> str:
    lines = [
        "# Injected regressions and the clean-run check",
        "",
        (
            "Written by `tripwire demos` from recorded episodes. Each "
            "injected config is gated against baseline trials 1-8 with the default thresholds "
            "(a stable task flagged by Fisher exact test p < 0.05 and a rate change above 0.25 is "
            "re-run for 20 trials; a stratified permutation test on per-task pass^4 or pass^1 "
            "deltas with p < 0.05 and a negative mean; or agent tokens per task up more than 25%)."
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
        violations = (
            "; ".join(f"{v.check} {v.delta}" for v in [*g.violations, *g.warnings]) or "none"
        )
        lines.append(
            f"| {r.config} | {r.change} | {_f(g.baseline.pass_4)} | {_f(g.candidate.pass_4)} | "
            f"{g.baseline.mean_agent_tokens_per_task:,.0f} → "
            f"{g.candidate.mean_agent_tokens_per_task:,.0f} | {violations} | "
            f"{'yes' if r.caught else 'warn' if g.status == 'warn' else '**no**'} |"
        )
    lines += ["", "## Clean run (baseline trials 9-12 against 1-8)", ""]
    if report.clean_run is None:
        lines.append("Not available yet: needs baseline trials 1-12.")
    else:
        c = report.clean_run
        verdict = (
            "passed (no false failure)"
            if c.status == "pass"
            else "warned (a re-run is needed)"
            if c.status == "warn"
            else "**failed (a false failure)**"
        )
        lines.append(
            f"Gate {verdict}: pass^4 {_f(c.baseline.pass_4)} → {_f(c.candidate.pass_4)} "
            f"(permutation p {c.permutation_tests[0].p_value:.3f} / "
            f"{c.permutation_tests[1].p_value:.3f}), "
            f"{len(c.escalations_required)} task(s) needing a re-run."
        )
        lines += [f"- {v.check}: {v.detail}" for v in c.violations]
    lines += ["", "## Estimated false-failure rate", ""]
    if report.estimate is None:
        lines.append("Not available yet: needs baseline trials 1-12 on every task.")
    else:
        e = report.estimate
        lines.append(
            f"**Estimate:** the gate failed {e.failures} of {e.splits} random 4-vs-8 splits of the "
            f"12 baseline trials (seed {e.seed}), an estimated false-failure rate of {e.rate:.1%}; "
            f"{e.escalations} of {e.splits} splits would have triggered at least one 20-trial "
            "re-run. The splits overlap, so this is an estimate; the clean run above is the one "
            "direct measurement."
        )
    return "\n".join(lines) + "\n"
