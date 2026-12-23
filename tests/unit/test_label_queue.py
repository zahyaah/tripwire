"""The committed label queue must point at committed recordings, or the labels are worthless."""

from __future__ import annotations

import json
import tarfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]


def test_every_queued_episode_has_a_committed_trace() -> None:
    queue = json.loads((_REPO / "data/tau/labels/queue.json").read_text("utf-8"))["run_ids"]
    run_ids = set()
    with tarfile.open(_REPO / "fixtures/tau/recorded-traces-2026-12-23.tar.xz") as archive:
        for member in archive:
            if member.name.endswith("trace.jsonl") and (handle := archive.extractfile(member)):
                run_ids.add(json.loads(handle.readline())["run_id"])
    assert len(queue) == 100
    assert set(queue) <= run_ids
