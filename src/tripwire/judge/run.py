"""Judge episodes with DeepSeek, under a spend ledger.

The judge is the same model family as the agent, so it may share the agent's blind spots. It is not
calibrated until 100 hand labels exist, and nothing blocks on it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from tripwire.bench.quota import DEFAULT_PROVIDERS, make_client
from tripwire.core.records import RunRecord
from tripwire.core.store import TraceWriter, load_trace
from tripwire.judge.policy import (
    TAU_RUBRIC_VERSION,
    PolicyVerdict,
    judge_episode,
    policy_text,
    render_episode,
)
from tripwire.llm.gateway import CassetteStore, ModelGateway, Record, SpendGuard

if TYPE_CHECKING:
    from openai import OpenAI

    from tripwire.report.canary import FailedEpisode

JUDGE_MODEL = "deepseek-flash"


def judge_one(  # noqa: PLR0913 - each argument is a distinct input
    *,
    trace: Path,
    cassettes: Path,
    judge_cassettes: Path,
    spend: SpendGuard,
    data: Path,
    client: OpenAI,
    writer: TraceWriter,
    run_id: str,
) -> PolicyVerdict:
    run, spans = load_trace(trace)
    gateway = ModelGateway(
        run_id=run_id,
        writer=writer,
        mode=Record(client, None, spend),
        cassettes=CassetteStore(judge_cassettes),
    )
    return judge_episode(
        gateway=gateway,
        model=JUDGE_MODEL,
        domain_policy=policy_text(data, str(run.domain)),
        rendered_episode=render_episode(spans, CassetteStore(cassettes)),
        json_object=True,
    )


def open_writer(path: Path, run_id: str) -> TraceWriter:
    writer = TraceWriter(path)
    writer.write_run(
        RunRecord(
            run_id=run_id,
            agent_name="tau-policy-judge",
            model=JUDGE_MODEL,
            prompt_hash=TAU_RUBRIC_VERSION,
            harness_version="0.1.0",
            llm_mode="record",
            started_at=datetime.now(UTC),
        )
    )
    return writer


def explain(
    episodes: list[FailedEpisode],
    directory: Path,
    spend: SpendGuard,
    data: Path,
    client: OpenAI | None = None,
) -> list[FailedEpisode]:
    """Fill in each episode's judge reading. A cap, a missing key or a bad answer leaves it saying
    why, and changes nothing else. `client` replaces the DeepSeek client, so an offline run can
    stub the judge."""
    if not episodes:
        return []
    traces = {load_trace(p)[0].run_id: p for p in (directory / "scored").rglob("trace.jsonl")}
    out = []
    with open_writer(directory / "judge" / "trace.jsonl", "explain") as writer:
        for episode in episodes:
            try:
                verdict = judge_one(
                    trace=traces[episode.run_id],
                    cassettes=directory / "cassettes" / "scored",
                    judge_cassettes=directory / "judge" / "cassettes",
                    spend=spend,
                    data=data,
                    client=client or make_client(DEFAULT_PROVIDERS["deepseek"]),
                    writer=writer,
                    run_id="explain",
                )
                note = (
                    f"policy violation {verdict.policy_violation}: "
                    f"{verdict.policy_violation_rationale}"
                )
            except Exception as exc:  # noqa: BLE001 - advice only
                note = f"not run ({type(exc).__name__})"
            out.append(episode.model_copy(update={"judge": note}))
    return out
