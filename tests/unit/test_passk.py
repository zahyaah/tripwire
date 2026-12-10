"""pass^k metrics over hand-built τ²-bench traces (SPEC-passk-metrics.md)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tripwire.core.ids import new_span_id
from tripwire.core.records import ModelCallSpan, RunRecord, TokenUsage
from tripwire.core.store import TraceWriter
from tripwire.metrics.passk import (
    MetricsInputError,
    build_report,
    pass_hat_k,
    render_table,
)

_T0 = datetime(2026, 12, 8, tzinfo=UTC)


def _call(
    run_id: str, *, role: str = "agent", tokens: int = 100, latency_ms: int = 1000
) -> ModelCallSpan:
    return ModelCallSpan(
        span_id=new_span_id(),
        parent_span_id=None,
        run_id=run_id,
        step_index=0,
        started_at=_T0,
        latency_ms=latency_ms,
        role=role,  # type: ignore[arg-type]
        model="user-model" if role == "user_sim" else "agent-model",
        stop_reason="stop",
        usage=TokenUsage(prompt_tokens=tokens, completion_tokens=0),
        micro_dollars=0,
        cassette_key="k",
        cassette_hit=True,
    )


def _episode(
    runs: Path,
    *,
    task_id: str,
    trial: int,
    reward: float | None,
    domain: str = "retail",
    config: str = "baseline",
    model: str = "agent-model",
    calls: list[tuple[str, int, int]] | None = None,
    benchmark: str | None = "tau2",
) -> None:
    run_id = f"{config}-{model}-{domain}-{task_id}-{trial}".replace("/", "_")
    path = runs / config / domain / task_id / f"trial-{trial}" / run_id / "trace.jsonl"
    run = RunRecord(
        run_id=run_id,
        agent_name="tau",
        model=model,
        prompt_hash="h",
        harness_version="0",
        llm_mode="replay",
        started_at=_T0,
        outcome="completed" if reward is not None else "error",
        benchmark=benchmark,  # type: ignore[arg-type]
        config=config,
        domain=domain,
        task_id=task_id,
        trial=trial,
        reward=reward,
    )
    with TraceWriter(path) as writer:
        writer.write_run(run)
        for role, tokens, latency in calls or [("agent", 100, 1000)]:
            writer.append(_call(run_id, role=role, tokens=tokens, latency_ms=latency))


# --- estimator ---------------------------------------------------------------------------------


def test_pass_hat_k_matches_hand_computed_values_for_three_of_four() -> None:
    assert [pass_hat_k(4, 3, k) for k in (1, 2, 3, 4)] == [0.75, 0.5, 0.25, 0.0]


def test_pass_hat_k_is_one_when_every_trial_succeeds_and_zero_when_none_do() -> None:
    assert [pass_hat_k(4, 4, k) for k in (1, 2, 3, 4)] == [1.0, 1.0, 1.0, 1.0]
    assert [pass_hat_k(4, 0, k) for k in (1, 2, 3, 4)] == [0.0, 0.0, 0.0, 0.0]


def test_pass_hat_k_rejects_k_above_n() -> None:
    with pytest.raises(ValueError):
        pass_hat_k(2, 2, 3)


# --- success and grouping ----------------------------------------------------------------------


def test_none_reward_counts_as_a_failed_trial_not_a_missing_one(tmp_path: Path) -> None:
    for trial, reward in enumerate([1.0, 1.0, 1.0, None], start=1):
        _episode(tmp_path, task_id="1", trial=trial, reward=reward)
    (task,) = build_report(tmp_path).tasks
    assert (task.trials, task.successes) == (4, 3)
    assert task.pass_k == {1: 0.75, 2: 0.5, 3: 0.25, 4: 0.0}


def test_reward_below_one_is_a_failure(tmp_path: Path) -> None:
    _episode(tmp_path, task_id="1", trial=1, reward=0.5)
    (task,) = build_report(tmp_path).tasks
    assert task.successes == 0


def test_task_with_fewer_trials_than_k_is_left_out_of_that_average(tmp_path: Path) -> None:
    for trial in (1, 2, 3, 4):
        _episode(tmp_path, task_id="1", trial=trial, reward=1.0)
    for trial in (1, 2):
        _episode(tmp_path, task_id="2", trial=trial, reward=0.0)
    retail = next(g for g in build_report(tmp_path).groups if g.domain == "retail")
    assert retail.pass_k == {1: 0.5, 2: 0.5, 3: 1.0, 4: 1.0}
    assert retail.pass_k_tasks == {1: 2, 2: 2, 3: 1, 4: 1}


def test_pass_k_is_none_when_no_task_has_enough_trials(tmp_path: Path) -> None:
    _episode(tmp_path, task_id="1", trial=1, reward=1.0)
    retail = next(g for g in build_report(tmp_path).groups if g.domain == "retail")
    assert retail.pass_k == {1: 1.0, 2: None, 3: None, 4: None}
    assert retail.pass_k_tasks == {1: 1, 2: 0, 3: 0, 4: 0}


def test_groups_split_by_config_model_and_domain_with_an_all_row(tmp_path: Path) -> None:
    _episode(tmp_path, task_id="1", trial=1, reward=1.0, domain="retail")
    _episode(tmp_path, task_id="2", trial=1, reward=1.0, domain="retail")
    _episode(tmp_path, task_id="3", trial=1, reward=0.0, domain="airline")
    _episode(tmp_path, task_id="1", trial=1, reward=0.0, config="model_swap", model="other")
    rows = {(g.config, g.agent_model, g.domain): g for g in build_report(tmp_path).groups}
    assert set(rows) == {
        ("baseline", "agent-model", "airline"),
        ("baseline", "agent-model", "retail"),
        ("baseline", "agent-model", "all"),
        ("model_swap", "other", "retail"),
        ("model_swap", "other", "all"),
    }
    # "all" is a mean over the 3 tasks, not the mean of the two domain means (0.5).
    assert rows[("baseline", "agent-model", "all")].pass_k[1] == pytest.approx(2 / 3)
    assert rows[("baseline", "agent-model", "all")].tasks == 3


# --- tokens and latency ------------------------------------------------------------------------


def test_agent_tokens_exclude_simulated_user_calls(tmp_path: Path) -> None:
    calls = [("agent", 100, 10), ("user_sim", 5000, 10), ("agent", 300, 10)]
    _episode(tmp_path, task_id="1", trial=1, reward=1.0, calls=calls)
    _episode(tmp_path, task_id="1", trial=2, reward=1.0, calls=[("agent", 200, 10)])
    report = build_report(tmp_path)
    (task,) = report.tasks
    assert task.mean_agent_tokens == 300  # (400 + 200) / 2
    retail = next(g for g in report.groups if g.domain == "retail")
    assert retail.mean_agent_tokens_per_task == 300
    assert retail.agent_calls == 3


def test_p95_latency_pools_agent_calls_only(tmp_path: Path) -> None:
    calls = [("agent", 1, ms) for ms in range(100, 2100, 100)]  # 20 agent calls, 100..2000 ms
    calls.append(("user_sim", 1, 99_999))
    _episode(tmp_path, task_id="1", trial=1, reward=1.0, calls=calls)
    retail = next(g for g in build_report(tmp_path).groups if g.domain == "retail")
    assert retail.p95_agent_call_latency_ms == 1900  # nearest rank: ceil(0.95 * 20) = 19th


# --- input errors and determinism --------------------------------------------------------------


def test_non_tau_trace_is_an_error(tmp_path: Path) -> None:
    _episode(tmp_path, task_id="1", trial=1, reward=1.0, benchmark=None)
    with pytest.raises(MetricsInputError, match="not a τ²-bench trace"):
        build_report(tmp_path)


def test_duplicate_trial_is_an_error(tmp_path: Path) -> None:
    _episode(tmp_path, task_id="1", trial=1, reward=1.0)
    _episode(tmp_path / "copy", task_id="1", trial=1, reward=1.0)
    with pytest.raises(MetricsInputError, match="duplicate"):
        build_report(tmp_path)


def test_empty_runs_directory_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(MetricsInputError, match=r"no trace\.jsonl"):
        build_report(tmp_path)


def test_report_is_deterministic_and_tasks_sort_numerically(tmp_path: Path) -> None:
    for task_id in ("10", "9", "2"):
        _episode(tmp_path, task_id=task_id, trial=1, reward=1.0)
    first = build_report(tmp_path)
    assert [t.task_id for t in first.tasks] == ["2", "9", "10"]
    assert first.model_dump_json() == build_report(tmp_path).model_dump_json()


def test_table_shows_task_count_when_pass_k_covers_fewer_tasks(tmp_path: Path) -> None:
    for trial in (1, 2, 3, 4):
        _episode(tmp_path, task_id="1", trial=trial, reward=1.0)
    _episode(tmp_path, task_id="2", trial=1, reward=0.0)
    text = render_table(build_report(tmp_path))
    assert "1.000 (1/2)" in text  # pass^4 over 1 of the row's 2 tasks
    assert json.loads(build_report(tmp_path).model_dump_json())["groups"]


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_prints_the_table_and_writes_json(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    runs = tmp_path / "runs"
    for trial in (1, 2):
        _episode(runs, task_id="1", trial=trial, reward=1.0)
    out = tmp_path / "metrics.json"
    result = CliRunner().invoke(app, ["tau", "metrics", "--runs", str(runs), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "pass^1" in result.output
    assert json.loads(out.read_text(encoding="utf-8"))["groups"][0]["pass_k"]["2"] == 1.0


def test_cli_fails_clearly_on_an_empty_runs_directory(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from tripwire.cli import app

    result = CliRunner().invoke(
        app, ["tau", "metrics", "--runs", str(tmp_path), "--out", str(tmp_path / "m.json")]
    )
    assert result.exit_code == 1
    assert "no trace.jsonl" in result.output
    assert not (tmp_path / "m.json").exists()
