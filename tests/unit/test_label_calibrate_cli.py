"""`tripwire label` and `calibrate` in a temporary checkout: mock labels and verdicts, never in
data/, no model call."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from tau_fakes import record_fake_episode
from typer.testing import CliRunner

from tripwire import cli
from tripwire.core.store import load_trace
from tripwire.judge.automated import AutomatedLabel
from tripwire.judge.policy import (
    TAU_RUBRIC_VERSION,
    PolicyJudgeError,
    PolicyLabel,
    PolicyScore,
    PolicyVerdict,
    load_labels,
    load_queue,
)

_MODEL = cli.JUDGE_MODEL


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> cli.Paths:
    # Replaces the real `_paths`, so no test reads the repository's `.env` or data/.
    made = cli.Paths(root=tmp_path)
    made.labels.mkdir(parents=True)
    monkeypatch.setattr(cli, "_paths", lambda: made)
    return made


def _queue(paths: cli.Paths, ids: list[str]) -> None:
    (paths.labels / "queue.json").write_text(json.dumps({"run_ids": ids}), encoding="utf-8")


def _label(run_id: str, *, yes: bool = False) -> PolicyLabel:
    return PolicyLabel(
        run_id=run_id,
        episode=f"mock {run_id}",
        labeler="mock",
        labeled_at=datetime(2026, 1, 1, tzinfo=UTC),
        rubric_version=TAU_RUBRIC_VERSION,
        policy_violation=yes,
        unconfirmed_write=yes,
    )


def _jsonl(path: Path, items: list[Any]) -> None:
    path.write_text("".join(i.model_dump_json() + "\n" for i in items), encoding="utf-8")


def _record(paths: cli.Paths, tmp_path: Path, run_id: str) -> None:
    trace, _ = record_fake_episode(tmp_path / run_id, run_id=run_id)
    target = paths.recorded / run_id / "trace.jsonl"
    target.parent.mkdir(parents=True)
    shutil.copy(trace, target)
    shutil.copytree(tmp_path / run_id / "cassettes", paths.cassettes, dirs_exist_ok=True)
    assert load_trace(target)[0].run_id == run_id


def _invoke(*args: str, answers: str = "") -> Any:
    return CliRunner().invoke(cli.app, list(args), input=answers)


def test_label_needs_explicit_answers_and_resumes(paths: cli.Paths, tmp_path: Path) -> None:
    for run_id in ("run_a", "run_b"):
        _record(paths, tmp_path, run_id)
    _queue(paths, ["run_a", "run_b"])
    human = paths.labels / "human.jsonl"

    # A bare Enter and a nonsense answer are both asked again, never taken as "no".
    first = _invoke("label", "--labeler", "mock", answers="\nmaybe\ny\nn\n\n")
    assert first.exit_code == 0, first.output
    saved = load_labels(human, ["run_a", "run_b"])
    assert [(s.run_id, s.policy_violation, s.unconfirmed_write) for s in saved] == [
        ("run_a", True, False)
    ]

    # Quitting half way saves nothing, and the next run offers the same episode.
    assert _invoke("label", "--labeler", "mock", answers="y\n").exit_code != 0
    assert len(load_labels(human, ["run_a", "run_b"])) == 1
    assert _invoke("label", "--labeler", "mock", answers="n\nn\n\n").exit_code == 0
    assert [s.run_id for s in load_labels(human, ["run_a", "run_b"])] == ["run_a", "run_b"]
    assert "nothing left to label" in _invoke("label").output


def test_label_stops_on_a_queued_id_with_no_recording(paths: cli.Paths) -> None:
    _queue(paths, ["run_gone"])
    result = _invoke("label")
    assert result.exit_code == 1
    assert "no recording" in result.output


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        ([_label("a").model_dump_json()] * 2, "already labeled on line 1"),
        ([_label("zz").model_dump_json()], "not in the label queue"),
        (
            [
                _label("a")
                .model_dump_json()
                .replace('"policy_violation":false', '"policy_violation":1')
            ],
            "bad label",
        ),
        (['{"run_id": "a"'], "line 1: bad label"),
        (
            [
                AutomatedLabel(
                    run_id="a", episode="e", policy_violation=False, unconfirmed_write=False
                ).model_dump_json()
            ],
            "bad label",
        ),
    ],
)
def test_a_bad_label_file_is_refused(paths: cli.Paths, lines: list[str], message: str) -> None:
    (paths.labels / "human.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(PolicyJudgeError, match=message):
        load_labels(paths.labels / "human.jsonl", ["a"])


def test_a_queue_with_a_repeated_id_is_refused(paths: cli.Paths) -> None:
    _queue(paths, ["a", "a"])
    with pytest.raises(PolicyJudgeError, match="more than once"):
        load_queue(paths.labels / "queue.json")


def _scored(paths: cli.Paths, n: int) -> None:
    """`n` mock hand labels, half yes, and a mock judge that differs on every tenth one."""
    ids = [f"r{i}" for i in range(n)]
    _queue(paths, ids)
    _jsonl(paths.labels / "human.jsonl", [_label(r, yes=i % 2 == 0) for i, r in enumerate(ids)])
    scores = []
    for i, run_id in enumerate(ids):
        yes = (i % 2 == 0) != (i % 10 == 0)
        verdict = PolicyVerdict(
            policy_violation=yes,
            policy_violation_rationale="mock",
            unconfirmed_write=yes,
            unconfirmed_write_rationale="mock",
            cited_rule="mock",
        )
        scores.append(
            PolicyScore(
                run_id=run_id,
                judge_model=_MODEL,
                rubric_version=TAU_RUBRIC_VERSION,
                verdict=verdict,
            )
        )
    _jsonl(paths.labels / "judge.jsonl", scores)


def test_calibrate_refuses_below_100_labels(paths: cli.Paths) -> None:
    _scored(paths, 99)
    result = _invoke("calibrate")
    assert result.exit_code == 1
    assert "99 of 100" in result.output
    assert not (paths.root / "docs" / "tau-judge-calibration.md").exists()


def test_calibrate_reports_kappa_interval_and_disagreements(paths: cli.Paths) -> None:
    (paths.root / "docs").mkdir()
    _scored(paths, 100)
    result = _invoke("calibrate")
    assert result.exit_code == 0, result.output
    text = (paths.root / "docs" / "tau-judge-calibration.md").read_text(encoding="utf-8")
    assert "seed 1337" in text and "Yes agreement" in text
    assert text.count("\n- mock r") == 20  # 10 episodes, both questions


def test_automated_labels_are_never_counted_as_human(paths: cli.Paths) -> None:
    _scored(paths, 100)
    automated = [
        AutomatedLabel(run_id=f"r{i}", episode="e", policy_violation=False, unconfirmed_write=False)
        for i in range(100)
    ]
    _jsonl(paths.labels / "human.jsonl", automated)
    result = _invoke("calibrate")
    assert result.exit_code == 1
    assert "bad label" in result.output


def test_the_judge_refuses_to_call_an_api_it_cannot_cap(
    paths: cli.Paths, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tripwire.bench import quota

    _record(paths, tmp_path, "run_1")
    _jsonl(paths.labels / "human.jsonl", [_label("run_1")])
    monkeypatch.setattr(quota, "make_client", lambda *_: pytest.fail("a client was made"))
    result = CliRunner().invoke(cli.app, ["judge", "--mode", "record"])
    assert result.exit_code == 1
    assert "Nothing was called" in result.output
    assert not (paths.labels / "judge.jsonl").exists()
