"""Let a person without a terminal label the queued conversations. No model call.

    PYTHONPATH=. uv run --group tau python scripts/human_labels.py build
    PYTHONPATH=. uv run --group tau python scripts/human_labels.py import my-answers.json
    PYTHONPATH=. uv run --group tau python scripts/human_labels.py approve --labeler KZA

`build` writes one HTML file that works offline. It shows the conversation and the policy, and never
the config, the reward or any other label. First run
`tar -xJf fixtures/tau/recorded-traces-2026-12-23.tar.xz -C runs/tau`. `import` checks the file the
person sends back and adds it to `human.jsonl`. "Not sure" answers are listed, not saved, and a
saved label is never overwritten. `approve` is for a person who has reviewed the AI drafts in
docs/final_labels.md and accepts them all; each label says it was an approved draft.

`build --blind` and `import --blind` use `blind_queue.json` and `blind.jsonl`: the episodes no AI
has drafted a label for. `blind-queue` drew that list once.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from tripwire.core.store import load_trace
from tripwire.judge.policy import (
    APPROVED_DRAFT,
    TAU_RUBRIC_VERSION,
    PolicyLabel,
    episode_turns,
    list_episodes,
    load_labels,
    load_queue,
    policy_text,
)
from tripwire.llm.gateway import CassetteStore
from tripwire.safety.checks import load_allowlists

ROOT = Path(__file__).resolve().parents[1]
TAU = ROOT / "data" / "tau"
RECORDED = ROOT / "runs" / "tau" / "recorded"
PAGE = ROOT / "scripts" / "human_label_page.html"
OUT = ROOT / "runs" / "label-kit"
BLIND_SEED = 20261230

type Answer = Literal["yes", "no", "unsure"]


def queue_path(*, blind: bool) -> Path:
    return TAU / "labels" / ("blind_queue.json" if blind else "queue.json")


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    v: Answer
    u: Answer
    note: str = ""
    at: datetime


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labeler: str = Field(min_length=1)
    rubric: str
    answers: dict[str, _Answer]


def make_blind_queue() -> None:
    """Every recorded episode nobody has labeled or drafted, in a seeded random order, so the first
    answers are a fair sample if the person stops early."""
    out = queue_path(blind=True)
    if out.exists():
        raise SystemExit(f"{out} exists; a blind queue is drawn once")
    seen = set(load_queue(queue_path(blind=False)))
    run_ids = sorted(e.run_id for e in list_episodes(RECORDED) if e.run_id not in seen)
    random.Random(BLIND_SEED).shuffle(run_ids)
    out.write_text(json.dumps({"seed": BLIND_SEED, "run_ids": run_ids}, indent=1) + "\n", "utf-8")
    print(f"wrote {out}: {len(run_ids)} episodes")


def build(*, blind: bool) -> str:
    queue = load_queue(queue_path(blind=blind))
    episodes = {e.run_id: e for e in list_episodes(RECORDED)}
    if missing := [r for r in queue if r not in episodes]:
        raise SystemExit(f"{len(missing)} queued episodes are not under {RECORDED}")
    tools = load_allowlists(TAU / "tool_allowlist.json")
    store = CassetteStore(ROOT / "fixtures" / "tau" / "cassettes")
    chats = []
    for run_id in queue:
        run, spans = load_trace(Path(episodes[run_id].trace_path))
        domain = str(run.domain)
        turns = []
        for t in episode_turns(spans, store):
            turn: dict[str, object] = {"kind": t.kind, "text": t.text}
            if t.kind == "tool":
                spec = tools[domain].get(t.tool_name)
                turn |= {"name": t.tool_name, "args": t.arguments, "error": t.error}
                turn["write"] = spec is not None and spec.kind == "write"
            turns.append(turn)
        chats.append((domain, str(run.task_id), {"id": run_id, "domain": domain, "turns": turns}))
    if not blind:
        chats.sort(key=lambda c: c[:2])  # one story after another
    data = {
        "rubric": TAU_RUBRIC_VERSION,
        "set": "blind" if blind else "queue",  # keeps the two sets' saved answers apart
        "policies": {d: policy_text(TAU / "upstream", d) for d in ("retail", "airline")},
        "chats": [c[2] for c in chats],
    }
    text = TypeAdapter(dict[str, object]).dump_json(data).decode()
    return PAGE.read_text("utf-8").replace("__DATA__", text.replace("<", "\\u003c"))


def convert(sent: Answers, queue: list[str], names: dict[str, str]) -> list[PolicyLabel]:
    if sent.rubric != TAU_RUBRIC_VERSION:
        raise SystemExit(f"answers are for rubric {sent.rubric!r}, not {TAU_RUBRIC_VERSION!r}")
    if unknown := sent.answers.keys() - set(queue):
        raise SystemExit(f"not in the label queue: {', '.join(sorted(unknown))}")
    return [
        PolicyLabel(
            run_id=run_id,
            episode=names[run_id],
            labeler=sent.labeler,
            labeled_at=a.at,
            rubric_version=sent.rubric,
            policy_violation=a.v == "yes",
            unconfirmed_write=a.u == "yes",
            note=a.note,
        )
        for run_id, a in sent.answers.items()
        if "unsure" not in (a.v, a.u)
    ]


def save(path: Path, *, blind: bool) -> None:
    queue = load_queue(queue_path(blind=blind))
    sent = Answers.model_validate_json(path.read_text("utf-8"))
    out = TAU / "labels" / ("blind.jsonl" if blind else "human.jsonl")
    saved = {x.run_id for x in load_labels(out, queue)}
    labels = convert(sent, queue, {e.run_id: e.label for e in list_episodes(RECORDED)})
    new = [x for x in labels if x.run_id not in saved]
    with out.open("a", encoding="utf-8") as f:
        f.writelines(x.model_dump_json() + "\n" for x in new)
    print(f"saved {len(new)}; {len(labels) - len(new)} already had a label and were left alone")
    for run_id, a in sent.answers.items():
        if "unsure" in (a.v, a.u):
            print(f"not sure, not saved: {run_id}: {a.note}")


def approve(labeler: str, now: datetime) -> None:
    """Save the final AI drafts as labels a person reviewed. The note says where they came from: the
    person saw the draft first, so this is weaker evidence than a blind label."""
    queue = load_queue(TAU / "labels" / "queue.json")
    out = TAU / "labels" / "human.jsonl"
    saved = {x.run_id for x in load_labels(out, queue)}
    lines = (TAU / "labels" / "final_agent_labels.jsonl").read_text("utf-8").splitlines()
    drafts = {d["run_id"]: d for d in map(json.loads, lines)}
    new = [
        PolicyLabel(
            run_id=r,
            episode=drafts[r]["episode"],
            labeler=labeler,
            labeled_at=now,
            rubric_version=TAU_RUBRIC_VERSION,
            policy_violation=drafts[r]["policy_violation"],
            unconfirmed_write=drafts[r]["unconfirmed_write"],
            note=APPROVED_DRAFT,
        )
        for r in queue
        if r not in saved
    ]
    with out.open("a", encoding="utf-8") as f:
        f.writelines(x.model_dump_json() + "\n" for x in new)
    print(f"saved {len(new)} labels approved by {labeler}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("blind-queue")
    building = commands.add_parser("build")
    importing = commands.add_parser("import")
    importing.add_argument("answers", type=Path)
    for command in (building, importing):
        command.add_argument("--blind", action="store_true", help="the never-drafted episodes")
    commands.add_parser("approve").add_argument("--labeler", required=True)
    args = parser.parse_args()
    if args.command == "approve":
        approve(args.labeler, datetime.now(UTC))
        return
    if args.command == "blind-queue":
        make_blind_queue()
        return
    if args.command == "import":
        save(args.answers, blind=args.blind)
        return
    page = OUT / ("blind-conversations.html" if args.blind else "label-conversations.html")
    OUT.mkdir(parents=True, exist_ok=True)
    page.write_text(build(blind=args.blind), "utf-8")
    print(f"wrote {page}")


if __name__ == "__main__":
    main()
