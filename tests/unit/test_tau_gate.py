"""The τ²-bench gate on hand-built metrics reports (SPEC-tau-gate.md § Testing strategy)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tripwire.metrics.passk import MetricsReport, TaskMetrics, pass_hat_k
from tripwire.report.tau_gate import (
    TauGateInputError,
    TauGateThresholds,
    evaluate_tau_gate,
    format_tau_gate,
    update_tau_baseline,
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


def _report(tasks: list[TaskMetrics]) -> MetricsReport:
    return MetricsReport(runs_dir="x", groups=[], tasks=tasks)


def _ten(successes: list[int], **kwargs: object) -> MetricsReport:
    return _report([_task(str(i), c, **kwargs) for i, c in enumerate(successes)])  # type: ignore[arg-type]


_BASE = _ten([4] * 10)


def test_identical_reports_pass() -> None:
    result = evaluate_tau_gate(_BASE, _BASE)
    assert result.passed and result.violations == [] and result.forgiven == []


def test_one_task_collapsing_is_exactly_the_limit_and_passes() -> None:
    result = evaluate_tau_gate(_BASE, _ten([0] + [4] * 9))
    assert result.passed
    assert result.candidate_pass_4_after_flake_rule == pytest.approx(0.9)


def test_two_tasks_collapsing_fails_with_baseline_current_and_delta() -> None:
    result = evaluate_tau_gate(_BASE, _ten([0, 0] + [4] * 8))
    assert not result.passed
    (violation,) = result.violations
    assert (violation.check, violation.baseline, violation.current, violation.delta) == (
        "pass^4",
        "1.000",
        "0.800",
        "-0.200",
    )
    assert "re-record" in violation.detail
    assert "FAIL" in format_tau_gate(result)


def test_one_lost_trial_is_forgiven_and_named() -> None:
    # 4/4 -> 3/4 costs that task its whole pass^4 (1 -> 0); forgiven, so nothing drops.
    result = evaluate_tau_gate(_BASE, _ten([3] + [4] * 9))
    assert result.passed
    assert [(f.task_id, f.baseline_successes, f.candidate_successes) for f in result.forgiven] == [
        ("0", 4, 3)
    ]
    assert "forgiven as flaky: retail/0 (4/4 -> 3/4)" in format_tau_gate(result)


def test_two_lost_trials_on_one_task_is_not_a_flake() -> None:
    result = evaluate_tau_gate(_BASE, _ten([2] + [4] * 9))
    assert result.forgiven == []


def test_only_max_flaky_tasks_are_forgiven_largest_impact_first() -> None:
    base = _ten([4, 2] + [4] * 8)
    # Task 0: 4 -> 3 loses pass^4 1.0. Task 1: 2 -> 1 loses pass^4 0 (both already 0).
    cand = _ten([3, 1] + [4] * 8)
    result = evaluate_tau_gate(base, cand)
    assert [f.task_id for f in result.forgiven] == ["0"]
    systematic = evaluate_tau_gate(_BASE, _ten([3] * 10))
    assert len(systematic.forgiven) == 1
    assert not systematic.passed  # 9 tasks still lost pass^4


def test_agent_token_rise_over_limit_fails_and_under_passes() -> None:
    assert evaluate_tau_gate(_BASE, _ten([4] * 10, tokens=1200.0)).passed
    result = evaluate_tau_gate(_BASE, _ten([4] * 10, tokens=1300.0))
    assert [(v.check, v.delta) for v in result.violations] == [("agent tokens per task", "+30%")]


def test_missing_task_and_short_trials_fail_coverage() -> None:
    result = evaluate_tau_gate(_BASE, _ten([4] * 9))
    assert [v.check for v in result.violations] == ["coverage"]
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


def test_thresholds_are_configurable() -> None:
    strict = TauGateThresholds(max_pass4_drop=0.0, max_flaky_tasks=0)
    assert not evaluate_tau_gate(_BASE, _ten([3] + [4] * 9), thresholds=strict).passed


def test_evaluating_never_writes_the_baseline_and_update_does(tmp_path: Path) -> None:
    path = tmp_path / "baselines" / "tau.json"
    evaluate_tau_gate(_BASE, _BASE)
    assert not path.exists()
    update_tau_baseline(_BASE, path)
    assert MetricsReport.model_validate_json(path.read_text(encoding="utf-8")) == _BASE


def test_cli_skips_without_baseline_fails_on_regression_and_updates(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    runner = CliRunner()
    baseline = tmp_path / "tau.json"
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(_BASE.model_dump_json(), encoding="utf-8")
    bad.write_text(_ten([0, 0] + [4] * 8).model_dump_json(), encoding="utf-8")

    def gate(*args: str) -> object:
        return runner.invoke(app, ["tau", "gate", "--baseline", str(baseline), *args])

    skipped = gate("--candidate", str(good))
    assert skipped.exit_code == 0 and "gate skipped" in skipped.output
    assert gate("--candidate", str(good), "--update").exit_code == 0
    assert gate("--candidate", str(good)).exit_code == 0
    failed = gate("--candidate", str(bad))
    assert failed.exit_code == 1 and "VIOLATION pass^4" in failed.output


def test_action_inputs_map_to_real_gate_flags() -> None:
    import re

    import yaml
    from typer.testing import CliRunner

    from tripwire.cli import app

    repo = Path(__file__).resolve().parents[2]
    action = yaml.safe_load((repo / "action" / "action.yml").read_text(encoding="utf-8"))
    script = action["runs"]["steps"][1]["run"]
    gate_args = script.split("tripwire tau gate", 1)[1]
    flags = set(re.findall(r"(--[a-z0-9-]+)", gate_args))
    help_text = CliRunner().invoke(app, ["tau", "gate", "--help"], terminal_width=200).output
    missing = sorted(f for f in flags if f not in help_text)
    assert not missing, f"action.yml uses flags tripwire tau gate lacks: {missing}"
    assert {f"--{name}" for name in action["inputs"]} <= flags | {"--baseline-config"}


def test_threshold_flags_change_the_verdict(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    base, cand = tmp_path / "base.json", tmp_path / "cand.json"
    base.write_text(_BASE.model_dump_json(), encoding="utf-8")
    cand.write_text(_ten([0, 0] + [4] * 8).model_dump_json(), encoding="utf-8")
    args = ["tau", "gate", "--baseline", str(base), "--candidate", str(cand)]
    runner = CliRunner()
    assert runner.invoke(app, args).exit_code == 1
    assert runner.invoke(app, [*args, "--max-pass4-drop", "0.2"]).exit_code == 0
    summary = tmp_path / "summary.md"
    runner.invoke(app, [*args, "--summary", str(summary)])
    assert "TripWire τ²-bench gate" in summary.read_text(encoding="utf-8")
