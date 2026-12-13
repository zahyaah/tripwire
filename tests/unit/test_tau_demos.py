"""Injected-regression demos and the clean-run check (SPEC-regression-demos.md § Testing)."""

from __future__ import annotations

from pathlib import Path

from tau_fakes import record_fake_episode

from tripwire.metrics.passk import Episode
from tripwire.report.tau_demos import (
    estimate_false_failures,
    load_trials,
    render_demos,
    run_demos,
)


def _trials(
    config: str,
    trials: range,
    *,
    success: bool = True,
    tasks: int = 10,
    model: str = "agent",
    tokens: int = 1000,
) -> list[Episode]:
    return [
        Episode(
            config=config,
            agent_model=model,
            domain="retail",
            task_id=str(t),
            trial=n,
            success=success,
            agent_tokens=tokens,
        )
        for t in range(tasks)
        for n in trials
    ]


_BASE = _trials("baseline", range(1, 5))


def test_collapsing_config_is_caught_and_equal_config_is_not() -> None:
    report = run_demos(
        _BASE
        + _trials("prompt_edit", range(1, 5), success=False)
        + _trials("tool_desc_removed", range(1, 5))
    )
    by_config = {r.config: r for r in report.injected}
    assert by_config["prompt_edit"].caught is True
    assert by_config["tool_desc_removed"].caught is False
    assert by_config["model_swap"].recorded is False and by_config["model_swap"].caught is None


def test_model_swap_compares_against_another_model() -> None:
    report = run_demos(_BASE + _trials("model_swap", range(1, 5), model="gemini", tokens=2000))
    swap = next(r for r in report.injected if r.config == "model_swap")
    assert swap.caught is True  # tokens per task doubled
    assert [v.check for v in swap.gate.violations] == ["agent tokens per task"]  # type: ignore[union-attr]


def test_clean_run_passes_when_trials_match_and_fails_when_they_collapse() -> None:
    assert run_demos(_BASE + _trials("baseline", range(5, 9))).clean_run.passed  # type: ignore[union-attr]
    collapsed = run_demos(_BASE + _trials("baseline", range(5, 9), success=False))
    assert not collapsed.clean_run.passed  # type: ignore[union-attr]
    assert run_demos(_BASE).clean_run is None


def test_estimate_needs_eight_trials_is_zero_when_all_pass_and_is_deterministic() -> None:
    assert estimate_false_failures(_BASE) is None
    eight = _BASE + _trials("baseline", range(5, 9))
    estimate = estimate_false_failures(eight, splits=50)
    assert estimate is not None and estimate.failures == 0
    # Tasks 0-4 each fail one trial in 8. With k of those failures on the candidate side, the
    # candidate loses k tasks' pass^4 and the baseline side loses 5 - k; after forgiving one
    # flaky task the drop is (2k - 6) / 10, which exceeds 0.10 only for k >= 4:
    # P = (5 + 1) / 32 ~ 0.19.
    mixed = [
        t.model_copy(update={"success": not (t.trial == 8 and int(t.task_id) < 5)}) for t in eight
    ]
    first = estimate_false_failures(mixed, splits=200, seed=3)
    assert first == estimate_false_failures(mixed, splits=200, seed=3)
    assert first is not None and 0.1 < first.rate < 0.3


def test_report_lists_every_row_and_labels_the_estimate() -> None:
    text = render_demos(
        run_demos(
            _BASE
            + _trials("baseline", range(5, 9))
            + _trials("prompt_edit", range(1, 5), success=False)
        )
    )
    assert "| prompt_edit |" in text and "| yes |" in text
    assert "| model_swap |" in text and "not recorded" in text
    assert "passed (no false failure)" in text
    assert "**Estimate:**" in text and "an estimate" in text


def test_load_trials_reads_recorded_traces(tmp_path: Path) -> None:
    record_fake_episode(tmp_path, run_id="r1", task_id="0", trial=1)
    (trial,) = load_trials(tmp_path / "runs")
    assert (trial.config, trial.task_id, trial.trial, trial.success) == ("baseline", "0", 1, True)
    assert trial.agent_tokens == 75
