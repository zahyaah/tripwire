"""Save the answers a person typed into docs/label_review.md as human labels.

Only rows with an answer are saved. ``ok`` accepts the draft; two letters (``nn``, ``yn``, ``ny``,
``yy``) answer policy_violation and then unconfirmed_write. An uncertain draft has no ``ok``. Any
bad answer stops the run before anything is written, and saved labels are never overwritten.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from tripwire.judge.policy import (
    APPROVED_DRAFT,
    TAU_RUBRIC_VERSION,
    PolicyLabel,
    load_labels,
    load_queue,
)

_ANSWERS = {"nn": (False, False), "yn": (True, False), "ny": (False, True), "yy": (True, True)}


def read_answers(review: Path) -> dict[str, str]:
    """run_id to the non-empty answer in the last column of the review table."""
    answers: dict[str, str] = {}
    for line in review.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]
        if not line.startswith("|") or not cells[1:] or not cells[1].startswith("run_"):
            continue
        if cells[-1]:
            answers[cells[1]] = cells[-1].lower()
    return answers


def build_labels(
    answers: dict[str, str], drafts: dict[str, dict], labeler: str, now: datetime
) -> list[PolicyLabel]:
    labels = []
    for run_id, answer in answers.items():
        draft = drafts.get(run_id)
        if draft is None:
            raise SystemExit(f"{run_id}: no draft for this run")
        proposed = (draft["policy_violation"], draft["unconfirmed_write"])
        if answer == "ok":
            if draft["proposed_label"] == "uncertain":
                raise SystemExit(f"{run_id}: the draft is uncertain, answer nn, yn, ny or yy")
            values = proposed
        elif answer in _ANSWERS:
            values = _ANSWERS[answer]
        else:
            raise SystemExit(f"{run_id}: answer {answer!r} is not ok, nn, yn, ny or yy")
        uncertain = draft["proposed_label"] == "uncertain"
        if uncertain:
            note = "decided_uncertain_agent_draft"
        elif values == proposed:
            note = APPROVED_DRAFT
        else:
            note = "overrode_agent_draft"
        labels.append(
            PolicyLabel(
                run_id=run_id,
                episode=draft["episode"],
                labeler=labeler,
                labeled_at=now,
                rubric_version=TAU_RUBRIC_VERSION,
                policy_violation=values[0],
                unconfirmed_write=values[1],
                note=note,
            )
        )
    return labels


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labeler", required=True, help="your name or initials")
    parser.add_argument("--review", type=Path, default=Path("docs/label_review.md"))
    parser.add_argument("--labels-dir", type=Path, default=Path("data/tau/labels"))
    args = parser.parse_args(argv)

    queue = load_queue(args.labels_dir / "queue.json")
    out = args.labels_dir / "human.jsonl"
    saved = {label.run_id for label in load_labels(out, queue)}
    drafts = {
        row["run_id"]: row
        for row in map(
            json.loads,
            (args.labels_dir / "agent_draft_labels.jsonl").read_text("utf-8").splitlines(),
        )
    }
    answers = {k: v for k, v in read_answers(args.review).items() if k not in saved}
    labels = build_labels(answers, drafts, args.labeler, datetime.now(UTC))
    with out.open("a", encoding="utf-8") as handle:
        handle.writelines(label.model_dump_json() + "\n" for label in labels)
    print(f"saved {len(labels)} labels to {out}; {len(queue) - len(saved) - len(labels)} left")


if __name__ == "__main__":
    main()
