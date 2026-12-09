"""The τ²-bench results site and README table (SPEC-results-site.md).

Builds the site from recorded files only: the metrics report, traces and their recordings, and,
when present, assertion results and the gate against the committed baseline.

Each page is a small HTML shell that embeds its own data as JSON and loads one prebuilt Astryx
bundle (`static/tau_site/`, built from `site-app/`). The bundle renders the data as text, never
as markup, because everything shown came from recorded model output; the JSON is escaped so no
value can close the script element that holds it.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup
from pydantic import BaseModel, ConfigDict

from tripwire.assertions.tau import AssertionReport, EpisodeAssertions
from tripwire.core import TraceReader
from tripwire.judge.policy import EpisodeRef, Turn, episode_turns
from tripwire.llm.cassettes import CassetteStore
from tripwire.metrics.passk import ALL_DOMAINS, GroupMetrics, MetricsReport
from tripwire.report.tau_gate import TauGateResult, evaluate_tau_gate

_TEMPLATES = Path(__file__).parent / "templates"
_ASSETS = Path(__file__).parent / "static" / "tau_site"
ASSET_FILES = ("tau-site.js", "tau-site.css")
README_START = "<!-- tau-results:start -->"
README_END = "<!-- tau-results:end -->"


class TrialCell(BaseModel):
    model_config = ConfigDict(frozen=True)

    trial: int
    succeeded: bool
    href: str


class TaskRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    domain: str
    task_id: str
    trials: list[TrialCell]


class ConfigSection(BaseModel):
    model_config = ConfigDict(frozen=True)

    config: str
    tasks: list[TaskRow]


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader(_TEMPLATES),
        autoescape=select_autoescape(["html", "j2"], default_for_string=True),
    )
    env.filters["fmt"] = _fmt
    return env


def _sections(episodes: list[EpisodeRef]) -> list[ConfigSection]:
    by_config: dict[str, dict[tuple[str, str], list[EpisodeRef]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for episode in episodes:
        by_config[episode.config][(episode.domain, episode.task_id)].append(episode)
    sections = []
    for config in sorted(by_config):
        rows = []
        for (domain, task_id), members in sorted(
            by_config[config].items(), key=lambda item: (item[0][0], _int_key(item[0][1]))
        ):
            rows.append(
                TaskRow(
                    domain=domain,
                    task_id=task_id,
                    trials=[
                        TrialCell(
                            trial=e.trial,
                            succeeded=e.succeeded,
                            href=f"episodes/{e.run_id}.html",
                        )
                        for e in sorted(members, key=lambda e: e.trial)
                    ],
                )
            )
        sections.append(
            ConfigSection(config=config, tasks=rows)
        )
    return sections


def _int_key(task_id: str) -> tuple[int, str]:
    return (int(task_id), "") if task_id.isdigit() else (1 << 30, task_id)


def gate_results(
    metrics: MetricsReport, baseline: MetricsReport | None
) -> dict[str, TauGateResult]:
    """Every config in `metrics` gated against the baseline config of `baseline`."""
    if baseline is None:
        return {}
    configs = sorted({t.config for t in metrics.tasks})
    return {
        config: evaluate_tau_gate(baseline, metrics, candidate_config=config) for config in configs
    }


def _page_json(data: dict[str, Any]) -> Markup:
    """JSON safe inside <script type="application/json">: `<`, `>` and `&` become \\u escapes,
    so recorded text such as `</script>` can never end the element early."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return Markup(text)


def _index_data(
    groups: list[GroupMetrics], gates: dict[str, TauGateResult], sections: list[ConfigSection]
) -> dict[str, Any]:
    rows = []
    for g in groups:
        gate = gates.get(g.config)
        rows.append(
            {
                "config": g.config,
                "agent_model": g.agent_model,
                "tasks": g.tasks,
                "episodes": g.episodes,
                "pass_k": {str(k): v for k, v in g.pass_k.items()},
                "pass_k_tasks": {str(k): v for k, v in g.pass_k_tasks.items()},
                "mean_agent_tokens_per_task": g.mean_agent_tokens_per_task,
                "p95_agent_call_latency_ms": g.p95_agent_call_latency_ms,
                "gate": None
                if gate is None
                else {
                    "passed": gate.passed,
                    "violations": [
                        {"check": v.check, "delta": v.delta, "detail": v.detail}
                        for v in gate.violations
                    ],
                },
            }
        )
    return {
        "page": "index",
        "has_gates": bool(gates),
        "groups": rows,
        "sections": [section.model_dump(mode="json") for section in sections],
    }


def _episode_data(
    episode: EpisodeRef, turns: list[Turn], checks: EpisodeAssertions | None
) -> dict[str, Any]:
    return {
        "page": "episode",
        "index_href": "../index.html",
        "episode": {
            "run_id": episode.run_id,
            "config": episode.config,
            "domain": episode.domain,
            "task_id": episode.task_id,
            "trial": episode.trial,
            "reward": episode.reward,
            "succeeded": episode.succeeded,
        },
        "checks": None
        if checks is None
        else {
            "total": len(checks.results),
            "failed": [
                {"assertion_id": r.assertion_id, "expected": r.expected, "actual": r.actual}
                for r in checks.failed
            ],
        },
        "turns": [turn.model_dump(mode="json") for turn in turns],
    }


def build_site(
    *,
    out_dir: Path,
    metrics: MetricsReport,
    episodes: list[EpisodeRef],
    cassettes: CassetteStore,
    assertions: AssertionReport | None = None,
    baseline: MetricsReport | None = None,
) -> list[Path]:
    """Write `index.html`, one page per episode, and the shared `assets/`; return the pages."""
    env = _env()
    page = env.get_template("tau_page.html.j2")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "episodes").mkdir(exist_ok=True)
    (out_dir / "assets").mkdir(exist_ok=True)
    for name in ASSET_FILES:
        source = _ASSETS / name
        if not source.is_file():
            raise FileNotFoundError(
                f"{source} is missing; build it with `npm ci && npm run build` in site-app/"
            )
        shutil.copyfile(source, out_dir / "assets" / name)

    gates = gate_results(metrics, baseline)
    groups = [g for g in metrics.groups if g.domain == ALL_DOMAINS]
    index = out_dir / "index.html"
    index.write_text(
        page.render(
            title="TripWire τ²-bench results",
            assets="assets",
            data=_page_json(_index_data(groups, gates, _sections(episodes))),
        ),
        encoding="utf-8",
    )
    written = [index]
    by_key: dict[tuple[str, str, str, int], EpisodeAssertions] = {}
    if assertions is not None:
        by_key = {(e.config, e.domain, e.task_id, e.trial): e for e in assertions.episodes}
    for episode in episodes:
        _, spans = TraceReader.load(Path(episode.trace_path))
        turns: list[Turn] = episode_turns(spans, cassettes)
        checks = by_key.get((episode.config, episode.domain, episode.task_id, episode.trial))
        path = out_dir / "episodes" / f"{episode.run_id}.html"
        path.write_text(
            page.render(
                title=f"{episode.domain}/{episode.task_id}, trial {episode.trial}",
                assets="../assets",
                data=_page_json(_episode_data(episode, turns, checks)),
            ),
            encoding="utf-8",
        )
        written.append(path)
    return written


def readme_block(metrics: MetricsReport, baseline_config: str = "baseline") -> str:
    """The README results table and badge, between the start and end markers."""
    groups = [g for g in metrics.groups if g.domain == ALL_DOMAINS]
    lines = [
        README_START,
        "",
        "| Config | Agent model | Tasks | Episodes | pass^1 | pass^2 | pass^4 "
        "| Agent tokens/task |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for g in groups:
        lines.append(
            f"| {g.config} | `{g.agent_model}` | {g.tasks} | {g.episodes} | "
            f"{_fmt(g.pass_k.get(1))} | {_fmt(g.pass_k.get(2))} | {_fmt(g.pass_k.get(4))} | "
            f"{g.mean_agent_tokens_per_task:,.0f} |"
        )
    base = next((g for g in groups if g.config == baseline_config), None)
    if base is not None and base.pass_k.get(4) is not None:
        value = f"{base.pass_k[4]:.2f}"
        badge = f"https://img.shields.io/badge/%CF%84%C2%B2--bench_pass%5E4-{value}-blue"
        lines += ["", f"![τ²-bench pass^4: {value}]({badge})"]
    lines += [
        "",
        "τ²-bench retail and airline, 10 gate tasks, simulated user on a local model "
        "(not comparable to the τ²-bench leaderboard). Spend: $0.",
        "",
        README_END,
    ]
    return "\n".join(lines)


def update_readme(readme: Path, block: str) -> bool:
    """Replace the marked block in `readme`; return whether the file changed. Raises if the
    markers are missing, rather than appending somewhere unexpected."""
    text = readme.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(README_START) + r".*?" + re.escape(README_END), re.DOTALL)
    if not pattern.search(text):
        raise ValueError(f"{readme} has no {README_START} ... {README_END} block")
    updated = pattern.sub(lambda _: block, text, count=1)
    if updated == text:
        return False
    readme.write_text(updated, encoding="utf-8")
    return True
