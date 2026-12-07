"""The 5-episode pilot report (SPEC-tau-adapter.md success criterion 6).

Measures, per episode, the agent's and the simulated user's model calls and tokens and the wall
time, then projects how many days the full 200-episode recording plan needs at the configured
free-tier quotas. No larger run should start before this report exists.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from tripwire.bench.quota import ProviderConfig
from tripwire.bench.suite import EpisodeKey, TauConfigFile
from tripwire.core import AgentRunSpan, ModelCallSpan, TraceReader
from tripwire.cost.rollup import rollup

# SPEC-tau-adapter.md § Recording plan: episodes per config (10 tasks x trials).
RECORDING_PLAN: Mapping[str, int] = {
    "baseline": 80,
    "prompt_edit": 40,
    "tool_desc_removed": 40,
    "model_swap": 40,
}


class EpisodeMeasure(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: EpisodeKey
    outcome: str | None
    reward: float | None
    agent_calls: int
    user_calls: int
    agent_tokens: int
    user_tokens: int
    wall_ms: int


def measure(key: EpisodeKey, trace_path: Path) -> EpisodeMeasure:
    run, spans = TraceReader.load(trace_path)
    totals = rollup(run.run_id, spans)
    model_calls = [s for s in spans if isinstance(s, ModelCallSpan)]
    root = next(s for s in spans if isinstance(s, AgentRunSpan))
    return EpisodeMeasure(
        key=key,
        outcome=run.outcome,
        reward=run.reward,
        # Every attempt counts, failed ones included: each one used a request of quota.
        agent_calls=sum(s.role == "agent" for s in model_calls),
        user_calls=sum(s.role == "user_sim" for s in model_calls),
        agent_tokens=totals.agent_tokens,
        user_tokens=totals.user_sim_tokens,
        wall_ms=root.latency_ms,
    )


class ProviderProjection(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    configs: list[str]
    episodes: int
    agent_calls: int
    requests_per_day: int | None
    days: int | None  # None: no daily cap


def project(
    *,
    mean_agent_calls: float,
    config_file: TauConfigFile,
    providers: Mapping[str, ProviderConfig],
    plan: Mapping[str, int] = RECORDING_PLAN,
) -> list[ProviderProjection]:
    """Days to record the plan, per agent provider. Providers record in parallel, so the plan
    takes as long as the slowest one. Assumes every config needs the baseline's mean calls per
    episode; the model-swap model may differ, which its first day of recording will show."""
    by_provider: dict[str, list[str]] = {}
    for name in plan:
        by_provider.setdefault(config_file.configs[name].provider, []).append(name)
    projections = []
    for provider, names in sorted(by_provider.items()):
        episodes = sum(plan[n] for n in names)
        calls = math.ceil(episodes * mean_agent_calls)
        per_day = providers[provider].requests_per_day
        projections.append(
            ProviderProjection(
                provider=provider,
                configs=names,
                episodes=episodes,
                agent_calls=calls,
                requests_per_day=per_day,
                days=None if per_day is None else math.ceil(calls / per_day),
            )
        )
    return projections


def _mean(values: list[int]) -> float:
    return sum(values) / len(values) if values else 0.0


def render_report(
    *,
    measures: list[EpisodeMeasure],
    projections: list[ProviderProjection],
    agent_model: str,
    agent_provider: str,
    user_model: str,
    user_provider: str,
    today: date,
) -> str:
    lines = [
        "# τ²-bench pilot",
        "",
        f"Date: {today.isoformat()}. Config: `baseline`, trial 1. Agent: `{agent_model}` "
        f"({agent_provider}). Simulated user: `{user_model}` ({user_provider}).",
        "",
        "Written by `tripwire tau pilot` (SPEC-tau-adapter.md, success criterion 6). Spend: $0;",
        "every call used a free tier or a local model.",
        "",
        "## Episodes",
        "",
        "| Task | Outcome | Reward | Agent calls | User calls | Agent tokens | User tokens "
        "| Wall time (s) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for m in measures:
        reward = "—" if m.reward is None else f"{m.reward:g}"
        lines.append(
            f"| {m.key.domain}/{m.key.task_id} | {m.outcome} | {reward} | {m.agent_calls} "
            f"| {m.user_calls} | {m.agent_tokens} | {m.user_tokens} | {m.wall_ms / 1000:.1f} |"
        )
    mean_agent = _mean([m.agent_calls for m in measures])
    lines += [
        "",
        f"Mean per episode: {mean_agent:.1f} agent calls, "
        f"{_mean([m.user_calls for m in measures]):.1f} user calls, "
        f"{_mean([m.agent_tokens for m in measures]):.0f} agent tokens, "
        f"{_mean([m.user_tokens for m in measures]):.0f} user tokens, "
        f"{_mean([m.wall_ms for m in measures]) / 1000:.1f} s.",
        "",
        "## Projection for the 200-episode plan",
        "",
        "Agent calls only: the simulated user runs locally and uses no quota. Providers record in",
        "parallel, so the plan takes as long as the slowest provider.",
        "",
        "| Agent provider | Configs | Episodes | Agent calls | Requests/day | Days |",
        "|---|---|---|---|---|---|",
    ]
    for p in projections:
        per_day = "no cap" if p.requests_per_day is None else str(p.requests_per_day)
        days = "—" if p.days is None else str(p.days)
        lines.append(
            f"| {p.provider} | {', '.join(p.configs)} | {p.episodes} | {p.agent_calls} "
            f"| {per_day} | {days} |"
        )
    capped = [p.days for p in projections if p.days is not None]
    if capped:
        lines += ["", f"Estimated recording time: {max(capped)} days."]
    lines += [
        "",
        "## Still to record here by hand",
        "",
        "- Agent and user model ids chosen, and why (SPEC open question 3).",
        "- Gemini 3 temperature guidance: doc URL, date, and the value used for `model_swap`.",
        "- Gemini free-tier limit confirmed on the AI Studio rate-limit page, with date.",
        "",
    ]
    return "\n".join(lines)
