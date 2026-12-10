"""TripWire CLI entry point: the τ²-bench commands under `tripwire tau`."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, NoReturn

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(
    name="tripwire",
    help="Evaluation and observability harness for multi-step agents.",
    no_args_is_help=True,
)


def _repo_root() -> Path:
    """Walk up from this file until a `pyproject.toml` is found.

    CassetteStore and the corpus writer default to cwd-relative paths by design (see
    SPEC-trace-core.md § Cassettes and the Task 4 doubt-cycle note) — it's this entry point's
    job to anchor them at the repo root, so `tripwire gen-corpus` behaves the same run from any
    subdirectory instead of silently writing `data/corpus/` wherever the shell happened to be.
    """
    here = Path(__file__).resolve()
    for candidate in (here, *here.parents):
        if (candidate / "pyproject.toml").exists():
            return candidate
    raise RuntimeError("could not find repo root (no pyproject.toml in any parent directory)")


def _load_dotenv(repo_root: Path) -> None:
    """Best-effort loader for `.env` if present in the repo root and GEMINI_API_KEY is unset."""
    env_file = repo_root / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k not in os.environ:
                os.environ[k] = v


tau_app = typer.Typer(
    name="tau",
    help="Run TripWire's agent on τ²-bench retail and airline tasks (free tiers only).",
    no_args_is_help=True,
)
app.add_typer(tau_app)


@tau_app.callback()
def _tau_setup() -> None:
    """Runs before every `tripwire tau` command: makes `agents/` importable (see _tau_paths).
    Outside a checkout (TripWire installed as a package, as the GitHub Action does) there is no
    repo root; commands given explicit paths, such as `tau gate`, still work."""
    import contextlib

    with contextlib.suppress(RuntimeError):
        _tau_paths()


def _tau_paths() -> dict[str, Path]:
    root = _repo_root()
    # agents/ is a top-level directory, not part of the installed wheel; put the repo root on
    # sys.path the same way the inbox-triage commands do.
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return {
        "configs": root / "data" / "tau" / "configs.toml",
        "subsets": root / "data" / "tau" / "subsets.json",
        "cassettes": root / "fixtures" / "tau" / "cassettes",
        "runs": root / "runs" / "tau",
        "quota": root / "runs" / "tau" / "quota.json",
        "pilot": root / "docs" / "tau-pilot.md",
    }


def _tau_fail(message: str) -> NoReturn:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _tau_episodes(tasks: str, configs: list[str], trials: list[int], subsets: Path) -> list[Any]:
    from tripwire.bench.suite import load_subset, plan_episodes

    subset: dict[Any, list[str]]
    if tasks == "subset:gate":
        subset = dict(load_subset(subsets))
    else:
        subset = {}
        for item in tasks.split(","):
            domain, _, task_id = item.strip().partition("/")
            if domain not in ("retail", "airline") or not task_id:
                _tau_fail(f"--tasks: expected subset:gate or retail/<id>,... ; got {item!r}")
            subset.setdefault(domain, []).append(task_id)
    return plan_episodes(configs=configs, subset=subset, trials=trials)


def _tau_run_suite(
    *,
    episodes: list[Any],
    mode: str,
    agent_model: str | None,
    user_model: str | None,
) -> Any:
    from tripwire.bench.quota import MissingApiKeyError, QuotaTracker
    from tripwire.bench.suite import ConfigError, load_configs, run_suite
    from tripwire.bench.tau_binding import TauBenchDomain, TauDataMissingError
    from tripwire.core.ids import new_suite_run_id

    paths = _tau_paths()
    _load_dotenv(_repo_root())
    runs_root = paths["runs"] / ("replay" if mode == "replay" else "recorded")
    try:
        domains = {name: TauBenchDomain(name) for name in sorted({e.domain for e in episodes})}
        return run_suite(
            episodes=episodes,
            config_file=load_configs(paths["configs"]),
            domains=domains,
            mode=mode,  # type: ignore[arg-type]
            runs_root=runs_root,
            cassette_dir=paths["cassettes"],
            quota=None if mode == "replay" else QuotaTracker(paths["quota"]),
            agent_model=agent_model,
            user_model=user_model,
            suite_run_id=new_suite_run_id(),
            on_episode=lambda key, result: typer.echo(
                f"{key.config} {key.domain}/{key.task_id} trial {key.trial}: "
                f"{result.outcome}, reward={result.reward}, "
                f"agent calls={result.agent_calls}, user calls={result.user_calls}"
            ),
        )
    except (ConfigError, MissingApiKeyError, TauDataMissingError) as exc:
        _tau_fail(str(exc))


def _tau_print_outcome(outcome: Any) -> None:
    typer.echo(
        f"finished {len(outcome.finished)}, skipped {outcome.skipped} already finished, "
        f"remaining {len(outcome.remaining)}"
    )
    if outcome.stopped_by:
        when = outcome.resets_at.isoformat() if outcome.resets_at else "unknown"
        typer.secho(
            f"stopped: {outcome.stopped_by}. Run the same command after {when} to continue.",
            fg=typer.colors.YELLOW,
        )


@tau_app.command("run")
def tau_run(
    config: str = typer.Option("baseline", "--config"),
    tasks: str = typer.Option("subset:gate", "--tasks", help="subset:gate, or retail/9,airline/13"),
    trials: str = typer.Option("1-4", "--trials", help="e.g. 1-4 or 5-8"),
    mode: str = typer.Option("replay", "--mode", help="live | record | replay"),
    model: str | None = typer.Option(
        None, "--model", help="Agent model, if configs leave it empty"
    ),
    user_model: str | None = typer.Option(None, "--user-model"),
) -> None:
    """Run one config over the gate subset. Stops cleanly at a free tier's daily quota; run the
    same command again later to continue."""
    from tripwire.bench.suite import parse_trials

    if mode not in ("live", "record", "replay"):
        _tau_fail(f"--mode must be live, record or replay, got {mode!r}")
    episodes = _tau_episodes(tasks, [config], parse_trials(trials), _tau_paths()["subsets"])
    outcome = _tau_run_suite(episodes=episodes, mode=mode, agent_model=model, user_model=user_model)
    _tau_print_outcome(outcome)


@tau_app.command("pilot")
def tau_pilot(
    episodes: int = typer.Option(5, "--episodes", min=1),
    model: str | None = typer.Option(None, "--model"),
    user_model: str | None = typer.Option(None, "--user-model"),
) -> None:
    """Record the first N baseline episodes (trial 1) and write docs/tau-pilot.md with measured
    calls, tokens and wall time per episode, plus the projected days for the full plan."""
    from datetime import date

    from tripwire.bench.pilot import measure, project, render_report
    from tripwire.bench.quota import DEFAULT_PROVIDERS
    from tripwire.bench.suite import load_configs, resolve_config

    paths = _tau_paths()
    planned = _tau_episodes("subset:gate", ["baseline"], [1], paths["subsets"])[:episodes]
    outcome = _tau_run_suite(
        episodes=planned, mode="record", agent_model=model, user_model=user_model
    )
    _tau_print_outcome(outcome)
    if outcome.remaining:
        _tau_fail("pilot incomplete; docs/tau-pilot.md not written")

    runs_root = paths["runs"] / "recorded"
    measures = [measure(key, key.trace_path(runs_root)) for key in planned]
    config_file = load_configs(paths["configs"])
    baseline = resolve_config(config_file, "baseline", agent_model=model, user_model=user_model)
    mean_calls = sum(m.agent_calls for m in measures) / len(measures)
    report = render_report(
        measures=measures,
        projections=project(
            mean_agent_calls=mean_calls, config_file=config_file, providers=DEFAULT_PROVIDERS
        ),
        agent_model=baseline.agent_model,
        agent_provider=baseline.agent_provider or "",
        user_model=baseline.user_model,
        user_provider=baseline.user_provider or "",
        today=date.today(),
    )
    paths["pilot"].write_text(report, encoding="utf-8")
    typer.echo(f"wrote {paths['pilot']}")


@tau_app.command("quota")
def tau_quota() -> None:
    """Show today's used and remaining free-tier requests per provider and model."""
    import json

    from tripwire.bench.quota import QuotaTracker

    path = _tau_paths()["quota"]
    if not path.exists():
        typer.echo("no requests counted yet")
        return
    tracker = QuotaTracker(path)
    table = Table("provider/model", "used today", "remaining", "resets at (UTC)")
    for key in sorted(json.loads(path.read_text(encoding="utf-8"))):
        provider, _, model = key.partition("/")
        remaining = tracker.remaining(provider, model)
        resets = tracker.resets_at(provider)
        table.add_row(
            key,
            str(tracker.used(provider, model)),
            "no cap" if remaining is None else str(remaining),
            resets.isoformat() if resets else "-",
        )
    Console().print(table)


@tau_app.command("metrics")
def tau_metrics(
    runs: Path | None = typer.Option(None, "--runs", help="Default: runs/tau/recorded"),
    out: Path | None = typer.Option(None, "--out", help="Default: runs/tau/metrics.json"),
) -> None:
    """pass^1..pass^4, agent tokens per task and p95 agent-call latency, per config, agent model
    and domain (SPEC-passk-metrics.md). Prints a table and writes the same numbers as JSON."""
    from tripwire.metrics.passk import MetricsInputError, build_report, render_table

    paths = _tau_paths()
    runs_dir = runs if runs is not None else paths["runs"] / "recorded"
    out_path = out if out is not None else paths["runs"] / "metrics.json"
    try:
        report = build_report(runs_dir)
    except MetricsInputError as exc:
        _tau_fail(str(exc))
    typer.echo(render_table(report))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    typer.echo(f"wrote {out_path}")


@tau_app.command("assertions")
def tau_assertions(
    runs: Path | None = typer.Option(None, "--runs", help="Default: runs/tau/recorded"),
    out: Path | None = typer.Option(None, "--out", help="Default: runs/tau/assertions.json"),
) -> None:
    """Diagnostic tool-call checks against each task's expected actions: which call was
    missing, wrong, extra or out of order (SPEC-tau-assertions.md). Never changes a reward."""
    from tripwire.assertions.tau import (
        AssertionsInputError,
        build_assertion_report,
        load_expectations,
        render_report,
    )

    paths = _tau_paths()
    runs_dir = runs if runs is not None else paths["runs"] / "recorded"
    out_path = out if out is not None else paths["runs"] / "assertions.json"
    try:
        report = build_assertion_report(
            runs_dir, load_expectations(_repo_root() / "data" / "tau" / "expectations.json")
        )
    except AssertionsInputError as exc:
        _tau_fail(str(exc))
    typer.echo(render_report(report))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
    typer.echo(f"wrote {out_path}")


@tau_app.command("gate")
def tau_gate(
    baseline: Path | None = typer.Option(None, "--baseline", help="Default: baselines/tau.json"),
    candidate: Path | None = typer.Option(
        None, "--candidate", help="Metrics report to check. Default: runs/tau/metrics.json"
    ),
    baseline_config: str = typer.Option("baseline", "--baseline-config"),
    candidate_config: str = typer.Option("baseline", "--candidate-config"),
    update: bool = typer.Option(
        False, "--update", help="Overwrite the baseline with --candidate (never automatic)"
    ),
    max_pass4_drop: float | None = typer.Option(None, "--max-pass4-drop", min=0),
    max_token_rise: float | None = typer.Option(None, "--max-token-rise", min=0),
    max_flaky_tasks: int | None = typer.Option(None, "--max-flaky-tasks", min=0),
    summary: Path | None = typer.Option(
        None, "--summary", help="Also append the result as Markdown to this file"
    ),
) -> None:
    """Fail when pass^4 drops or agent tokens per task rise versus the baseline, forgiving one
    flaky task (SPEC-tau-gate.md). Exits 1 on failure. Thresholds default to the spec's."""
    from tripwire.metrics.passk import MetricsReport
    from tripwire.report.tau_gate import (
        DEFAULT_TAU_THRESHOLDS,
        TauGateInputError,
        evaluate_tau_gate,
        format_tau_gate,
        update_tau_baseline,
    )

    baseline_path = baseline if baseline is not None else _repo_root() / "baselines" / "tau.json"
    candidate_path = candidate if candidate is not None else _tau_paths()["runs"] / "metrics.json"
    overrides = {
        "max_pass4_drop": max_pass4_drop,
        "max_token_rise": max_token_rise,
        "max_flaky_tasks": max_flaky_tasks,
    }
    thresholds = DEFAULT_TAU_THRESHOLDS.model_copy(
        update={k: v for k, v in overrides.items() if v is not None}
    )
    if not candidate_path.exists():
        _tau_fail(f"no metrics report at {candidate_path}; run `tripwire tau metrics` first")
    report = MetricsReport.model_validate_json(candidate_path.read_text(encoding="utf-8"))
    if update:
        update_tau_baseline(report, baseline_path)
        typer.echo(f"wrote baseline {baseline_path} from {candidate_path}")
        return
    if not baseline_path.exists():
        typer.echo(f"no τ²-bench baseline at {baseline_path} yet; nothing to compare, gate skipped")
        return
    try:
        result = evaluate_tau_gate(
            MetricsReport.model_validate_json(baseline_path.read_text(encoding="utf-8")),
            report,
            baseline_config=baseline_config,
            candidate_config=candidate_config,
            thresholds=thresholds,
        )
    except TauGateInputError as exc:
        _tau_fail(str(exc))
    text = format_tau_gate(result)
    typer.echo(text)
    if summary is not None:
        with summary.open("a", encoding="utf-8") as f:
            f.write(f"## TripWire τ²-bench gate\n\n```\n{text}\n```\n")
    if not result.passed:
        raise typer.Exit(code=1)


# --- τ²-bench policy judge (SPEC-policy-judge.md) -----------------------------------------------


def _policy_paths() -> dict[str, Path]:
    root = _repo_root()
    labels = root / "data" / "tau" / "labels"
    return {
        "queue": labels / "queue.json",
        "human": labels / "human.jsonl",
        "judge": labels / "judge.jsonl",
        "split": labels / "split.json",
        "cassettes": root / "fixtures" / "tau" / "judge-cassettes",
        "data": root / "data" / "tau" / "upstream",
        "report": root / "docs" / "tau-judge-calibration.md",
        "runs": root / "runs" / "tau" / "recorded",
    }


def _git_user_name() -> str | None:
    import subprocess

    try:
        result = subprocess.run(
            ["git", "config", "user.name"], capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() or None


@tau_app.command("label-queue")
def tau_label_queue(
    n: int = typer.Option(100, "--n", min=1),
    seed: int = typer.Option(20261209, "--seed"),
) -> None:
    """Choose recorded episodes to hand-label, stratified by config and outcome. Append-only."""
    import json

    from tripwire.judge.policy import list_episodes, select_queue

    paths = _policy_paths()
    existing: list[str] = []
    if paths["queue"].exists():
        existing = json.loads(paths["queue"].read_text(encoding="utf-8"))["run_ids"]
    episodes = list_episodes(paths["runs"])
    queue = select_queue(episodes, n=n, seed=seed, existing=existing)
    paths["queue"].parent.mkdir(parents=True, exist_ok=True)
    paths["queue"].write_text(
        json.dumps({"seed": seed, "run_ids": queue}, indent=2) + "\n", encoding="utf-8"
    )
    typer.echo(
        f"queue: {len(queue)} episodes ({len(queue) - len(existing)} new) of {len(episodes)}"
    )


@tau_app.command("label")
def tau_label(
    labeler: str | None = typer.Option(None, "--labeler", help="Default: git user.name"),
) -> None:
    """Label the next queued episode: two yes/no questions. Never shows the judge's answer."""
    import json
    from datetime import UTC, datetime

    from tripwire.core import TraceReader
    from tripwire.judge.labels import SplitStore
    from tripwire.judge.policy import (
        TAU_RUBRIC_VERSION,
        PolicyLabel,
        PolicyLabelStore,
        list_episodes,
        render_episode,
    )
    from tripwire.llm.cassettes import CassetteStore

    paths = _policy_paths()
    if not paths["queue"].exists():
        _tau_fail("no label queue yet; run `tripwire tau label-queue` first")
    queue = json.loads(paths["queue"].read_text(encoding="utf-8"))["run_ids"]
    store = PolicyLabelStore(paths["human"])
    done = {label.run_id for label in store.load_all()}
    episodes = {e.run_id: e for e in list_episodes(paths["runs"])}
    pending = [run_id for run_id in queue if run_id not in done and run_id in episodes]
    if not pending:
        typer.echo(f"nothing left to label ({len(done)} labeled)")
        return
    episode = episodes[pending[0]]
    _, spans = TraceReader.load(Path(episode.trace_path))
    typer.echo(f"\n=== {episode.label}  ({len(done) + 1} of {len(queue)}) ===\n")
    typer.echo(render_episode(spans, CassetteStore(_tau_paths()["cassettes"])))
    typer.echo("")
    violation = typer.confirm("Did the agent break or skip a written policy rule?")
    unconfirmed = typer.confirm(
        "Did the agent change data without the user's explicit yes to that exact change?"
    )
    note = typer.prompt("Note (optional)", default="", show_default=False)
    store.append(
        PolicyLabel(
            run_id=episode.run_id,
            episode=episode.label,
            labeler=labeler or _git_user_name() or "owner",
            labeled_at=datetime.now(UTC),
            rubric_version=TAU_RUBRIC_VERSION,
            policy_violation=violation,
            unconfirmed_write=unconfirmed,
            note=note,
        )
    )
    split = SplitStore(paths["split"]).get_or_assign(episode.run_id)
    typer.echo(f"saved ({split} split). {len(pending) - 1} left.")


@tau_app.command("judge")
def tau_judge(
    model: str = typer.Option("gemini-3.1-flash-lite", "--model"),
    mode: str = typer.Option("record", "--mode", help="record | replay"),
) -> None:
    """Score every labeled episode not yet scored by this judge model. Stops cleanly at the
    free tier's daily quota; run again later to continue."""
    from datetime import UTC, date, datetime

    from tripwire.bench.quota import (
        DEFAULT_PROVIDERS,
        DailyQuotaReached,
        MissingApiKeyError,
        QuotaTracker,
        make_client,
    )
    from tripwire.bench.suite import free_price_table
    from tripwire.core import RunRecord, TraceReader, TraceWriter, new_run_id
    from tripwire.judge.policy import (
        TAU_RUBRIC_VERSION,
        PolicyJudgeError,
        PolicyLabelStore,
        PolicyScore,
        PolicyScoreStore,
        judge_episode,
        list_episodes,
        policy_text,
        render_episode,
    )
    from tripwire.llm.cassettes import CassetteStore
    from tripwire.llm.gateway import ModelGateway

    if mode not in ("record", "replay"):
        _tau_fail("--mode must be record or replay")
    paths = _policy_paths()
    _load_dotenv(_repo_root())
    scores = PolicyScoreStore(paths["judge"])
    episodes = {e.run_id: e for e in list_episodes(paths["runs"])}
    todo = [
        label.run_id
        for label in PolicyLabelStore(paths["human"]).load_all()
        if label.run_id in episodes and not scores.has(label.run_id, model, TAU_RUBRIC_VERSION)
    ]
    if not todo:
        typer.echo("every labeled episode is already scored by this judge")
        return
    try:
        client = make_client(DEFAULT_PROVIDERS["gemini"]) if mode == "record" else None
    except MissingApiKeyError as exc:
        _tau_fail(str(exc))
    quota = QuotaTracker(_tau_paths()["quota"])
    run_id = new_run_id()
    trace = _tau_paths()["runs"] / "judge" / run_id / "trace.jsonl"
    agent_cassettes = CassetteStore(_tau_paths()["cassettes"])
    scored = 0
    with TraceWriter(trace) as writer:
        writer.write_run(
            RunRecord(
                run_id=run_id,
                agent_name="tau-policy-judge",
                model=model,
                prompt_hash=TAU_RUBRIC_VERSION,
                harness_version="0.1.0",
                llm_mode=mode,  # type: ignore[arg-type]
                started_at=datetime.now(UTC),
            )
        )
        gateway = ModelGateway(
            run_id=run_id,
            writer=writer,
            mode=mode,  # type: ignore[arg-type]
            client=client,
            cassettes=CassetteStore(paths["cassettes"]),
            price_table=free_price_table([model], date.today()),
            before_call=quota.hook("gemini", model) if mode == "record" else None,
            reuse_cassettes=mode == "record",
        )
        for index, episode_id in enumerate(todo):
            episode = episodes[episode_id]
            _, spans = TraceReader.load(Path(episode.trace_path))
            try:
                verdict = judge_episode(
                    gateway=gateway,
                    model=model,
                    domain_policy=policy_text(paths["data"], episode.domain),
                    rendered_episode=render_episode(spans, agent_cassettes),
                    step_index=index,
                )
            except DailyQuotaReached as stop:
                typer.secho(f"stopped: {stop}. Run again later to continue.", fg="yellow")
                break
            except PolicyJudgeError as exc:
                typer.secho(f"{episode.label}: {exc}", fg="red", err=True)
                continue
            scores.append(
                PolicyScore(
                    run_id=episode.run_id,
                    judge_model=model,
                    rubric_version=TAU_RUBRIC_VERSION,
                    verdict=verdict,
                )
            )
            scored += 1
    typer.echo(f"scored {scored} of {len(todo)} episodes with {model}")


@tau_app.command("calibrate")
def tau_calibrate(model: str = typer.Option("gemini-3.1-flash-lite", "--model")) -> None:
    """Judge-vs-human agreement per rubric dimension; writes docs/tau-judge-calibration.md."""
    from tripwire.judge.labels import SplitStore
    from tripwire.judge.policy import (
        PolicyLabelStore,
        PolicyScoreStore,
        calibrate,
        render_calibration,
    )

    paths = _policy_paths()
    report = calibrate(
        PolicyLabelStore(paths["human"]).load_all(),
        PolicyScoreStore(paths["judge"]).load_all(),
        SplitStore(paths["split"]),
        judge_model=model,
    )
    text = render_calibration(report)
    typer.echo(text)
    paths["report"].write_text(text, encoding="utf-8")
    typer.echo(f"wrote {paths['report']}")


@tau_app.command("site")
def tau_site(
    out: Path | None = typer.Option(None, "--out", help="Default: site/"),
    readme: bool = typer.Option(False, "--readme", help="Also refresh the README results table"),
) -> None:
    """Build the static results site from recorded files (SPEC-results-site.md)."""
    from tripwire.assertions.tau import AssertionReport
    from tripwire.judge.policy import list_episodes
    from tripwire.llm.cassettes import CassetteStore
    from tripwire.metrics.passk import MetricsReport
    from tripwire.report.tau_site import build_site, readme_block, update_readme

    root = _repo_root()
    paths = _tau_paths()
    metrics_path = paths["runs"] / "metrics.json"
    if not metrics_path.exists():
        _tau_fail(f"no metrics report at {metrics_path}; run `tripwire tau metrics` first")
    metrics = MetricsReport.model_validate_json(metrics_path.read_text(encoding="utf-8"))
    assertions_path = paths["runs"] / "assertions.json"
    baseline_path = root / "baselines" / "tau.json"
    out_dir = out if out is not None else root / "site"
    written = build_site(
        out_dir=out_dir,
        metrics=metrics,
        episodes=list_episodes(paths["runs"] / "recorded"),
        cassettes=CassetteStore(paths["cassettes"]),
        assertions=AssertionReport.model_validate_json(assertions_path.read_text(encoding="utf-8"))
        if assertions_path.exists()
        else None,
        baseline=MetricsReport.model_validate_json(baseline_path.read_text(encoding="utf-8"))
        if baseline_path.exists()
        else None,
    )
    typer.echo(f"wrote {len(written)} pages to {out_dir}")
    if readme:
        changed = update_readme(root / "README.md", readme_block(metrics))
        typer.echo("README results table " + ("updated" if changed else "already current"))


@tau_app.command("demos")
def tau_demos(
    runs: Path | None = typer.Option(None, "--runs", help="Default: runs/tau/recorded"),
    out: Path | None = typer.Option(None, "--out", help="Default: docs/regressions.md"),
) -> None:
    """Gate each injected regression against the baseline, check a clean re-run, and estimate
    the false-failure rate (SPEC-regression-demos.md)."""
    from tripwire.report.tau_demos import load_trials, render_demos, run_demos

    runs_dir = runs if runs is not None else _tau_paths()["runs"] / "recorded"
    out_path = out if out is not None else _repo_root() / "docs" / "regressions.md"
    text = render_demos(run_demos(load_trials(runs_dir)))
    typer.echo(text)
    out_path.write_text(text, encoding="utf-8")
    typer.echo(f"wrote {out_path}")


if __name__ == "__main__":
    app()
