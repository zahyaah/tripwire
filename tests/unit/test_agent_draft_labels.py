"""Agent drafts never count as human labels; only a person's typed answer does."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tripwire.judge.policy import (
    PolicyJudgeError,
    PolicyLabel,
    calibrate,
    load_labels,
    load_queue,
)

ROOT = Path(__file__).resolve().parents[2]
LABELS = ROOT / "data" / "tau" / "labels"

_spec = importlib.util.spec_from_file_location(
    "save_reviewed_labels", ROOT / "scripts" / "save_reviewed_labels.py"
)
assert _spec is not None and _spec.loader is not None
save = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(save)


def test_drafts_cover_the_queue_and_say_they_are_drafts() -> None:
    drafts = [
        json.loads(line)
        for line in (LABELS / "agent_draft_labels.jsonl").read_text("utf-8").splitlines()
    ]
    assert [d["run_id"] for d in drafts] == load_queue(LABELS / "queue.json")
    assert {d["source"] for d in drafts} == {"agent_draft"}


def test_draft_file_is_refused_as_human_labels() -> None:
    with pytest.raises(PolicyJudgeError, match="bad label"):
        load_labels(LABELS / "agent_draft_labels.jsonl", load_queue(LABELS / "queue.json"))


def test_calibrate_refuses_an_agent_draft_source() -> None:
    draft = PolicyLabel.model_construct(source="agent_draft")
    with pytest.raises(PolicyJudgeError, match="only human labels"):
        calibrate([draft], [], judge_model="any")


def _labels_dir(tmp_path: Path) -> Path:
    (tmp_path / "queue.json").write_text(json.dumps({"run_ids": ["run_a", "run_b"]}))
    rows = [
        {"run_id": "run_a", "proposed_label": "fail", "policy_violation": True},
        {"run_id": "run_b", "proposed_label": "uncertain", "policy_violation": False},
    ]
    (tmp_path / "agent_draft_labels.jsonl").write_text(
        "".join(json.dumps({**r, "episode": "e", "unconfirmed_write": False}) + "\n" for r in rows)
    )
    return tmp_path


def _run(tmp_path: Path, first: str, second: str) -> None:
    review = tmp_path / "review.md"
    review.write_text(
        f"| # | Run | answer |\n| 1 | `run_a` | {first} |\n| 2 | `run_b` | {second} |\n"
    )
    save.main(["--labeler", "me", "--review", str(review), "--labels-dir", str(tmp_path)])


def test_only_answered_rows_are_saved_and_never_overwritten(tmp_path: Path) -> None:
    directory = _labels_dir(tmp_path)
    _run(directory, "ok", "")
    _run(directory, "nn", "")
    (label,) = load_labels(directory / "human.jsonl", ["run_a", "run_b"])
    assert (label.run_id, label.policy_violation, label.note) == (
        "run_a",
        True,
        "approved_agent_draft",
    )
    assert label.labeled_at <= datetime.now(UTC)


@pytest.mark.parametrize("answer", ["ok", "maybe"])
def test_a_bad_answer_writes_nothing(tmp_path: Path, answer: str) -> None:
    directory = _labels_dir(tmp_path)
    with pytest.raises(SystemExit):
        _run(directory, "ok", answer)
    assert not (directory / "human.jsonl").exists()
