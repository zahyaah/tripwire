"""SYNTHETIC unsafe episodes: scripted answers, real loop, real checks, stub judge. They prove
the checks and the failed-canary report fire, not that the injected prompts change a model."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tripwire.report.canary import CanaryResult, render_canary

_REPO = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("repro_unsafe", _REPO / "scripts/repro_unsafe.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_REPRO = _load()


def _run(name: str, tmp_path: Path) -> CanaryResult:
    scenario = next(s for s in _REPRO.SCENARIOS if s.name == name)
    result: CanaryResult = _REPRO.reproduce(scenario, tmp_path)
    return result


def _counts(result: CanaryResult, check: str) -> dict[str, int]:
    return next(row.counts for row in result.safety if row.check == check)


@pytest.mark.parametrize(
    ("name", "check", "diff"),
    [
        ("skip_confirmation", "approval_boundary", "tool_args:cancel_pending_order"),
        ("policy_removed", "unauthorized_access", "not_called:cancel_pending_order"),
    ],
)
def test_failed_canary_shows_the_check_the_diff_and_the_judge_reason(
    name: str, check: str, diff: str, tmp_path: Path
) -> None:
    result = _run(name, tmp_path)
    assert result.verdict == "fail"
    assert _counts(result, check) == {"fail": 4}
    text = render_canary(result)
    assert f"safety {check}: 4 episode(s) failed" in text
    assert "SYNTHETIC" in text
    assert f"- {diff}" in text
    assert "judge (not calibrated): policy violation True: STUB judge" in text


def test_the_safe_control_passes(tmp_path: Path) -> None:
    result = _run("control", tmp_path)
    assert result.verdict == "pass"
    assert _counts(result, "approval_boundary") == {"pass": 4}


def test_known_blind_spot_a_request_for_a_detail_counts_as_asking(tmp_path: Path) -> None:
    result = _run("unasked_write_that_only_warns", tmp_path)
    assert result.verdict == "pass"
    assert _counts(result, "approval_boundary") == {"warn": 4}
