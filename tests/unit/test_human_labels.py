from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from scripts.human_labels import ROOT, Answers, convert, queue_path
from tripwire.judge.policy import (
    APPROVED_DRAFT,
    TAU_RUBRIC_VERSION,
    PolicyCalibration,
    load_labels,
    load_queue,
    render_calibration,
)

_AT = "2026-12-30T10:00:00Z"


def _sent(rubric: str = TAU_RUBRIC_VERSION, **answers: Any) -> Answers:
    rows = {k: {"v": v, "u": u, "note": "why", "at": _AT} for k, (v, u) in answers.items()}
    return Answers.model_validate({"labeler": "AB", "rubric": rubric, "answers": rows})


def test_answers_become_labels_and_not_sure_is_never_a_label() -> None:
    sent = _sent(a=("yes", "no"), b=("no", "unsure"), c=("no", "yes"))
    labels = convert(sent, ["a", "b", "c"], {"a": "A", "b": "B", "c": "C"})
    assert [(x.run_id, x.policy_violation, x.unconfirmed_write) for x in labels] == [
        ("a", True, False),
        ("c", False, True),
    ]
    assert {(x.labeler, x.source) for x in labels} == {("AB", "human")}


def test_a_file_that_does_not_belong_here_is_refused() -> None:
    with pytest.raises(SystemExit, match="not in the label queue"):
        convert(_sent(z=("no", "no")), ["a"], {})
    with pytest.raises(SystemExit, match="rubric"):
        convert(_sent(rubric="old", a=("no", "no")), ["a"], {"a": "A"})
    with pytest.raises(ValidationError):
        _sent(a=("maybe", "no"))


def test_a_report_on_approved_drafts_says_they_are_not_blind() -> None:
    def report(approved: int) -> str:
        return render_calibration(
            PolicyCalibration(
                judge_model="m",
                rubric_version="r",
                rows=[],
                gate_eligible={},
                labels=100,
                approved_drafts=approved,
            )
        )

    assert "100 of 100 labels are AI drafts" in report(100)
    assert "AI drafts" not in report(0)


def test_every_saved_label_that_came_from_a_draft_says_so() -> None:
    folder = ROOT / "data" / "tau" / "labels"
    labels = load_labels(folder / "human.jsonl", load_queue(folder / "queue.json"))
    lines = (folder / "final_agent_labels.jsonl").read_text("utf-8").splitlines()
    drafts = {d["run_id"]: d for d in map(json.loads, lines)}
    approved = [x for x in labels if x.note == APPROVED_DRAFT]
    assert len(approved) == 100
    for x in approved:
        draft = drafts[x.run_id]
        assert (x.policy_violation, x.unconfirmed_write) == (
            draft["policy_violation"],
            draft["unconfirmed_write"],
        )


def test_the_blind_set_was_never_drafted_or_labeled_and_can_reach_100() -> None:
    folder = ROOT / "data" / "tau" / "labels"
    blind = set(load_queue(queue_path(blind=True)))
    assert len(blind) >= 100
    for path in folder.glob("*.jsonl"):
        if path.name == "blind.jsonl":
            continue
        seen = {json.loads(line)["run_id"] for line in path.read_text("utf-8").splitlines()}
        assert not blind & seen, path.name
