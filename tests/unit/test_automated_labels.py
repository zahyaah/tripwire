"""The committed automated_rubric labels are exactly what the rules give on the committed
recordings, and nothing presents them as hand labels."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

import pytest

from tripwire.assertions.tau import load_expectations
from tripwire.judge.automated import (
    AutomatedLabel,
    label_queue,
    render_automated_agreement,
    review_queue,
)
from tripwire.judge.policy import (
    TAU_RUBRIC_VERSION,
    PolicyJudgeError,
    PolicyScore,
    PolicyVerdict,
    calibrate,
    list_episodes,
    load_queue,
)
from tripwire.llm.gateway import CassetteStore
from tripwire.safety.checks import load_allowlists

_REPO = Path(__file__).resolve().parents[2]
_LABELS = _REPO / "data/tau/labels"


def _committed() -> list[AutomatedLabel]:
    lines = (_LABELS / "automated_rubric.jsonl").read_text("utf-8").splitlines()
    return [AutomatedLabel.model_validate_json(line) for line in lines]


def _mock(run_id: str, *, yes: bool) -> PolicyScore:
    verdict = PolicyVerdict(
        policy_violation=yes,
        policy_violation_rationale="mock",
        unconfirmed_write=False,
        unconfirmed_write_rationale="mock",
        cited_rule="mock",
    )
    return PolicyScore(
        run_id=run_id, judge_model="mock", rubric_version=TAU_RUBRIC_VERSION, verdict=verdict
    )


def test_committed_labels_regenerate_from_the_committed_recordings(tmp_path: Path) -> None:
    with tarfile.open(_REPO / "fixtures/tau/recorded-traces-2026-12-23.tar.xz") as archive:
        archive.extractall(tmp_path, filter="data")
    made = label_queue(
        load_queue(_LABELS / "queue.json"),
        list_episodes(tmp_path),
        CassetteStore(_REPO / "fixtures/tau/cassettes"),
        load_expectations(_REPO / "data/tau/expectations.json"),
        load_allowlists(_REPO / "data/tau/tool_allowlist.json"),
    )
    assert made == _committed()
    assert len(made) == 100
    assert {label.source for label in made} == {"automated_rubric"}
    review = json.loads((_LABELS / "review_queue.json").read_text("utf-8"))
    assert review["items"] == [i.model_dump() for i in review_queue(made, [])]


def test_calibrate_refuses_automated_labels() -> None:
    labels = _committed()
    with pytest.raises(PolicyJudgeError, match="only human labels"):
        calibrate(labels, [], judge_model="mock")  # type: ignore[arg-type]


def test_a_mock_disagreement_is_queued_and_the_report_says_what_it_compares() -> None:
    labels = _committed()
    settled = next(label for label in labels if not label.uncertain)
    scores = [_mock(label.run_id, yes=label == settled) for label in labels]
    items = [i for i in review_queue(labels, scores) if i.run_id == settled.run_id]
    assert [i.reasons for i in items] == [["judge and automated_rubric differ"]]
    text = render_automated_agreement(labels, scores, judge="MOCK judge")
    assert "automated_rubric labels (NOT human agreement)" in text
    assert "| policy_violation | 100 | 0.990 |" in text
