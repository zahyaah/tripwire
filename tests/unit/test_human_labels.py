from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from scripts.human_labels import Answers, convert
from tripwire.judge.policy import TAU_RUBRIC_VERSION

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
