"""The τ²-bench gate on hand-built trial matrices. Every random draw is seeded in the gate."""

from __future__ import annotations

from pathlib import Path

import pytest

from tripwire.metrics.passk import EscalationMetrics, MetricsReport, TaskMetrics, pass_hat_k
from tripwire.report.tau_gate import (
    TauGateInputError,
    evaluate_tau_gate,
    fisher_two_sided,
    format_tau_gate,
    paired_sign_flip_p,
    prob_candidate_worse,
)


def _task(
    task_id: str,
    successes: int,
    *,
    trials: int = 4,
    tokens: float = 1000.0,
    config: str = "baseline",
    model: str = "agent",
    domain: str = "retail",
) -> TaskMetrics:
    return TaskMetrics(
        config=config,
        agent_model=model,
        domain=domain,
        task_id=task_id,
        trials=trials,
        successes=successes,
        pass_k={k: pass_hat_k(trials, successes, k) for k in (1, 2, 3, 4) if k <= trials},
        mean_agent_tokens=tokens,
    )


def _report(
    tasks: list[TaskMetrics],
    escalations: list[EscalationMetrics] | None = None,
    baseline_reruns: list[EscalationMetrics] | None = None,
) -> MetricsReport:
    return MetricsReport(
        runs_dir="x",
        groups=[],
        tasks=tasks,
        escalations=escalations or [],
        baseline_reruns=baseline_reruns or [],
    )


def _many(first: int, rest: int = 4, *, n: int = 30, **kwargs: object) -> list[TaskMetrics]:
    """`n` tasks: task 0 has `first` successes of 4, the others `rest`. Thirty tasks, so that one
    collapsed task stays one non-zero paired delta of thirty, which no sign-flip test can flag."""
    return [_task(str(i), first if i == 0 else rest, **kwargs) for i in range(n)]  # type: ignore[arg-type]


def _ten(successes: list[int], **kwargs: object) -> MetricsReport:
    return _report([_task(str(i), c, **kwargs) for i, c in enumerate(successes)])  # type: ignore[arg-type]


def _rerun(task_id: str, successes: int, trials: int = 20) -> EscalationMetrics:
    return EscalationMetrics(
        config="baseline",
        agent_model="agent",
        domain="retail",
        task_id=task_id,
        trials=trials,
        successes=successes,
    )


_BASE = _ten([4] * 10)


# --- Fisher exact test ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "p"),
    [
        ((4, 4), (0, 4), 2 / 70),
        ((4, 4), (3, 4), 1.0),
        ((4, 4), (2, 4), 0.428571),
        ((3, 4), (1, 4), 0.485714),
        ((4, 4), (4, 4), 1.0),
    ],
)
def test_fisher_two_sided_matches_known_values(
    a: tuple[int, int], b: tuple[int, int], p: float
) -> None:
    assert fisher_two_sided(*a, *b) == pytest.approx(p, abs=1e-6)
    assert fisher_two_sided(*b, *a) == pytest.approx(p, abs=1e-6)  # symmetric


# --- Per-task test and escalation ----------------------------------------------------------------


def test_clean_baseline_has_no_flags_and_no_escalations() -> None:
    result = evaluate_tau_gate(_BASE, _BASE)
    assert result.passed and result.status == "pass" and result.violations == []
    assert result.escalations_required == [] and result.warnings == []
    assert not any(t.flagged for t in result.tasks)
    assert [(t.metric, t.p_value, t.significant) for t in result.paired] == [
        ("pass^4", 1.0, False),
        ("pass^1", 1.0, False),
    ]


def test_stable_task_collapsing_warns_with_the_commands_to_confirm_it() -> None:
    result = evaluate_tau_gate(_report(_many(4)), _report(_many(0)))
    assert result.status == "warn" and result.passed  # a merge state a person must confirm
    assert result.escalations_required == ["retail/0"]
    task = result.tasks[0]
    assert (task.stability, task.flagged, task.escalation) == ("stable", True, "required")
    assert task.fisher_p == pytest.approx(2 / 70)
    (warning,) = result.warnings
    assert warning.check == "escalation required"
    assert "--config baseline --tasks retail/0 --trials 101-120 --mode record" in warning.detail
    assert "--config baseline --tasks retail/0 --trials 201-220 --mode record" in warning.detail
    assert "WARN" in format_tau_gate(result).splitlines()[0]


def test_one_side_rerun_alone_is_still_a_warning() -> None:
    cand = _report(_many(0), [_rerun("0", 3)])
    assert evaluate_tau_gate(_report(_many(4)), cand).status == "warn"
    base = _report(_many(4), baseline_reruns=[_rerun("0", 20)])
    assert evaluate_tau_gate(base, _report(_many(0))).status == "warn"


def test_two_sided_rerun_that_confirms_fails_and_names_the_task() -> None:
    base = _report(_many(4), baseline_reruns=[_rerun("0", 19)])
    cand = _report(_many(0), [_rerun("0", 4)])
    result = evaluate_tau_gate(base, cand)
    assert result.status == "fail" and not result.passed
    task = result.tasks[0]
    assert task.escalation == "confirmed"
    assert (task.escalation_successes, task.baseline_rerun_successes) == (4, 19)
    assert task.escalation_p is not None and task.escalation_p < 0.05
    assert task.escalation_posterior is not None and task.escalation_posterior > 0.95
    violation = next(v for v in result.violations if v.check == "task regression")
    assert "retail/0" in violation.detail and "confirmed regression" in violation.detail


def test_two_sided_rerun_that_matches_is_a_flake_and_passes() -> None:
    # The baseline task, re-run too, is no longer a perfect 4/4: 18/20 against 20/20 is noise.
    base = _report(_many(4), baseline_reruns=[_rerun("0", 20)])
    cand = _report(_many(0), [_rerun("0", 18)])
    result = evaluate_tau_gate(base, cand)
    assert result.status == "pass" and result.violations == [] and result.warnings == []
    task = result.tasks[0]
    assert (task.flagged, task.escalation) == (True, "reverted")
    assert task.escalation_p == pytest.approx(0.4872, abs=1e-3)
    assert "flake (re-runs did not confirm)" in format_tau_gate(result)
    assert result.recorded_trials == 120 + 40


def test_rerun_trials_are_pooled_with_the_first_sample_never_substituted() -> None:
    base = _report(_many(4), baseline_reruns=[_rerun("0", 20)])
    cand = _report(_many(0), [_rerun("0", 18)])
    result = evaluate_tau_gate(base, cand)
    task = result.tasks[0]
    # Candidate task 0: first sample 0/4 plus re-run 18/20 = 18/24. Baseline: 4/4 + 20/20 = 24/24.
    assert task.pooled_candidate_pass_k == pytest.approx(pass_hat_k(24, 18, 4))
    assert task.pooled_baseline_pass_k == pytest.approx(1.0)
    expected = (29 + pass_hat_k(24, 18, 4)) / 30
    assert result.aggregate_candidate_pass_4 == pytest.approx(expected)
    assert result.aggregate_baseline_pass_4 == pytest.approx(1.0)
    # The first-sample figures stay visible beside the pooled ones.
    assert (task.candidate_successes, task.candidate_trials) == (0, 4)


def test_a_reverted_flake_keeps_its_pooled_loss_but_one_task_cannot_fail_the_aggregate() -> None:
    # 0/4 pooled with 18/20 is 18/24: pass^4 0.29 on a task that had 1.0. That is one non-zero
    # paired delta of ten, which no sign-flip test can call significant.
    base = _report([_task(str(i), 4) for i in range(10)], baseline_reruns=[_rerun("0", 20)])
    cand = _report([_task("0", 0)] + [_task(str(i), 4) for i in range(1, 10)], [_rerun("0", 18)])
    result = evaluate_tau_gate(base, cand)
    assert result.tasks[0].escalation == "reverted"
    assert result.tasks[0].paired_delta_pass_4 == pytest.approx(pass_hat_k(24, 18, 4) - 1.0)
    assert result.status == "pass" and result.violations == []


def test_beta_posterior_is_seeded_and_orders_samples() -> None:
    assert prob_candidate_worse(4, 20, 19, 20) > 0.99
    assert prob_candidate_worse(18, 20, 20, 20) < 0.95
    assert prob_candidate_worse(18, 20, 20, 20) == prob_candidate_worse(18, 20, 20, 20)
    assert prob_candidate_worse(20, 20, 4, 20) < 0.01


def test_one_lost_trial_on_a_stable_task_is_not_flagged_at_four_trials() -> None:
    # 4/4 -> 3/4 has Fisher p = 1.0: four trials cannot tell it from chance, so it never
    # escalates. It still counts in the aggregate (pass^4 1.0 -> 0.9 is past the 0.05 floor).
    result = evaluate_tau_gate(_BASE, _ten([3] + [4] * 9))
    assert not any(t.flagged for t in result.tasks) and result.escalations_required == []
    assert result.status == "pass"  # one task of ten moved: nothing for a paired test to see


def test_two_lost_trials_on_a_stable_task_are_not_flagged_either() -> None:
    result = evaluate_tau_gate(_BASE, _ten([2] + [4] * 9))
    assert result.tasks[0].fisher_p == pytest.approx(0.428571, abs=1e-6)
    assert result.escalations_required == []


def test_flaky_baseline_task_is_never_escalated() -> None:
    base = _ten([2] + [4] * 9)
    assert base.tasks[0].flaky and not base.tasks[1].flaky
    # 2/4 -> 1/4 and even 2/4 -> 0/4 (p = 0.43): not flagged, so no escalation.
    for lost in (1, 0):
        result = evaluate_tau_gate(base, _ten([lost] + [4] * 9))
        assert not result.tasks[0].flagged
        assert result.tasks[0].stability == "flaky" and result.escalations_required == []


def test_a_flagged_flaky_task_is_reported_but_not_escalated() -> None:
    base = _report([_task("0", 20, trials=24), _task("1", 12, trials=24)])  # 12/24: flaky
    cand = _report([_task("0", 20, trials=24), _task("1", 3, trials=24)])
    result = evaluate_tau_gate(base, cand)
    task = result.tasks[1]
    assert (task.stability, task.flagged, task.escalation) == ("flaky", True, "none")
    assert "flagged, not escalated" in format_tau_gate(result)


def test_an_improvement_is_flagged_but_never_escalated() -> None:
    base = _report([_task("0", 0)] + [_task(str(i), 4) for i in range(1, 10)])
    result = evaluate_tau_gate(base, _BASE)
    assert result.tasks[0].flagged and result.tasks[0].escalation == "none"
    assert result.passed


# --- Paired aggregate test -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("deltas", "p"),
    [
        ([], 1.0),
        ([0.0, 0.0, 0.0], 1.0),
        ([-1.0] * 6, 2 / 64),
        ([-1.0] * 5, 2 / 32),
        ([-1.0, -1.0, -1.0, 1.0], 10 / 16),  # sums -4,-2,0,2,4 occur 1,4,6,4,1 times
        ([-1.0] * 6 + [0.0] * 4, 2 / 64),  # zeros change nothing
        ([-0.5, -0.25, 0.25], 6 / 8),  # sums 1,.5,.5,0,0,-.5,-.5,-1: six reach |0.5|
    ],
)
def test_paired_sign_flip_p_matches_hand_counts(deltas: list[float], p: float) -> None:
    assert paired_sign_flip_p(deltas) == pytest.approx(p)


def test_more_than_twenty_nonzero_deltas_use_a_seeded_fallback() -> None:
    deltas = [-1.0] * 25
    first = paired_sign_flip_p(deltas)
    assert first == paired_sign_flip_p(deltas) and first < 0.001
    assert paired_sign_flip_p([-1.0] * 12 + [1.0] * 13) > 0.5


def _paired(
    losers: int, *, base: tuple[int, int] = (8, 8), cand: tuple[int, int] = (3, 4), n: int = 10
) -> tuple[MetricsReport, MetricsReport]:
    """`n` tasks; the first `losers` go from `base` (successes, trials) to `cand`, the rest from
    8/8 to 4/4."""

    def side(moved: tuple[int, int], rest: tuple[int, int]) -> MetricsReport:
        return _report(
            [
                _task(
                    str(i),
                    (moved if i < losers else rest)[0],
                    trials=(moved if i < losers else rest)[1],
                )
                for i in range(n)
            ]
        )

    return side(base, (8, 8)), side(cand, (4, 4))


def test_six_tasks_losing_pass4_fail_the_primary_paired_test() -> None:
    result = evaluate_tau_gate(*_paired(6))
    primary, secondary = result.paired
    assert (primary.metric, primary.nonzero) == ("pass^4", 6)
    assert primary.p_value == pytest.approx(2 / 64)
    assert primary.mean_delta == pytest.approx(-0.6) and primary.significant
    assert secondary.significant  # 8/8 -> 3/4 also lost pass^1 on the same six tasks
    assert result.status == "fail"
    assert [v.check for v in result.violations] == ["pass^4 (paired)", "pass^1 (paired)"]
    assert all(t.paired_delta_pass_4 == -1.0 for t in result.tasks[:6])


def test_five_tasks_are_not_enough_the_smallest_p_is_two_over_two_to_the_five() -> None:
    result = evaluate_tau_gate(*_paired(5))
    assert [t.p_value for t in result.paired] == [pytest.approx(2 / 32)] * 2
    assert result.status == "pass" and not any(t.significant for t in result.paired)


def test_secondary_pass1_test_catches_what_pass4_cannot_see() -> None:
    # 1/8 -> 0/4 loses pass^1 but pass^4 is 0 on both sides, so every pass^4 delta is zero.
    result = evaluate_tau_gate(*_paired(6, base=(1, 8), cand=(0, 4)))
    primary, secondary = result.paired
    assert (primary.nonzero, primary.significant) == (0, False)
    assert (secondary.nonzero, secondary.significant) == (6, True)
    assert [v.check for v in result.violations] == ["pass^1 (paired)"]
    assert result.tasks[0].paired_delta_pass_1 == pytest.approx(-0.125)


def test_an_improvement_is_significant_but_never_a_paired_failure() -> None:
    result = evaluate_tau_gate(*_paired(6, base=(1, 8), cand=(4, 4)))
    assert result.paired[1].p_value < 0.05 and result.paired[1].mean_delta > 0
    assert not any(t.significant for t in result.paired)
    assert result.violations == []


def test_one_collapsing_task_is_the_per_task_tests_job_not_the_aggregates() -> None:
    result = evaluate_tau_gate(*_paired(1, cand=(0, 4)))
    assert [t.p_value for t in result.paired] == [1.0, 1.0]
    assert result.status == "warn" and result.escalations_required == ["retail/0"]


def test_every_stable_task_losing_one_trial_fails_with_no_forgiveness() -> None:
    result = evaluate_tau_gate(_BASE, _ten([3] * 10))
    assert [v.check for v in result.violations] == ["pass^4 (paired)", "pass^1 (paired)"]
    assert result.candidate.pass_4 == 0.0
    assert result.paired[0].p_value == pytest.approx(2 / 1024)


def test_paired_deltas_use_the_pooled_trials() -> None:
    base = _report(_many(4), baseline_reruns=[_rerun("0", 20)])
    cand = _report(_many(0), [_rerun("0", 18)])
    task = evaluate_tau_gate(base, cand).tasks[0]
    assert task.paired_delta_pass_4 == pytest.approx(pass_hat_k(24, 18, 4) - 1.0)
    assert task.paired_delta_pass_1 == pytest.approx(18 / 24 - 1.0)


# --- Cost ----------------------------------------------------------------------------------------


def test_agent_token_rise_over_limit_fails_and_under_passes() -> None:
    assert evaluate_tau_gate(_BASE, _ten([4] * 10, tokens=1200.0)).passed
    result = evaluate_tau_gate(_BASE, _ten([4] * 10, tokens=1300.0))
    assert [(v.check, v.delta) for v in result.violations] == [("agent tokens per task", "+30%")]
    assert result.escalations_required == []  # a cost-only regression escalates nothing


def test_cost_in_dollars_is_reported_alongside_tokens() -> None:
    cand = _report(
        [
            _task(str(i), 4).model_copy(update={"mean_agent_micro_dollars": 20_000})
            for i in range(10)
        ]
    )
    base = _report(
        [
            _task(str(i), 4).model_copy(update={"mean_agent_micro_dollars": 10_000})
            for i in range(10)
        ]
    )
    result = evaluate_tau_gate(base, cand)
    assert result.baseline.mean_agent_dollars_per_task == pytest.approx(0.01)
    assert result.candidate.mean_agent_dollars_per_task == pytest.approx(0.02)
    assert "+0.0100 $/task" in format_tau_gate(result)


# --- Baseline artifact and inputs ----------------------------------------------------------------


def test_stability_is_saved_in_the_baseline_artifact() -> None:
    saved = _ten([4, 2, 0]).model_dump(mode="json")
    assert [t["flaky"] for t in saved["tasks"]] == [False, True, False]
    assert MetricsReport.model_validate(saved).tasks[1].flaky


def test_missing_task_and_short_trials_fail_coverage() -> None:
    result = evaluate_tau_gate(_BASE, _ten([4] * 9))
    assert "coverage" in [v.check for v in result.violations]
    assert "missing retail/9" in result.violations[0].detail
    short = _report([_task(str(i), 3, trials=3) for i in range(10)])
    result = evaluate_tau_gate(_BASE, short)
    assert "fewer than 4 trials" in result.violations[0].detail


def test_candidate_config_compares_another_config_in_the_same_report() -> None:
    both = _report(
        [_task(str(i), 4) for i in range(10)]
        + [_task(str(i), 0, config="prompt_edit") for i in range(10)]
    )
    assert evaluate_tau_gate(both, both).passed
    result = evaluate_tau_gate(both, both, candidate_config="prompt_edit")
    assert not result.passed and result.candidate.config == "prompt_edit"


def test_unknown_config_and_ambiguous_model_are_input_errors() -> None:
    with pytest.raises(TauGateInputError, match="no tasks for config 'nope'"):
        evaluate_tau_gate(_BASE, _BASE, candidate_config="nope")
    mixed = _report([_task("0", 4, model="a"), _task("1", 4, model="b")])
    with pytest.raises(TauGateInputError, match="several agent models"):
        evaluate_tau_gate(mixed, mixed)


# --- CLI and action ------------------------------------------------------------------------------


def test_cli_skips_without_baseline_fails_on_regression_and_updates(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    runner = CliRunner()
    baseline = tmp_path / "tau.json"
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(_BASE.model_dump_json(), encoding="utf-8")
    bad.write_text(_ten([2] * 10).model_dump_json(), encoding="utf-8")

    def gate(*args: str) -> object:
        return runner.invoke(app, ["gate", "--baseline", str(baseline), *args])

    skipped = gate("--candidate", str(good))
    assert skipped.exit_code == 0 and "gate skipped" in skipped.output
    assert gate("--candidate", str(good), "--update").exit_code == 0
    assert gate("--candidate", str(good)).exit_code == 0
    failed = gate("--candidate", str(bad))
    assert failed.exit_code == 1 and "VIOLATION pass^4 (paired)" in failed.output


def test_cli_exits_zero_on_a_warning_and_prints_it(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    base, cand = tmp_path / "base.json", tmp_path / "cand.json"
    base.write_text(_report(_many(4)).model_dump_json(), encoding="utf-8")
    cand.write_text(_report(_many(0)).model_dump_json(), encoding="utf-8")
    result = CliRunner().invoke(app, ["gate", "--baseline", str(base), "--candidate", str(cand)])
    assert result.exit_code == 0
    assert "gate: WARN" in result.output and "WARNING escalation required" in result.output


def test_action_inputs_map_to_real_gate_flags() -> None:
    import re

    import yaml
    from typer.testing import CliRunner

    from tripwire.cli import app

    repo = Path(__file__).resolve().parents[2]
    action = yaml.safe_load((repo / "action" / "action.yml").read_text(encoding="utf-8"))
    script = action["runs"]["steps"][1]["run"]
    gate_args = script.split("tripwire gate", 1)[1]
    flags = set(re.findall(r"(--[a-z0-9-]+)", gate_args))
    help_text = CliRunner().invoke(app, ["gate", "--help"], terminal_width=200).output
    missing = sorted(f for f in flags if f not in help_text)
    assert not missing, f"action.yml uses flags tripwire gate lacks: {missing}"
    assert {f"--{name}" for name in action["inputs"]} <= flags | {"--baseline-config"}


def test_token_flag_changes_the_verdict_and_summary_is_written(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    base, cand = tmp_path / "base.json", tmp_path / "cand.json"
    base.write_text(_BASE.model_dump_json(), encoding="utf-8")
    cand.write_text(_ten([4] * 10, tokens=1300.0).model_dump_json(), encoding="utf-8")
    args = ["gate", "--baseline", str(base), "--candidate", str(cand)]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 1
    assert runner.invoke(app, [*args, "--max-token-rise", "0.5"]).exit_code == 0
    summary = tmp_path / "summary.md"
    runner.invoke(app, [*args, "--summary", str(summary)])
    assert "TripWire τ²-bench gate" in summary.read_text(encoding="utf-8")
