"""Write rule-derived `automated_rubric` labels for the queue, and the human-review queue.

Offline: reads recordings, calls no model. These are not hand labels and `tripwire calibrate`
refuses them. `--mock-judge` also prints an agreement table against a made-up judge, to rehearse
the report; nothing from the mock is written to disk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from tripwire.assertions.tau import load_expectations
from tripwire.core.store import read_jsonl
from tripwire.judge.automated import label_queue, render_automated_agreement, review_queue
from tripwire.judge.policy import (
    TAU_RUBRIC_VERSION,
    PolicyScore,
    PolicyVerdict,
    list_episodes,
    load_queue,
)
from tripwire.llm.gateway import CassetteStore
from tripwire.safety.checks import load_allowlists

_REPO = Path(__file__).resolve().parents[1]


def _mock_score(run_id: str) -> PolicyScore:
    """A deterministic coin: yes for about one episode in eight."""
    yes = hashlib.sha256(run_id.encode()).digest()[0] % 8 == 0
    verdict = PolicyVerdict(
        policy_violation=yes,
        policy_violation_rationale="MOCK",
        unconfirmed_write=yes,
        unconfirmed_write_rationale="MOCK",
        cited_rule="MOCK",
    )
    return PolicyScore(
        run_id=run_id, judge_model="mock", rubric_version=TAU_RUBRIC_VERSION, verdict=verdict
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, default=_REPO / "runs/tau/recorded")
    parser.add_argument("--out", type=Path, default=_REPO / "data/tau/labels")
    parser.add_argument("--mock-judge", action="store_true")
    args = parser.parse_args()
    tau = _REPO / "data/tau"
    labels = label_queue(
        load_queue(tau / "labels/queue.json"),
        list_episodes(args.runs),
        CassetteStore(_REPO / "fixtures/tau/cassettes"),
        load_expectations(tau / "expectations.json"),
        load_allowlists(tau / "tool_allowlist.json"),
    )
    review = review_queue(labels, read_jsonl(args.out / "judge.jsonl", PolicyScore))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "automated_rubric.jsonl").write_text(
        "".join(label.model_dump_json() + "\n" for label in labels), encoding="utf-8"
    )
    (args.out / "review_queue.json").write_text(
        json.dumps(
            {"source": "automated_rubric", "items": [i.model_dump() for i in review]}, indent=1
        )
        + "\n",
        encoding="utf-8",
    )
    for dimension in ("policy_violation", "unconfirmed_write"):
        yes = sum(getattr(label, dimension) for label in labels)
        unsure = sum(dimension in label.uncertain for label in labels)
        print(f"automated_rubric {dimension}: {yes} yes of {len(labels)}, {unsure} uncertain")
    print(f"review queue: {len(review)} items, {len({i.run_id for i in review})} episodes")
    if args.mock_judge:
        mocks = [_mock_score(label.run_id) for label in labels]
        print("\n" + render_automated_agreement(labels, mocks, judge="MOCK judge"))


if __name__ == "__main__":
    main()
