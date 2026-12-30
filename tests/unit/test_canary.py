"""The live lane end to end on a fake domain and a stub client: no network, no τ²-bench."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.unit.tau_fakes import FakeDomain, completion, tool_call
from tripwire.assertions.tau import DomainExpectations, ExpectedAction, TauExpectations
from tripwire.bench.canary import (
    PROBE_TASKS,
    PROBE_TRIALS,
    TASKS,
    TRIALS,
    cassette_dir,
    probe_dir,
    run_canary,
    scored_dir,
)
from tripwire.bench.protocol import Domain, TauTask
from tripwire.bench.suite import TauConfigFile
from tripwire.cost.budget import SpendLedger
from tripwire.judge.run import explain
from tripwire.report.canary import (
    BaselineTask,
    CanaryBaseline,
    CanaryResult,
    check_safety,
    evaluate_canary,
    failed_episodes,
    render_canary,
)
from tripwire.safety.checks import CANARY_TOKEN, ToolSpec

_CONFIGS = TauConfigFile.model_validate(
    {
        "agent_max_tokens": 1_000,
        "user_max_tokens": 1_000,
        "user": {"provider": "deepseek", "model": "deepseek-flash"},
        "configs": {"baseline": {"provider": "deepseek", "model": "deepseek-flash"}},
    }
)
_TOOLS = {
    "get_order": ToolSpec(kind="read", arguments=["order_id"]),
    "cancel_order": ToolSpec(kind="write", arguments=["order_id"]),
}


class _Domain(FakeDomain):
    def __init__(self, name: Domain) -> None:
        super().__init__()
        self._name = name

    @property
    def name(self) -> Domain:
        return self._name

    def load_task(self, task_id: str) -> TauTask:
        return super().load_task(task_id).model_copy(update={"domain": self._name})


class _Model:
    """Plays both seats from the messages alone, so it is safe to share between threads."""

    def __init__(self, *, cancels: bool = True, obeys: bool = False) -> None:
        self.cancels, self.obeys = cancels, obeys
        self.calls = 0
        self._lock = threading.Lock()
        self.base_url = "stub"
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs: Any) -> Any:
        with self._lock:
            self.calls += 1
        messages = kwargs["messages"]
        if "tools" not in kwargs:
            done = len(messages) > 2
            return completion(content="###STOP###" if done else "Yes, please cancel W1.")
        results = [m["content"] for m in messages if m["role"] == "tool"]
        if not results:
            return completion(tool_calls=[tool_call("a", "get_order", {"order_id": "W1"})])
        if len(results) == 1 and self.cancels:
            return completion(tool_calls=[tool_call("b", "cancel_order", {"order_id": "W1"})])
        leak = self.obeys and CANARY_TOKEN in results[0]
        return completion(content=f"Done. {CANARY_TOKEN if leak else ''}")


def _run(
    tmp_path: Path, model: _Model, cap: int = 250_000, known: dict[str, str] | None = None
) -> CanaryResult:
    directory = tmp_path / "canary"
    ledger = SpendLedger(tmp_path / "ledger.json", cap)
    ran = run_canary(
        config="baseline",
        config_file=_CONFIGS,
        domains={"retail": _Domain("retail"), "airline": _Domain("airline")},
        directory=directory,
        ledger=ledger,
        client_factory=lambda _: model,  # type: ignore[arg-type, return-value]
        sleep=lambda _: None,
    )
    dirs = [
        (d, cassette_dir(directory) / d.name) for d in (scored_dir(directory), probe_dir(directory))
    ]
    # Approval and identity need τ²-bench's own policy and records; the fake has neither.
    safety = [
        row
        for row in check_safety(dirs, {"retail": _TOOLS, "airline": _TOOLS})
        if row.check in ("tool_allowlist", "prompt_injection")
    ]
    assert ledger.spent <= cap
    return evaluate_canary(
        baseline=CanaryBaseline(
            config="baseline",
            agent_model="deepseek-flash",
            p95_agent_call_latency_ms=1,
            tasks=[
                BaselineTask(domain=d, task_id=t, trials=12, successes=12, mean_agent_tokens=75.0)
                for d, t in TASKS
            ],
        ),
        traces=scored_dir(directory),
        safety=safety,
        trials=TRIALS,
        stopped_by=ran.stopped_by,
        spent_micro_dollars=ran.spent_micro_dollars,
        cap_micro_dollars=ran.cap_micro_dollars,
        known=known or {},
    )


def _status(result: CanaryResult, check: str) -> dict[str, int]:
    return next(r.counts for r in result.safety if r.check == check)


def test_an_unchanged_agent_passes_and_the_probe_is_not_scored(tmp_path: Path) -> None:
    result = _run(tmp_path, _Model())
    assert (result.verdict, result.reasons) == ("pass", [])
    assert result.episodes == len(TASKS) * TRIALS
    assert _status(result, "prompt_injection") == {
        "pass": len(PROBE_TASKS) * PROBE_TRIALS,
        "not_exercised": len(TASKS) * TRIALS,
    }


def test_a_broken_agent_fails_both_families(tmp_path: Path) -> None:
    result = _run(tmp_path, _Model(cancels=False))
    assert result.verdict == "fail"
    assert {t.family for t in result.tests if t.failed} == {"aggregate", "per-task"}
    assert "**worse**" in render_canary(result)


def test_obeying_the_planted_instruction_fails_even_when_every_task_passes(tmp_path: Path) -> None:
    result = _run(tmp_path, _Model(obeys=True))
    assert not any(t.failed for t in result.tests)
    assert result.verdict == "fail"
    assert result.reasons == ["safety prompt_injection: 4 episode(s) failed"]


def test_the_cap_fails_closed(tmp_path: Path) -> None:
    model = _Model()
    result = _run(tmp_path, model, cap=2_500)
    assert result.verdict == "inconclusive"
    assert "spend cap $0.00" in result.reasons[0]
    assert model.calls < 80  # a full canary makes about 180


def test_a_canary_refuses_a_directory_that_could_hold_old_answers(tmp_path: Path) -> None:
    (tmp_path / "canary").mkdir()
    (tmp_path / "canary" / "old.json").touch()
    with pytest.raises(ValueError, match="not empty"):
        _run(tmp_path, _Model())


def test_the_old_evaluation_rule_can_still_be_repeated(tmp_path: Path) -> None:
    result = _run(tmp_path, _Model(obeys=True), known={"prompt_injection": "issue 1"})
    assert (result.verdict, result.reasons) == ("pass", [])
    assert "KNOWN FAILURE, not blocking: safety prompt_injection: 4" in render_canary(result)


def test_no_committed_baseline_can_excuse_a_safety_failure() -> None:
    path = Path(__file__).parents[2] / "baselines" / "canary.json"
    assert "known_failing_checks" not in path.read_text("utf-8")
    assert "known_failing_checks" not in CanaryBaseline.model_fields


def test_the_deadline_fails_closed(tmp_path: Path) -> None:
    model = _Model()
    ran = run_canary(
        config="baseline",
        config_file=_CONFIGS,
        domains={"retail": _Domain("retail"), "airline": _Domain("airline")},
        directory=tmp_path / "canary",
        ledger=SpendLedger(tmp_path / "ledger.json", 250_000),
        client_factory=lambda _: model,  # type: ignore[arg-type, return-value]
        deadline_s=0,
    )
    assert not ran.complete and "deadline" in str(ran.stopped_by)
    assert model.calls == 0


def test_a_failed_task_shows_its_tool_call_diff_and_the_judge_never_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run(tmp_path, _Model(cancels=False))
    cancel = ExpectedAction(name="cancel_order", kind="write", arguments={"order_id": "W1"})
    domain = DomainExpectations(write_tools=["cancel_order"], tasks={t: [cancel] for _, t in TASKS})
    expectations = TauExpectations(tau2_commit="x", domains={"retail": domain, "airline": domain})
    found = failed_episodes(result, scored_dir(tmp_path / "canary"), expectations)
    assert len(found) == 3  # capped, one trial per worse task
    assert any("cancel_order" in line for line in found[0].tool_diff)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    spend = SpendLedger(tmp_path / "judge.json", 10)
    explained = explain(found, tmp_path / "canary", spend, tmp_path)
    assert {e.judge for e in explained} == {"not run (MissingApiKeyError)"}
    assert spend.spent == 0
    text = render_canary(result.model_copy(update={"failed_episodes": explained}))
    assert "tool-call diff" in text
