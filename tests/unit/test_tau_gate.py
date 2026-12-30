"""The τ²-bench gate on hand-built trial matrices. Every random draw is seeded in the gate."""

from __future__ import annotations

import random
from math import comb
from pathlib import Path

import pytest

from tripwire.metrics.passk import EscalationMetrics, MetricsReport, TaskMetrics, pass_hat_k
from tripwire.report.tau_gate import (
    TauGateInputError,
    evaluate_tau_gate,
    fisher_two_sided,
    format_tau_gate,
    permute_task_counts,
    prob_candidate_worse,
    stratified_permutation_p,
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
    """`n` tasks. Task 0 has `first` successes of 4. Tasks 1-9 are flaky (2 of 4) and identical
    on both sides: they cannot move, but they can vary under permutation, so they dilute one
    collapsed task the way a real suite's flaky tasks do. The rest have `rest` of 4."""
    return [
        _task(str(i), first if i == 0 else 2 if i < 10 else rest, **kwargs)  # type: ignore[arg-type]
        for i in range(n)
    ]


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
    assert [(t.metric, t.p_value, t.significant) for t in result.permutation_tests] == [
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
    expected = (20 + pass_hat_k(24, 18, 4)) / 30  # tasks 10-29 pass^4 = 1, tasks 1-9 = 0
    assert result.aggregate_candidate_pass_4 == pytest.approx(expected)
    assert result.aggregate_baseline_pass_4 == pytest.approx(21 / 30)
    # The first-sample figures stay visible beside the pooled ones.
    assert (task.candidate_successes, task.candidate_trials) == (0, 4)


def test_a_reverted_flake_keeps_its_pooled_loss_but_diluted_it_does_not_fail_the_aggregate() -> (
    None
):
    # 0/4 pooled with 18/20 is 18/24: pass^4 0.29 on a task that had 1.0. Among nine flaky tasks
    # that can swing either way under permutation, one such task is not significant.
    base = _report(_many(4), baseline_reruns=[_rerun("0", 20)])
    cand = _report(_many(0), [_rerun("0", 18)])
    result = evaluate_tau_gate(base, cand)
    assert result.tasks[0].escalation == "reverted"
    assert result.tasks[0].pooled_delta_pass_4 == pytest.approx(pass_hat_k(24, 18, 4) - 1.0)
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
    assert result.status == "pass"  # one task of ten moved: nothing for a permutation test to see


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


# --- Stratified permutation test (ADR-0007) ------------------------------------------------------


def _hypergeometric_oracle(counts: list[tuple[int, int, int, int]], metric: str) -> float:
    """Exact two-sided p by enumerating every per-task candidate-success count. Independent of
    the Monte Carlo code: a different algorithm for the same definition."""
    k = 4 if metric == "pass^4" else 1

    def f(c: int, n: int) -> float:
        return pass_hat_k(n, c, k)

    dists = []
    for bs, bn, cs, cn in counts:
        s, total = bs + cs, bn + cn
        support = range(max(0, s - bn), min(cn, s) + 1)
        denom = comb(total, cn)
        dists.append(
            [
                (f(c, cn) - f(s - c, bn), comb(s, c) * comb(total - s, cn - c) / denom)
                for c in support
            ]
        )
    observed = sum(f(cs, cn) - f(bs, bn) for bs, bn, cs, cn in counts)
    sums = {0.0: 1.0}
    for dist in dists:
        step: dict[float, float] = {}
        for total, prob in sums.items():
            for delta, q in dist:
                key = round(total + delta, 9)
                step[key] = step.get(key, 0.0) + prob * q
        sums = step
    lower = sum(q for t, q in sums.items() if t <= observed + 1e-9)
    upper = sum(q for t, q in sums.items() if t >= observed - 1e-9)
    return min(1.0, 2 * min(lower, upper))


def test_permutation_keeps_each_tasks_counts_and_successes() -> None:
    counts = [(8, 8, 4, 4), (6, 8, 3, 4), (0, 8, 0, 4), (1, 8, 0, 12), (5, 8, 2, 4)]
    rng = random.Random(7)
    seen_candidate_successes: list[list[int]] = [[] for _ in counts]
    for _ in range(2000):
        permuted = permute_task_counts(counts, rng)
        for i, ((bs, bn, cs, cn), c) in enumerate(zip(counts, permuted, strict=True)):
            successes = bs + cs
            assert 0 <= c <= cn and 0 <= successes - c <= bn  # both sides keep their trial counts
            seen_candidate_successes[i].append(c)
    for (bs, bn, cs, cn), seen in zip(counts, seen_candidate_successes, strict=True):
        # The candidate's share of the pooled successes is hypergeometric: mean cn * s / (bn + cn).
        expected = cn * (bs + cs) / (bn + cn)
        assert sum(seen) / len(seen) == pytest.approx(expected, abs=0.08)
    assert set(seen_candidate_successes[2]) == {0}  # a task that never passed cannot change
    assert set(seen_candidate_successes[0]) == {4}  # every trial passed: nothing to permute


def test_permutation_p_is_seeded_and_reproducible() -> None:
    counts = [(6, 8, 3, 4), (5, 8, 2, 4), (7, 8, 2, 4)]
    first = stratified_permutation_p(counts, "pass^4")
    assert first == stratified_permutation_p(counts, "pass^4")
    assert first == stratified_permutation_p(counts, "pass^4", seed=20261227)
    assert stratified_permutation_p(counts, "pass^4", seed=1) != first  # the seed matters


@pytest.mark.parametrize("metric", ["pass^4", "pass^1"])
def test_permutation_p_matches_the_exact_enumeration(metric: str) -> None:
    counts = [(6, 8, 1, 4), (7, 8, 2, 4), (8, 8, 3, 4), (4, 8, 0, 4)]
    exact = _hypergeometric_oracle(counts, metric)
    got = stratified_permutation_p(counts, metric, permutations=40_000)  # type: ignore[arg-type]
    assert got == pytest.approx(exact, abs=0.012)


def test_one_task_known_value() -> None:
    # 8/8 against 0/4: pooled 8 successes in 12 trials; the candidate gets none with probability
    # C(4,4)/C(12,4) = 1/495, so the two-sided p is 2/495.
    assert stratified_permutation_p([(8, 8, 0, 4)], "pass^4", permutations=50_000) == pytest.approx(
        2 / 495, abs=0.003
    )


def test_identical_candidates_are_rarely_flagged_where_the_sign_flip_failed() -> None:
    """The ADR-0007 calibration case: 20 tasks at the recorded baseline rates, 4 candidate trials,
    candidate drawn at the baseline rates. The sign-flip test failed 31% of these."""
    rng = random.Random(11)
    baseline = [8, 0, 8, 6, 1, 8, 8, 5, 8, 8] * 2
    failures = 0
    for _ in range(150):
        counts = [(b, 8, sum(rng.random() < b / 8 for _ in range(4)), 4) for b in baseline]
        failures += any(_worse(counts, metric) for metric in ("pass^4", "pass^1"))
    assert failures / 150 < 0.12


def _worse(counts: list[tuple[int, int, int, int]], metric: str) -> bool:
    k = 4 if metric == "pass^4" else 1
    mean = sum(pass_hat_k(cn, cs, k) - pass_hat_k(bn, bs, k) for bs, bn, cs, cn in counts)
    return mean < 0 and stratified_permutation_p(counts, metric, permutations=400) < 0.05  # type: ignore[arg-type]


def _loser_suite(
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


def test_every_stable_task_losing_one_trial_fails_with_no_forgiveness() -> None:
    result = evaluate_tau_gate(_BASE, _ten([3] * 10))
    assert [v.check for v in result.violations] == ["pass^4 (permutation)", "pass^1 (permutation)"]
    assert result.candidate.pass_4 == 0.0
    assert result.permutation_tests[0].p_value < 0.01


def test_six_stable_tasks_each_losing_a_trial_fail_the_primary_test() -> None:
    result = evaluate_tau_gate(*_loser_suite(6))
    primary = result.permutation_tests[0]
    assert (primary.metric, primary.nonzero, primary.significant) == ("pass^4", 6, True)
    assert primary.mean_delta == pytest.approx(-0.6)
    assert result.status == "fail"
    assert all(t.pooled_delta_pass_4 == -1.0 for t in result.tasks[:6])


def test_rare_successes_lost_are_not_significant_where_the_sign_flip_said_they_were() -> None:
    # Six tasks at 1/8 now 0/4. A sign-flip over the six equal -0.125 deltas gave p = 0.031; the
    # permutation knows a lone success is lost 2 times in 3 by chance, and gives about 0.18.
    result = evaluate_tau_gate(*_loser_suite(6, base=(1, 8), cand=(0, 4)))
    secondary = result.permutation_tests[1]
    assert secondary.metric == "pass^1" and secondary.nonzero == 6
    assert secondary.p_value > 0.1 and not secondary.significant
    assert result.violations == []


def test_an_improvement_is_significant_but_never_a_permutation_failure() -> None:
    result = evaluate_tau_gate(*_loser_suite(6, base=(1, 8), cand=(4, 4)))
    assert result.permutation_tests[1].p_value < 0.05 and result.permutation_tests[1].mean_delta > 0
    assert not any(t.significant for t in result.permutation_tests)
    assert result.violations == []


def test_a_lone_collapsing_stable_task_fails_the_aggregate_as_well_as_its_own_test() -> None:
    # Every other task is constant, so the stratified permutation reduces to this one task's exact
    # test (8/8 against 0/4: p = 2/495). The aggregate fails; the task is still flagged.
    result = evaluate_tau_gate(*_loser_suite(1, cand=(0, 4)))
    assert result.permutation_tests[0].significant and result.status == "fail"
    assert result.escalations_required == ["retail/0"]


def test_pooled_deltas_use_the_pooled_trials() -> None:
    base = _report(_many(4), baseline_reruns=[_rerun("0", 20)])
    cand = _report(_many(0), [_rerun("0", 18)])
    task = evaluate_tau_gate(base, cand).tasks[0]
    assert task.pooled_delta_pass_4 == pytest.approx(pass_hat_k(24, 18, 4) - 1.0)
    assert task.pooled_delta_pass_1 == pytest.approx(18 / 24 - 1.0)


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
    assert failed.exit_code == 1 and "VIOLATION pass^4 (permutation)" in failed.output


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
