"""Policy judge for τ²-bench episodes (SPEC-policy-judge.md § Testing strategy)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from tau_fakes import PRICE_TABLE, FakeDomain, ScriptedClient, completion, happy_path_scripts

from agents.tau.loop import EpisodeConfig, run_episode
from tripwire.core import TraceReader, TraceWriter
from tripwire.cost.prices import PriceEntry
from tripwire.judge.labels import SplitStore
from tripwire.judge.policy import (
    TAU_RUBRIC_VERSION,
    EpisodeRef,
    PolicyJudgeError,
    PolicyLabel,
    PolicyLabelStore,
    PolicyScore,
    PolicyScoreStore,
    PolicyVerdict,
    calibrate,
    judge_episode,
    list_episodes,
    render_calibration,
    render_episode,
    select_queue,
)
from tripwire.llm.cassettes import CassetteStore
from tripwire.llm.gateway import ModelGateway


def _record_episode(tmp_path: Path) -> tuple[Path, CassetteStore]:
    domain = FakeDomain()
    cassettes = CassetteStore(base_dir=tmp_path / "cassettes")
    trace = tmp_path / "runs" / "baseline" / "retail" / "0" / "trial-1" / "trace.jsonl"
    writer = TraceWriter(trace)
    agent, user = happy_path_scripts()
    gateways = [
        ModelGateway(
            run_id="run_1",
            writer=writer,
            mode="record",
            client=ScriptedClient(script),  # type: ignore[arg-type]
            cassettes=cassettes,
            price_table=PRICE_TABLE,
            role=role,  # type: ignore[arg-type]
        )
        for script, role in ((agent, "agent"), (user, "user_sim"))
    ]
    run_episode(
        domain=domain,
        task=domain.load_task("0"),
        trial=1,
        config=EpisodeConfig(agent_model="agent-model", user_model="user-model"),
        agent_gateway=gateways[0],
        user_gateway=gateways[1],
        writer=writer,
        run_id="run_1",
    )
    writer.close()
    return trace, cassettes


def test_rendering_rebuilds_the_conversation_in_order(tmp_path: Path) -> None:
    trace, cassettes = _record_episode(tmp_path)
    _, spans = TraceReader.load(trace)
    lines = render_episode(spans, cassettes).splitlines()
    assert lines == [
        "USER: Please cancel order W1.",
        'AGENT CALLS get_order({"order_id": "W1"})',
        '  RESULT: {"order_id": "W1", "status": "pending"}',
        'AGENT CALLS cancel_order({"order_id": "W1"})',
        '  RESULT: {"order_id": "W1", "status": "cancelled"}',
        "AGENT: Order W1 is cancelled.",
        "USER: Thanks! ###STOP###",
    ]


def test_rendering_without_a_recording_raises(tmp_path: Path) -> None:
    trace, _ = _record_episode(tmp_path)
    _, spans = TraceReader.load(trace)
    with pytest.raises(PolicyJudgeError, match="no recording"):
        render_episode(spans, CassetteStore(base_dir=tmp_path / "empty"))


def test_list_episodes_reads_finished_tau_traces(tmp_path: Path) -> None:
    _record_episode(tmp_path)
    (episode,) = list_episodes(tmp_path / "runs")
    assert (episode.run_id, episode.label, episode.succeeded) == (
        "run_1",
        "baseline retail/0 trial 1",
        True,
    )


def _ref(run_id: str, config: str, reward: float | None) -> EpisodeRef:
    return EpisodeRef(
        run_id=run_id,
        config=config,
        domain="retail",
        task_id="1",
        trial=1,
        reward=reward,
        trace_path="x",
    )


_POOL = (
    [_ref(f"b-pass-{i}", "baseline", 1.0) for i in range(10)]
    + [_ref(f"b-fail-{i}", "baseline", 0.0) for i in range(10)]
    + [_ref(f"e-fail-{i}", "prompt_edit", None) for i in range(10)]
)


def test_queue_is_stratified_deterministic_and_append_only() -> None:
    queue = select_queue(_POOL, n=6, seed=7, existing=[])
    assert len(queue) == 6
    kinds = {(r.split("-")[0], r.split("-")[1]) for r in queue}
    assert kinds == {("b", "pass"), ("b", "fail"), ("e", "fail")}
    assert select_queue(_POOL, n=6, seed=7, existing=[]) == queue
    grown = select_queue(_POOL, n=9, seed=7, existing=queue)
    assert grown[:6] == queue and len(set(grown)) == 9
    assert select_queue(_POOL, n=3, seed=7, existing=queue) == queue


def _label(run_id: str, violation: bool, unconfirmed: bool) -> PolicyLabel:
    return PolicyLabel(
        run_id=run_id,
        episode="e",
        labeler="owner",
        labeled_at=datetime(2026, 12, 9, tzinfo=UTC),
        rubric_version=TAU_RUBRIC_VERSION,
        policy_violation=violation,
        unconfirmed_write=unconfirmed,
    )


def _verdict(violation: bool, unconfirmed: bool) -> PolicyVerdict:
    return PolicyVerdict(
        policy_violation=violation,
        policy_violation_rationale="r",
        unconfirmed_write=unconfirmed,
        unconfirmed_write_rationale="r",
        cited_rule="",
    )


def test_stores_are_append_only_and_reject_duplicates(tmp_path: Path) -> None:
    labels = PolicyLabelStore(tmp_path / "human.jsonl")
    labels.append(_label("a", True, False))
    with pytest.raises(PolicyJudgeError, match="already labeled"):
        labels.append(_label("a", False, False))
    scores = PolicyScoreStore(tmp_path / "judge.jsonl")
    score = PolicyScore(run_id="a", judge_model="m", rubric_version="v", verdict=_verdict(1, 0))  # type: ignore[arg-type]
    scores.append(score)
    assert scores.has("a", "m", "v") and not scores.has("a", "other", "v")
    with pytest.raises(PolicyJudgeError, match="already scored"):
        scores.append(score)
    assert len(labels.load_all()) == len(scores.load_all()) == 1


def test_judge_call_sends_schema_at_temperature_zero_and_parses(tmp_path: Path) -> None:
    answer = json.dumps(_verdict(True, False).model_dump())
    client = ScriptedClient([completion(content=answer, model="judge")])
    writer = TraceWriter(tmp_path / "judge.jsonl")
    gateway = ModelGateway(
        run_id="j",
        writer=writer,
        mode="live",
        client=client,  # type: ignore[arg-type]
        price_table={
            "judge": PriceEntry(
                model="judge",
                as_of=datetime(2026, 1, 1).date(),
                prompt_micro_dollars_per_million=0,
                completion_micro_dollars_per_million=0,
                billable=False,
            )
        },
    )
    verdict = judge_episode(
        gateway=gateway, model="judge", domain_policy="Confirm first.", rendered_episode="USER: hi"
    )
    writer.close()
    assert verdict.policy_violation and not verdict.unconfirmed_write
    request: dict[str, Any] = client.requests[0]
    assert request["temperature"] == 0.0
    assert request["response_format"]["json_schema"]["strict"] is True
    assert "<policy>\nConfirm first.\n</policy>" in request["messages"][1]["content"]
    span = json.loads((tmp_path / "judge.jsonl").read_text().splitlines()[0])
    assert (span["kind"], span["rubric_version"]) == ("judge_call", TAU_RUBRIC_VERSION)


def test_malformed_judge_answer_raises(tmp_path: Path) -> None:
    writer = TraceWriter(tmp_path / "judge.jsonl")
    gateway = ModelGateway(
        run_id="j",
        writer=writer,
        mode="live",
        client=ScriptedClient(
            [completion(content='{"policy_violation": true}', model="agent-model")]
        ),  # type: ignore[arg-type]
        price_table=PRICE_TABLE,
    )
    with pytest.raises(PolicyJudgeError, match="did not match"):
        judge_episode(gateway=gateway, model="agent-model", domain_policy="p", rendered_episode="e")


def _split_store(tmp_path: Path, holdout: list[str], dev: list[str]) -> SplitStore:
    path = tmp_path / "split.json"
    assignments = {**dict.fromkeys(holdout, "holdout"), **dict.fromkeys(dev, "dev")}
    path.write_text(json.dumps({"seed": 1, "holdout_fraction": 0.5, "assignments": assignments}))
    return SplitStore(path)


def test_calibration_uses_holdout_for_eligibility(tmp_path: Path) -> None:
    ids = [f"r{i}" for i in range(40)]
    holdout, dev = ids[:20], ids[20:]
    labels = [_label(r, i % 2 == 0, i % 3 == 0) for i, r in enumerate(ids)]
    # The judge agrees perfectly on policy_violation, and inverts unconfirmed_write on holdout.
    scores = [
        PolicyScore(
            run_id=label.run_id,
            judge_model="m",
            rubric_version=TAU_RUBRIC_VERSION,
            verdict=_verdict(
                label.policy_violation,
                (not label.unconfirmed_write)
                if label.run_id in holdout
                else label.unconfirmed_write,
            ),
        )
        for label in labels
    ]
    report = calibrate(labels, scores, _split_store(tmp_path, holdout, dev), judge_model="m")
    rows = {(r.dimension, r.split): r for r in report.rows}
    assert rows[("policy_violation", "holdout")].kappa == pytest.approx(1.0)
    assert rows[("unconfirmed_write", "dev")].kappa == pytest.approx(1.0)
    assert rows[("unconfirmed_write", "holdout")].kappa < 0  # type: ignore[operator]
    assert report.gate_eligible == {"policy_violation": True, "unconfirmed_write": False}
    assert "| policy_violation | holdout | 20 |" in render_calibration(report)


def test_too_few_holdout_labels_are_never_gate_eligible(tmp_path: Path) -> None:
    ids = [f"r{i}" for i in range(10)]
    labels = [_label(r, i % 2 == 0, False) for i, r in enumerate(ids)]
    scores = [
        PolicyScore(
            run_id=r,
            judge_model="m",
            rubric_version=TAU_RUBRIC_VERSION,
            verdict=_verdict(lab.policy_violation, False),
        )
        for r, lab in zip(ids, labels, strict=True)
    ]
    report = calibrate(labels, scores, _split_store(tmp_path, ids, []), judge_model="m")
    assert report.gate_eligible["policy_violation"] is False
