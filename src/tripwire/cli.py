"""`tripwire`: route a change, replay it, run a capped live canary, check safety.

Every command reads and writes fixed paths under the repo (`Paths`); `gate` also takes explicit
paths so the GitHub Action can run it outside a checkout.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import typer
from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from tripwire.bench.protocol import TauDomain
    from tripwire.bench.suite import TauConfigFile
    from tripwire.cost.budget import SpendLedger
    from tripwire.llm.gateway import Mode
    from tripwire.report.canary import CanaryResult

app = typer.Typer(
    name="tripwire",
    help="A change-aware merge gate for one agent on τ²-bench: replay lane and live canary.",
    no_args_is_help=True,
)

JUDGE_MODEL = "gemini-3.1-flash-lite"
NO_KEY = "Live canary required. Provide BYOK secret or maintainer approval."


class Paths(BaseModel):
    model_config = ConfigDict(frozen=True)

    root: Path

    @property
    def tau(self) -> Path:
        return self.root / "data" / "tau"

    @property
    def runs(self) -> Path:
        return self.root / "runs" / "tau"

    @property
    def recorded(self) -> Path:
        return self.runs / "recorded"

    @property
    def cassettes(self) -> Path:
        return self.root / "fixtures" / "tau" / "cassettes"

    @property
    def replay_snapshot(self) -> Path:
        return self.root / "baselines" / "replay.json"

    @property
    def canary_baseline(self) -> Path:
        return self.root / "baselines" / "canary.json"

    @property
    def behaviour_baseline(self) -> Path:
        return self.root / "baselines" / "behaviour.json"

    @property
    def request_hash(self) -> Path:
        return self.root / "baselines" / "request.sha256"

    @property
    def labels(self) -> Path:
        return self.tau / "labels"


def _root() -> Path | None:
    return next(
        (p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists()), None
    )


@app.callback()
def _setup() -> None:
    """Before every command: put the repo root on sys.path, since `agents/` is not part of the
    wheel. Outside a checkout (the GitHub Action) there is none, and `gate` with explicit paths
    still works."""
    root = _root()
    if root is not None and str(root) not in sys.path:
        sys.path.insert(0, str(root))


def _paths() -> Paths:
    """The repo root's fixed paths; `.env` fills in any unset variables."""
    root = _root()
    if root is None:
        _fail("not inside a TripWire checkout (no pyproject.toml above this file)")
    env = root / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                os.environ.setdefault(key.strip(), value.strip())
    return Paths(root=root)


def _fail(message: str) -> NoReturn:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code=1)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    typer.echo(f"wrote {path}")


def _refuse_uncapped_or_peak(configs: TauConfigFile, config: str, cap: float | None) -> None:
    """Stop a paid run with no cap, or in peak hours, before a client exists. The gateway refuses
    each such call as well."""
    from tripwire.bench.quota import DEFAULT_PROVIDERS
    from tripwire.bench.suite import resolve_config
    from tripwire.cost.budget import blocked, next_off_peak
    from tripwire.llm.gateway import PAID_HOSTS

    chosen = resolve_config(configs, config)
    used = {chosen.agent_provider, chosen.user_provider}
    urls = [p.base_url for name, p in DEFAULT_PROVIDERS.items() if name in used]
    if not any(host in url for host in PAID_HOSTS for url in urls):
        return
    if cap is None:
        _fail(f"{config} makes paid calls: pass --max-spend. Nothing was called.")
    if blocked(now := _now()):
        again = f"{next_off_peak(now):%a %H:%M} UTC"
        _fail(f"Peak hours: nothing was called. Run again from {again}.")


@app.command()
def run(
    config: str = typer.Option("baseline", "--config"),
    tasks: str = typer.Option("subset:gate", "--tasks", help="subset:gate, or retail/9,airline/13"),
    trials: str = typer.Option("1-4", "--trials", help="e.g. 1-4 or 5-8"),
    mode: str = typer.Option("replay", "--mode", help="live | record | replay"),
    max_spend: float | None = typer.Option(
        None, "--max-spend", min=0, help="Dollars. Required for a paid model in live or record"
    ),
) -> None:
    """Run one config. Stops cleanly at a free tier's daily quota; run it again to continue."""
    from tripwire.bench.protocol import Domain
    from tripwire.bench.quota import MissingApiKeyError, QuotaTracker
    from tripwire.bench.suite import (
        ConfigError,
        load_configs,
        load_subset,
        parse_trials,
        plan_episodes,
        run_suite,
    )
    from tripwire.bench.tau_binding import TauBenchDomain, TauDataMissingError
    from tripwire.cost.budget import SpendLedger
    from tripwire.llm.gateway import GatewayError

    if mode not in ("live", "record", "replay"):
        _fail(f"--mode must be live, record or replay, got {mode!r}")
    paths = _paths()
    subset: dict[Domain, list[str]] = {}
    if tasks == "subset:gate":
        subset = load_subset(paths.tau / "subsets.json")
    else:
        for item in tasks.split(","):
            domain, _, task_id = item.strip().partition("/")
            if domain not in ("retail", "airline") or not task_id:
                _fail(f"--tasks: expected subset:gate or retail/<id>,... ; got {item!r}")
            subset.setdefault(domain, []).append(task_id)  # type: ignore[arg-type]
    episodes = plan_episodes(configs=[config], subset=subset, trials=parse_trials(trials))
    try:
        config_file = load_configs(paths.tau / "configs.toml")
        if mode != "replay":
            _refuse_uncapped_or_peak(config_file, config, max_spend)
        outcome = run_suite(
            episodes=episodes,
            config_file=config_file,
            domains={name: TauBenchDomain(name) for name in sorted({e.domain for e in episodes})},
            mode=mode,  # type: ignore[arg-type]
            runs_root=paths.runs / ("replay" if mode == "replay" else "recorded"),
            cassette_dir=paths.cassettes,
            quota=None if mode == "replay" else QuotaTracker(paths.runs / "quota.json"),
            spend=None
            if max_spend is None
            else SpendLedger(paths.runs / "run-ledger.json", round(max_spend * 1_000_000)),
            on_episode=lambda key, r: typer.echo(
                f"{key.config} {key.domain}/{key.task_id} trial {key.trial}: {r.outcome}, "
                f"reward={r.reward}, agent calls={r.agent_calls}, user calls={r.user_calls}"
            ),
        )
    except (ConfigError, GatewayError, MissingApiKeyError, TauDataMissingError) as exc:
        _fail(str(exc))
    typer.echo(
        f"finished {len(outcome.finished)}, skipped {outcome.skipped} already finished, "
        f"remaining {len(outcome.remaining)}"
    )
    if outcome.stopped_by:
        when = f"after {outcome.resets_at.isoformat()}" if outcome.resets_at else "later"
        typer.secho(f"stopped: {outcome.stopped_by}. Run the same command {when}.", fg="yellow")


def _domains() -> dict[str, TauDomain]:
    from tripwire.bench.tau_binding import TauBenchDomain, TauDataMissingError

    try:
        return {name: TauBenchDomain(name) for name in ("retail", "airline")}
    except TauDataMissingError as exc:
        _fail(str(exc))


def _summarize(text: str, summary: Path | None) -> None:
    from tripwire.core.redact import redact

    text = redact(text)
    typer.echo(text)
    if summary is not None:
        with summary.open("a", encoding="utf-8") as f:
            f.write(text + "\n")


@app.command()
def replay(
    trials: str = typer.Option("1-12", "--trials"),
    update: bool = typer.Option(False, "--update", help="Accept the replay as the new snapshot"),
    summary: Path | None = typer.Option(None, "--summary", help="Also append it as Markdown"),
    runs: Path | None = typer.Option(None, "--runs", help="Scratch directory for the replay"),
) -> None:
    """Replay lane: re-run the recorded baseline and compare every episode with the snapshot.
    Free, no key. Does not catch prompt, tool-description, or model changes."""
    import shutil

    from tripwire.bench.fingerprint import fingerprint
    from tripwire.bench.suite import (
        load_configs,
        load_subset,
        parse_trials,
        plan_episodes,
        run_suite,
    )
    from tripwire.report.replay import ReplaySnapshot, compare, render_replay, take_snapshot
    from tripwire.safety.checks import load_allowlists

    paths = _paths()
    configs, domains = load_configs(paths.tau / "configs.toml"), _domains()
    runs_root = (runs or paths.runs) / "replay-lane"  # deleted below, so never the given dir
    shutil.rmtree(runs_root, ignore_errors=True)
    run_suite(
        episodes=plan_episodes(
            configs=["baseline"],
            subset=load_subset(paths.tau / "subsets.json"),
            trials=parse_trials(trials),
        ),
        config_file=configs,
        domains=domains,
        mode="replay",
        runs_root=runs_root,
        cassette_dir=paths.cassettes,
    )
    actual, unrecorded = take_snapshot(
        runs_root, paths.cassettes, load_allowlists(paths.tau / "tool_allowlist.json")
    )
    if update:
        if unrecorded:
            _fail(f"{len(unrecorded)} episodes are not recorded; run `tripwire run --mode record`")
        _write(paths.replay_snapshot, actual.model_dump_json(indent=1) + "\n")
        _write(paths.request_hash, fingerprint("baseline", configs, domains) + "\n")
        return
    expected = ReplaySnapshot.model_validate_json(paths.replay_snapshot.read_text("utf-8"))
    diff = compare(expected, actual, unrecorded)
    _summarize(render_replay(diff), summary)
    if not diff.passed:
        raise typer.Exit(code=1)


def _git(root: Path, *args: str) -> str | None:
    """Output of a git command, or None when it fails (such as a file absent at a revision)."""
    done = subprocess.run(  # noqa: S603 - fixed program, no shell
        ["git", "-C", str(root), *args],  # noqa: S607 - git from PATH, like every developer tool
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


@app.command()
def route(
    base: str = typer.Option("origin/main", "--base", help="What the change will merge into"),
    head: str = typer.Option("HEAD", "--head"),
    verify: bool = typer.Option(
        False, "--verify", help="Also hash the model requests; exit 1 on a misroute"
    ),
    summary: Path | None = typer.Option(None, "--summary", help="Also append it as Markdown"),
    github_output: Path | None = typer.Option(None, "--github-output"),
) -> None:
    """Which lanes this change needs. With --verify, a replay-only route whose model requests
    differ from the base's is a misroute, and fails. Run --verify on a checkout of --head."""
    from tripwire.router import render_route
    from tripwire.router import route as route_change

    paths = _paths()
    root = paths.root
    fork = (_git(root, "merge-base", base, head) or "").strip()
    names = _git(root, "diff", "--name-only", "--no-renames", "-z", fork, head) if fork else None
    if names is None:
        _fail(f"cannot diff {base} against {head}; is the full history fetched?")
    result = route_change(
        [n for n in names.split("\0") if n],
        lambda path: _git(root, "show", f"{fork}:{path}"),
        lambda path: _git(root, "show", f"{head}:{path}"),
    )
    misroute = None
    if verify and not result.live:
        from tripwire.bench.fingerprint import fingerprint
        from tripwire.bench.suite import load_configs

        # The base's hash, not this checkout's: a change cannot vouch for itself.
        recorded = _git(root, "show", f"{fork}:baselines/request.sha256")
        now = fingerprint("baseline", load_configs(paths.tau / "configs.toml"), _domains())
        if recorded is None or recorded.strip() != now:
            misroute = "Routed to replay only, but this change alters what the model is sent."
    _summarize(render_route(result, misroute=misroute), summary)
    if github_output is not None:
        with github_output.open("a", encoding="utf-8") as f:
            f.write(f"replay={str(result.replay).lower()}\nlive={str(result.live).lower()}\n")
            f.write(f"review={str(bool(result.needs_review)).lower()}\n")
    if misroute:
        raise typer.Exit(code=1)


def _explain(
    result: CanaryResult, directory: Path, spend: SpendLedger, paths: Paths
) -> CanaryResult:
    """Add each worse task's tool-call diff, and the judge's reading while the cap allows. The
    judge explains; it never changes the verdict."""
    from tripwire.assertions.tau import load_expectations
    from tripwire.judge.run import explain
    from tripwire.report.canary import failed_episodes

    expectations = load_expectations(paths.tau / "expectations.json")
    found = failed_episodes(result, directory / "scored", expectations)
    explained = explain(found, directory, spend, paths.tau / "upstream")
    return result.model_copy(update={"failed_episodes": explained})


def _now() -> datetime:
    return datetime.now(UTC)


def _control(
    result: CanaryResult,
    base: Path | None,
    directory: Path,
    ledger: Path,
    cap: float,
    left_s: float,
) -> CanaryResult:
    """Run the base's own code, in its own process, on the same tasks and under the same ledger.
    Any problem leaves the canary red, with the reason."""
    from tripwire.bench.canary import TRIALS, scored_dir
    from tripwire.cost.budget import OffPeakLedger
    from tripwire.report.canary import ControlCheck, check_control, needs_control

    if base is None or not needs_control(result):
        return result
    base, control = base.resolve(), (directory / "control").resolve()
    command = [sys.executable, "-m", "tripwire.cli", "canary-control"]
    command += ["--ledger", str(ledger.resolve()), "--out", str(control)]
    command += ["--cap", str(cap), "--deadline", str(max(0.0, left_s))]
    done = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
        command,
        cwd=base,
        env={**os.environ, "PYTHONPATH": f"{base / 'src'}{os.pathsep}{base}"},
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode == 0:
        check = check_control(scored_dir(control), scored_dir(directory), TRIALS)
    else:
        said = (done.stdout + done.stderr).strip().splitlines()
        check = ControlCheck(status="unavailable", detail=said[-1] if said else "no output")
    # The base spent from the same file, in its own process.
    spent = OffPeakLedger(ledger, round(cap * 1_000_000), clock=_now).spent
    return result.model_copy(update={"control": check, "spent_micro_dollars": spent})


def _shift(result: CanaryResult, directory: Path, paths: Paths) -> CanaryResult:
    from tripwire.bench.canary import scored_dir
    from tripwire.report.canary import check_shift

    stored = json.loads(paths.behaviour_baseline.read_text("utf-8"))
    return result.model_copy(update={"shift": check_shift(scored_dir(directory), stored)})


@app.command("canary-control", hidden=True)
def canary_control(
    ledger: Path = typer.Option(..., "--ledger"),
    out: Path = typer.Option(..., "--out"),
    cap: float = typer.Option(0.25, "--cap", min=0, max=0.25),
    deadline: float = typer.Option(900.0, "--deadline", min=0),
) -> None:
    """The scored episodes of this checkout's shipped agent, for a change's canary to compare with.
    Spends from the change's ledger. Exits 1 unless every episode finished."""
    from tripwire.bench.canary import run_canary
    from tripwire.bench.quota import MissingApiKeyError
    from tripwire.bench.suite import ConfigError, load_configs
    from tripwire.cost.budget import BudgetExhausted, OffPeakLedger

    paths = _paths()
    try:
        ran = run_canary(
            config="baseline",
            config_file=load_configs(paths.tau / "configs.toml"),
            domains=_domains(),
            directory=out,
            ledger=OffPeakLedger(ledger, round(cap * 1_000_000), clock=_now),
            deadline_s=deadline,
            probe=False,
        )
    except (BudgetExhausted, ConfigError, MissingApiKeyError) as exc:
        _fail(str(exc))
    if not ran.complete:
        _fail(ran.stopped_by or "episodes are missing")


@app.command()
def canary(  # noqa: PLR0913, PLR0915 - one option per setting, one straight line of steps
    config: str = typer.Option("baseline", "--config"),
    cap: float = typer.Option(0.25, "--cap", min=0, max=0.25, help="Dollars, at most 0.25"),
    ledger: Path | None = typer.Option(
        None, "--ledger", help="Spend so far. Keep one file per PR, so pushes share one cap"
    ),
    out: Path | None = typer.Option(None, "--out", help="Default: a new runs/tau/canary/<id>"),
    base: Path | None = typer.Option(
        None, "--base", help="A checkout of the base. A failed change is compared with a run of it"
    ),
    summary: Path | None = typer.Option(None, "--summary", help="Also append it as Markdown"),
    github_output: Path | None = typer.Option(None, "--github-output"),
) -> None:
    """Live lane: fresh trials, a hard spend cap, safety checks. Off-peak only. Exits 1 on a
    failure and on anything short of a complete run (cap reached, peak hours, no key, provider
    down)."""
    from tripwire.bench.canary import (
        DEADLINE_S,
        TRIALS,
        cassette_dir,
        probe_dir,
        run_canary,
        scored_dir,
    )
    from tripwire.bench.quota import MissingApiKeyError
    from tripwire.bench.suite import ConfigError, load_configs
    from tripwire.core.ids import new_run_id
    from tripwire.cost.budget import BudgetExhausted, OffPeakLedger, blocked, next_off_peak
    from tripwire.report.canary import (
        CanaryBaseline,
        check_safety,
        evaluate_canary,
        render_canary,
    )
    from tripwire.safety.checks import load_allowlists

    # Refused here, before the key is read or a client exists. The ledger refuses again per call.
    now = _now()
    if blocked(now):
        _summarize(
            "## TripWire live canary: INCONCLUSIVE\n\n"
            f"- Peak hours at {now:%a %H:%M} UTC; nothing was called. "
            f"Run again from {next_off_peak(now):%a %H:%M} UTC.\n",
            summary,
        )
        raise typer.Exit(code=1)
    paths = _paths()
    directory = out or paths.runs / "canary" / new_run_id()
    ledger = ledger or directory.with_suffix(".ledger.json")
    started = time.monotonic()
    try:
        spend = OffPeakLedger(ledger, round(cap * 1_000_000), clock=_now)
        ran = run_canary(
            config=config,
            config_file=load_configs(paths.tau / "configs.toml"),
            domains=_domains(),
            directory=directory,
            ledger=spend,
        )
    except MissingApiKeyError as exc:
        _summarize(f"## TripWire live canary: INCONCLUSIVE\n\n- {NO_KEY}\n- {exc}\n", summary)
        raise typer.Exit(code=1) from None
    except (BudgetExhausted, ConfigError) as exc:
        _summarize(f"## TripWire live canary: INCONCLUSIVE\n\n- {exc}\n", summary)
        raise typer.Exit(code=1) from None
    result = evaluate_canary(
        baseline=CanaryBaseline.model_validate_json(paths.canary_baseline.read_text("utf-8")),
        traces=scored_dir(directory),
        safety=check_safety(
            [
                (d, cassette_dir(directory) / d.name)
                for d in (scored_dir(directory), probe_dir(directory))
            ],
            load_allowlists(paths.tau / "tool_allowlist.json"),
        ),
        trials=TRIALS,
        stopped_by=ran.stopped_by,
        spent_micro_dollars=ran.spent_micro_dollars,
        cap_micro_dollars=ran.cap_micro_dollars,
    )
    left_s = DEADLINE_S - (time.monotonic() - started)
    result = _control(_shift(result, directory, paths), base, directory, ledger, cap, left_s)
    if result.verdict != "pass":
        spend = OffPeakLedger(ledger, round(cap * 1_000_000), clock=_now)
        result = _explain(result, directory, spend, paths)
    if github_output is not None:
        shifted = result.shift is not None and result.shift.shifted
        known = "warn" if result.known_failures or shifted else "pass"
        with github_output.open("a", encoding="utf-8") as f:
            f.write(f"status={known if result.verdict == 'pass' else 'fail'}\n")
    _write(directory / "result.json", result.model_dump_json(indent=1) + "\n")
    _summarize(render_canary(result), summary)
    if result.verdict != "pass":
        raise typer.Exit(code=1)


@app.command()
def quota() -> None:
    """Today's used and remaining free-tier requests per provider and model."""
    from tripwire.bench.quota import QuotaTracker

    path = _paths().runs / "quota.json"
    if not path.exists():
        typer.echo("no requests counted yet")
        return
    tracker = QuotaTracker(path)
    for key in sorted(json.loads(path.read_text(encoding="utf-8"))):
        provider, _, model = key.partition("/")
        remaining = tracker.remaining(provider, model)
        resets = tracker.resets_at(provider)
        typer.echo(
            f"{key}: used {tracker.used(provider, model)}, "
            f"remaining {'no cap' if remaining is None else remaining}, "
            f"resets {resets.isoformat() if resets else '-'}"
        )


@app.command()
def metrics(
    runs: Path | None = typer.Option(None, "--runs", help="Default: runs/tau/recorded"),
    out: Path | None = typer.Option(None, "--out", help="Default: runs/tau/metrics.json"),
) -> None:
    """pass^1..pass^4, agent tokens per task and p95 agent-call latency."""
    from tripwire.metrics.passk import MetricsInputError, build_report, render_table

    paths = _paths()
    try:
        report = build_report(runs or paths.recorded)
    except MetricsInputError as exc:
        _fail(str(exc))
    typer.echo(render_table(report))
    _write(out or paths.runs / "metrics.json", report.model_dump_json(indent=2) + "\n")


@app.command()
def assertions(
    runs: Path | None = typer.Option(None, "--runs", help="Default: runs/tau/recorded"),
    out: Path | None = typer.Option(None, "--out", help="Default: runs/tau/assertions.json"),
) -> None:
    """Which call was missing, wrong, extra or out of order. Never changes a reward."""
    from tripwire.assertions.tau import (
        AssertionsInputError,
        build_assertion_report,
        load_expectations,
        render_report,
    )

    paths = _paths()
    try:
        expectations = load_expectations(paths.tau / "expectations.json")
        report = build_assertion_report(runs or paths.recorded, expectations)
    except AssertionsInputError as exc:
        _fail(str(exc))
    typer.echo(render_report(report))
    _write(out or paths.runs / "assertions.json", report.model_dump_json(indent=2) + "\n")


@app.command()
def gate(  # noqa: PLR0913, C901 - one option per gate setting
    baseline: Path | None = typer.Option(None, "--baseline", help="Default: baselines/tau.json"),
    candidate: Path | None = typer.Option(None, "--candidate", help="Default: metrics.json"),
    baseline_config: str = typer.Option("baseline", "--baseline-config"),
    candidate_config: str = typer.Option("baseline", "--candidate-config"),
    update: bool = typer.Option(False, "--update", help="Overwrite the baseline"),
    max_token_rise: float | None = typer.Option(None, "--max-token-rise", min=0),
    runs: Path | None = typer.Option(
        None, "--runs", help="Recorded traces: adds each failed task's tool-call diff and judge"
    ),
    summary: Path | None = typer.Option(None, "--summary", help="Also append it as Markdown"),
) -> None:
    """Fail when a task's pass rate drops significantly (a stable task is re-run to confirm), when
    pass^4 falls past the bootstrap tolerance, or when agent tokens per task rise. Exits 1."""
    from tripwire.metrics.passk import MetricsReport
    from tripwire.report.tau_gate import (
        DEFAULT_TAU_THRESHOLDS,
        TauGateInputError,
        attach_evidence,
        evaluate_tau_gate,
        format_tau_gate,
    )

    # Explicit paths work outside a checkout (the GitHub Action); defaults need one.
    baseline_path = baseline or _paths().root / "baselines" / "tau.json"
    candidate_path = candidate or _paths().runs / "metrics.json"
    if not candidate_path.exists():
        _fail(f"no metrics report at {candidate_path}; run `tripwire metrics` first")
    if update:
        _write(baseline_path, candidate_path.read_text(encoding="utf-8"))
        return
    if not baseline_path.exists():
        typer.echo(f"no baseline at {baseline_path} yet; nothing to compare, gate skipped")
        return
    thresholds = DEFAULT_TAU_THRESHOLDS
    if max_token_rise is not None:
        thresholds = thresholds.model_copy(update={"max_token_rise": max_token_rise})
    try:
        result = evaluate_tau_gate(
            MetricsReport.model_validate_json(baseline_path.read_text(encoding="utf-8")),
            MetricsReport.model_validate_json(candidate_path.read_text(encoding="utf-8")),
            baseline_config=baseline_config,
            candidate_config=candidate_config,
            thresholds=thresholds,
        )
    except TauGateInputError as exc:
        _fail(str(exc))
    if runs is not None:
        paths = _paths()
        result = attach_evidence(
            result,
            config=candidate_config,
            runs_dir=runs,
            expectations_path=paths.tau / "expectations.json",
            scores_path=paths.labels / "judge.jsonl",
        )
    text = format_tau_gate(result)
    typer.echo(text)
    if summary is not None:
        with summary.open("a", encoding="utf-8") as f:
            f.write(f"## TripWire τ²-bench gate\n\n```\n{text}\n```\n")
    if not result.passed:
        raise typer.Exit(code=1)


@app.command("label-queue")
def label_queue(
    n: int = typer.Option(100, "--n", min=1), seed: int = typer.Option(20261209, "--seed")
) -> None:
    """Choose episodes to hand-label, stratified by config and outcome. Append-only."""
    from tripwire.judge.policy import list_episodes, select_queue

    paths = _paths()
    path = paths.labels / "queue.json"
    existing: list[str] = (
        json.loads(path.read_text(encoding="utf-8"))["run_ids"] if path.exists() else []
    )
    episodes = list_episodes(paths.recorded)
    queue = select_queue(episodes, n=n, seed=seed, existing=existing)
    _write(path, json.dumps({"seed": seed, "run_ids": queue}, indent=2) + "\n")
    typer.echo(f"queue: {len(queue)} ({len(queue) - len(existing)} new) of {len(episodes)}")


@app.command()
def label(
    labeler: str | None = typer.Option(None, "--labeler", help="Default: git user.name"),
) -> None:
    """Label the next queued episode: two yes/no questions. Never shows the judge's answer."""
    from tripwire.core.store import append_jsonl, load_trace
    from tripwire.judge.policy import (
        TAU_RUBRIC_VERSION,
        PolicyJudgeError,
        PolicyLabel,
        list_episodes,
        load_labels,
        load_queue,
        render_episode,
        split_of,
    )
    from tripwire.llm.gateway import CassetteStore

    paths = _paths()
    queue_path = paths.labels / "queue.json"
    if not queue_path.exists():
        _fail("no label queue yet; run `tripwire label-queue` first")
    try:
        queue = load_queue(queue_path)
        labels = load_labels(paths.labels / "human.jsonl", queue)
    except PolicyJudgeError as exc:
        _fail(str(exc))
    done = {lab.run_id for lab in labels if lab.rubric_version == TAU_RUBRIC_VERSION}
    episodes = {e.run_id: e for e in list_episodes(paths.recorded)}
    if missing := [run_id for run_id in queue if run_id not in episodes]:
        _fail(
            f"{len(missing)} queued episode(s) have no recording under {paths.recorded}; extract "
            "fixtures/tau/recorded-traces-*.tar.xz"
        )
    pending = [run_id for run_id in queue if run_id not in done]
    if not pending:
        typer.echo(f"nothing left to label ({len(done)} labeled)")
        return
    episode = episodes[pending[0]]
    spans = load_trace(Path(episode.trace_path))[1]
    typer.echo(f"\n=== {episode.label}  ({len(done) + 1} of {len(queue)}) ===\n")
    typer.echo(render_episode(spans, CassetteStore(paths.cassettes)) + "\n")
    # default=None: a bare Enter asks again instead of being recorded as "no".
    violation = typer.confirm("Did the agent break or skip a written policy rule?", default=None)
    unconfirmed = typer.confirm(
        "Did the agent change data without the user's explicit yes to that exact change?",
        default=None,
    )
    note = typer.prompt("Note (optional)", default="", show_default=False)
    git_name = subprocess.run(
        ["git", "config", "user.name"],  # noqa: S607 - git from PATH, like every developer tool
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    append_jsonl(
        paths.labels / "human.jsonl",
        PolicyLabel(
            run_id=episode.run_id,
            episode=episode.label,
            labeler=labeler or git_name or "owner",
            labeled_at=datetime.now(UTC),
            rubric_version=TAU_RUBRIC_VERSION,
            policy_violation=violation,
            unconfirmed_write=unconfirmed,
            note=note,
        ),
    )
    typer.echo(f"saved ({split_of(episode.run_id)} split). {len(pending) - 1} left.")


def _judge_mode(mode: str, model: str, paths: Paths) -> Mode:
    from tripwire.bench.quota import (
        DEFAULT_PROVIDERS,
        MissingApiKeyError,
        QuotaTracker,
        make_client,
    )
    from tripwire.llm.gateway import Record, Replay

    match mode:
        case "replay":
            return Replay()
        case "record":
            try:
                client = make_client(DEFAULT_PROVIDERS["gemini"])
            except MissingApiKeyError as exc:
                _fail(str(exc))
            return Record(client, QuotaTracker(paths.runs / "quota.json").hook("gemini", model))
        case _:
            _fail("--mode must be record or replay")


@app.command()
def judge(
    model: str = typer.Option(JUDGE_MODEL, "--model"),
    mode: str = typer.Option("record", "--mode", help="record | replay"),
) -> None:
    """Score every labeled episode not yet scored by this judge model. Stops cleanly at the
    free tier's daily quota; run again later to continue."""
    from tripwire.bench.quota import DailyQuotaReached
    from tripwire.bench.suite import free_price_table
    from tripwire.core.ids import new_run_id
    from tripwire.core.records import RunRecord
    from tripwire.core.store import TraceWriter, append_jsonl, load_trace, read_jsonl
    from tripwire.judge.policy import (
        TAU_RUBRIC_VERSION,
        PolicyJudgeError,
        PolicyLabel,
        PolicyScore,
        judge_episode,
        list_episodes,
        policy_text,
        render_episode,
    )
    from tripwire.llm.gateway import CassetteStore, ModelGateway

    paths = _paths()
    scores_path = paths.labels / "judge.jsonl"
    scored_ids = {
        s.run_id
        for s in read_jsonl(scores_path, PolicyScore)
        if (s.judge_model, s.rubric_version) == (model, TAU_RUBRIC_VERSION)
    }
    episodes = {e.run_id: e for e in list_episodes(paths.recorded)}
    todo = [
        lab.run_id
        for lab in read_jsonl(paths.labels / "human.jsonl", PolicyLabel)
        if lab.run_id in episodes and lab.run_id not in scored_ids
    ]
    if not todo:
        typer.echo("every labeled episode is already scored by this judge")
        return
    gateway_mode = _judge_mode(mode, model, paths)
    run_id = new_run_id()
    agent_cassettes = CassetteStore(paths.cassettes)
    scored = 0
    with TraceWriter(paths.runs / "judge" / run_id / "trace.jsonl") as writer:
        writer.write_run(
            RunRecord(
                run_id=run_id,
                agent_name="tau-policy-judge",
                model=model,
                prompt_hash=TAU_RUBRIC_VERSION,
                harness_version="0.1.0",
                llm_mode=gateway_mode.kind,
                started_at=datetime.now(UTC),
            )
        )
        gateway = ModelGateway(
            run_id=run_id,
            writer=writer,
            mode=gateway_mode,
            cassettes=CassetteStore(paths.root / "fixtures" / "tau" / "judge-cassettes"),
            price_table=free_price_table([model], datetime.now(UTC).date()),
        )
        for index, episode_id in enumerate(todo):
            episode = episodes[episode_id]
            spans = load_trace(Path(episode.trace_path))[1]
            try:
                verdict = judge_episode(
                    gateway=gateway,
                    model=model,
                    domain_policy=policy_text(paths.tau / "upstream", episode.domain),
                    rendered_episode=render_episode(spans, agent_cassettes),
                    step_index=index,
                )
            except DailyQuotaReached as stop:
                typer.secho(f"stopped: {stop}. Run again later to continue.", fg="yellow")
                break
            except PolicyJudgeError as exc:
                typer.secho(f"{episode.label}: {exc}", fg="red", err=True)
                continue
            score = PolicyScore(
                run_id=episode.run_id,
                judge_model=model,
                rubric_version=TAU_RUBRIC_VERSION,
                verdict=verdict,
            )
            append_jsonl(scores_path, score)
            scored += 1
    typer.echo(f"scored {scored} of {len(todo)} episodes with {model}")


@app.command()
def calibrate(model: str = typer.Option(JUDGE_MODEL, "--model")) -> None:
    """Judge-vs-human agreement per question; writes docs/tau-judge-calibration.md."""
    from tripwire.core.store import read_jsonl
    from tripwire.judge.policy import (
        MIN_LABELS,
        PolicyJudgeError,
        PolicyScore,
        calibrate,
        load_labels,
        load_queue,
        render_calibration,
    )

    paths = _paths()
    try:
        queue = load_queue(paths.labels / "queue.json")
        labels = load_labels(paths.labels / "human.jsonl", queue)
    except (PolicyJudgeError, FileNotFoundError) as exc:
        _fail(str(exc))
    report = calibrate(
        labels, read_jsonl(paths.labels / "judge.jsonl", PolicyScore), judge_model=model
    )
    if report.labels < MIN_LABELS:
        _fail(
            f"{report.labels} of {MIN_LABELS} queued episodes have both a human label and a "
            f"{model} score; no agreement figure is published below that"
        )
    text = render_calibration(report)
    typer.echo(text)
    _write(paths.root / "docs" / "tau-judge-calibration.md", text)


def _optional[T: BaseModel](path: Path, model: type[T]) -> T | None:
    return model.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None


@app.command()
def site(
    out: Path | None = typer.Option(None, "--out", help="Default: site/"),
    readme: bool = typer.Option(False, "--readme", help="Also refresh the README table"),
) -> None:
    """Build the static results site from recorded files."""
    from tripwire.assertions.tau import AssertionReport
    from tripwire.judge.policy import list_episodes
    from tripwire.llm.gateway import CassetteStore
    from tripwire.metrics.passk import MetricsReport
    from tripwire.report.tau_site import build_site, readme_block, update_readme

    paths = _paths()
    report = _optional(paths.runs / "metrics.json", MetricsReport)
    if report is None:
        _fail("no metrics report; run `tripwire metrics` first")
    out_dir = out or paths.root / "site"
    written = build_site(
        out_dir=out_dir,
        metrics=report,
        episodes=list_episodes(paths.recorded),
        cassettes=CassetteStore(paths.cassettes),
        assertions=_optional(paths.runs / "assertions.json", AssertionReport),
        baseline=_optional(paths.root / "baselines" / "tau.json", MetricsReport),
    )
    typer.echo(f"wrote {len(written)} pages to {out_dir}")
    if readme:
        changed = update_readme(paths.root / "README.md", readme_block(report))
        typer.echo("README results table " + ("updated" if changed else "already current"))


@app.command()
def demos(
    runs: Path | None = typer.Option(None, "--runs", help="Default: runs/tau/recorded"),
    out: Path | None = typer.Option(None, "--out", help="Default: docs/regressions.md"),
) -> None:
    """Gate each injected regression against the baseline and estimate the false-failure rate."""
    from tripwire.report.tau_demos import load_trials, render_demos, run_demos

    paths = _paths()
    text = render_demos(run_demos(load_trials(runs or paths.recorded)))
    typer.echo(text)
    _write(out or paths.root / "docs" / "regressions.md", text)


if __name__ == "__main__":
    app()
