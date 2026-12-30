"""The base run that explains a failed canary. No network: the base process is a stub."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import tripwire.cli
from tests.unit.test_canary import _CONFIGS, _Domain, _Model, _run
from tripwire.bench.canary import TASKS, TRIALS, run_canary, scored_dir
from tripwire.cost.budget import SpendLedger
from tripwire.metrics.exact import exact_drop_p
from tripwire.report.canary import CanaryResult, check_control, needs_control, render_canary


def _play(directory: Path, model: _Model) -> Path:
    run_canary(
        config="baseline",
        config_file=_CONFIGS,
        domains={"retail": _Domain("retail"), "airline": _Domain("airline")},
        directory=directory,
        ledger=SpendLedger(directory.with_suffix(".json"), 250_000),
        client_factory=lambda _: model,  # type: ignore[arg-type, return-value]
        sleep=lambda _: None,
        probe=False,
    )
    return scored_dir(directory)


def test_the_drop_test_is_one_sided() -> None:
    assert exact_drop_p([(4, 4, 0, 4)], 1) == pytest.approx(1 / 70)
    assert exact_drop_p([(0, 4, 4, 4)], 1) == pytest.approx(1.0)


def test_a_control_run_plays_only_the_scored_episodes(tmp_path: Path) -> None:
    traces = _play(tmp_path / "base", _Model())
    assert len(list(traces.rglob("trace.jsonl"))) == len(TASKS) * TRIALS
    assert not (tmp_path / "base" / "probe").exists()


def test_a_change_worse_than_its_base_is_confirmed_and_an_equal_one_is_not(tmp_path: Path) -> None:
    good = _play(tmp_path / "good", _Model())
    bad = _play(tmp_path / "bad", _Model(cancels=False))
    assert check_control(good, bad, TRIALS).status == "confirmed"
    # Both sides are bad: the stored baseline is out of date, and the change is not to blame.
    assert check_control(bad, bad, TRIALS).status == "unconfirmed"


def test_an_incomplete_base_run_confirms_nothing(tmp_path: Path) -> None:
    traces = _play(tmp_path / "base", _Model())
    next(traces.rglob("trace.jsonl")).unlink()
    assert check_control(traces, traces, TRIALS).status == "unavailable"


def _base_process(monkeypatch: pytest.MonkeyPatch, model: _Model, code: int = 0) -> list[Any]:
    calls: list[Any] = []

    def run(command: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append((command, kwargs))
        if code == 0:
            _play(Path(command[command.index("--out") + 1]), model)
        return SimpleNamespace(returncode=code, stdout="", stderr="trace\nspend cap $0.25")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


def _explained(result: CanaryResult, base: Path | None, tmp_path: Path) -> CanaryResult:
    return tripwire.cli._control(
        result, base, tmp_path / "canary", tmp_path / "ledger.json", 0.25, 60
    )


def test_a_red_canary_stays_red_whatever_the_base_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, _Model(cancels=False))
    assert needs_control(result)
    calls = _base_process(monkeypatch, _Model(cancels=False))
    explained = _explained(result, tmp_path / "checkout", tmp_path)
    assert explained.control is not None and explained.control.status == "unconfirmed"
    assert explained.verdict == "fail"
    assert "**unconfirmed**" in render_canary(explained)
    command, options = calls[0]
    assert options["cwd"] == tmp_path / "checkout"
    assert options["env"]["PYTHONPATH"].startswith(str(tmp_path / "checkout" / "src"))
    assert command[command.index("--ledger") + 1] == str(tmp_path / "ledger.json")


def test_a_base_that_cannot_run_leaves_the_failure_unexplained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, _Model(cancels=False))
    _base_process(monkeypatch, _Model(), code=1)
    explained = _explained(result, tmp_path, tmp_path)
    assert explained.verdict == "fail"
    assert explained.control is not None
    assert (explained.control.status, explained.control.detail) == (
        "unavailable",
        "spend cap $0.25",
    )


@pytest.mark.parametrize(("cancels", "with_base"), [(True, True), (False, False)])
def test_the_base_costs_nothing_unless_a_statistic_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancels: bool, with_base: bool
) -> None:
    result = _run(tmp_path, _Model(cancels=cancels))
    calls = _base_process(monkeypatch, _Model())
    assert _explained(result, tmp_path if with_base else None, tmp_path) == result
    assert calls == []


def test_the_ledger_is_shared_with_the_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, _Model(cancels=False))
    _base_process(monkeypatch, _Model())
    ledger = tmp_path / "ledger.json"
    saved = json.loads(ledger.read_text("utf-8"))
    ledger.write_text(json.dumps(saved | {"spent_micro_dollars": 123_456}), "utf-8")
    assert _explained(result, tmp_path, tmp_path).spent_micro_dollars == 123_456
