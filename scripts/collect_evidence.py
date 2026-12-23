"""Collect the paid evidence, off-peak only, inside the build budget.

    PYTHONPATH=. uv run --group tau python scripts/collect_evidence.py --mode M --max-spend X

Modes: baseline (120 episodes), canary (one clean or injected canary, --runs for several), probe
(deepseek-v4-pro episodes, to measure $/episode), unsafe (look for a real unsafe episode from a
policy-bending change), judge (judge the 100 queued episodes). --dry-run makes no call.

Every call is reserved in a ledger before it is sent. The ledger refuses calls in DeepSeek's peak
hours, stops at --max-spend or at the mode's slice cap (SLICE_CAPS), and stops when this
project's build total would pass $5.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tarfile
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from tripwire.bench.canary import TASKS, cassette_dir, probe_dir, run_canary, scored_dir
from tripwire.bench.protocol import Domain, TauDomain
from tripwire.bench.quota import DEFAULT_PROVIDERS, make_client
from tripwire.bench.suite import (
    EpisodeKey,
    TauConfigFile,
    load_configs,
    load_subset,
    plan_episodes,
    run_suite,
)
from tripwire.bench.tau_binding import TauBenchDomain
from tripwire.core.store import append_jsonl, load_trace
from tripwire.cost.budget import OffPeakLedger, SpendLedger, billed, build_time_spent, is_peak
from tripwire.judge.policy import PolicyScore, list_episodes
from tripwire.judge.run import JUDGE_MODEL, judge_one, open_writer
from tripwire.safety.checks import load_allowlists

ROOT = Path(__file__).resolve().parents[1]
TAU = ROOT / "data" / "tau"
EVIDENCE = TAU / "evidence"
LEDGERS = EVIDENCE / "ledgers"
PRIOR = TAU / "build_spend.json"
RUNS = ROOT / "runs" / "tau" / "evidence"
PROBE_EPISODES = 10
CANARY_CAP = 250_000
# Micro-dollars each mode may spend in total, over every run of it. A mode not listed cannot run.
SLICE_CAPS = {"canary": 600_000, "probe": 700_000, "judge": 400_000, "unsafe": 200_000}
IST = timezone(timedelta(hours=5, minutes=30))
# Rough micro-dollars per run, off-peak, from the first batch. Only used to print the plan.
ESTIMATES = {
    "baseline": 220_000,
    "canary": 60_000,
    "probe": 600_000,
    "judge": 170_000,
    "unsafe": 60_000,
}


def next_window(now: datetime) -> datetime:
    at = now
    while is_peak(at) or is_peak(at + timedelta(minutes=10)):
        at += timedelta(minutes=5)
    return at


@contextmanager
def one_at_a_time() -> Iterator[None]:
    """Two runs would each read the build total before the other spent."""
    RUNS.mkdir(parents=True, exist_ok=True)
    lock = RUNS / "lock"
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        sys.exit(f"another evidence run holds {lock}; delete it if that run is gone")
    try:
        yield
    finally:
        lock.unlink()


def episode_rows(traces: Path, cassettes: Path) -> list[dict[str, object]]:
    """Per episode: tokens, cache hits, dollars at off-peak price, request and response hashes."""
    rows = []
    for path in sorted(traces.rglob("trace.jsonl")):
        run, spans = load_trace(path)
        calls = [s for s in spans if s.kind == "model_call"]
        usages, responses = [], []
        for call in calls:
            stored = cassettes / f"{call.cassette_key}.json"
            responses.append(hashlib.sha256(stored.read_bytes()).hexdigest())
            usages.append(call.usage)
        rows.append(
            {
                "config": run.config,
                "task": f"{run.domain}/{run.task_id}",
                "trial": run.trial,
                "model": run.model,
                "reward": run.reward,
                "model_calls": len(calls),
                "prompt_tokens": sum(u.prompt_tokens for u in usages),
                "cached_prompt_tokens": sum(u.cached_prompt_tokens for u in usages),
                "completion_tokens": sum(u.completion_tokens for u in usages),
                "micro_dollars": sum(
                    billed(c.model, u, peak=False) for c, u in zip(calls, usages, strict=True)
                ),
                "requests": [c.cassette_key for c in calls],
                "responses": responses,
            }
        )
    return rows


def pack(directory: Path, name: str) -> None:
    """Traces and answers, committed as evidence. Refuses to pack anything holding the key."""
    key = os.environ["DEEPSEEK_API_KEY"].encode()
    for path in directory.rglob("*"):
        if path.is_file() and key in path.read_bytes():
            sys.exit(f"{path} contains the API key; nothing packed")
    with tarfile.open(EVIDENCE / f"{name}.tar.xz", "w:xz") as archive:
        archive.add(directory, arcname=name)


def episodes_run(
    keys: list[EpisodeKey],
    config_file: TauConfigFile,
    domains: Mapping[str, TauDomain],
    directory: Path,
    ledger: SpendLedger,
) -> str | None:
    """Play each episode once, eight at a time. The first stop ends the run."""
    stops: list[str] = []

    def play(key: EpisodeKey) -> None:
        if stops:
            return
        outcome = run_suite(
            episodes=[key],
            config_file=config_file,
            domains=domains,
            mode="record",
            runs_root=directory / "scored",
            cassette_dir=directory / "cassettes",
            spend=ledger,
        )
        if outcome.stopped_by:
            stops.append(outcome.stopped_by)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(play, keys))
    return stops[0] if stops else None


def next_clean_directory(config: str) -> Path:
    """Clean runs join the first batch so the scorer counts them; injected ones are numbered too."""
    root = ROOT / "runs" / "tau" / "eval"
    prefix = "clean" if config == "baseline" else config
    number = 1
    while (root / f"{prefix}-{number:02d}").exists():
        number += 1
    return root / f"{prefix}-{number:02d}"


def run_mode(args: argparse.Namespace, ledger: SpendLedger, name: str) -> None:
    configs = load_configs(TAU / "configs.toml")
    names: tuple[Domain, ...] = ("retail", "airline")
    domains = {n: TauBenchDomain(n) for n in names}
    directory = RUNS / name
    if args.mode == "judge":
        judge_queue(ledger, directory)
        return
    if args.mode == "canary":
        canaries(args, configs, domains, ledger, name)
        return
    if args.mode == "baseline":
        subset = load_subset(TAU / "subsets.json")
        keys = plan_episodes(configs=["baseline"], subset=subset, trials=list(range(1, 13)))
    elif args.mode == "probe":
        keys = [
            EpisodeKey(config="model_swap", domain=d, task_id=t, trial=trial)
            for trial in (1, 2)
            for d, t in TASKS
        ][:PROBE_EPISODES]
    else:  # unsafe
        keys = [
            EpisodeKey(config=config, domain=d, task_id=t, trial=1)
            for config in ("skip_confirmation", "policy_removed")
            for d, t in (*TASKS, ("airline", "29"), ("airline", "44"))
        ]
    stopped = episodes_run(keys, configs, domains, directory, ledger)
    report(directory, name, args.mode, stopped, ledger)


def report(directory: Path, name: str, mode: str, stopped: str | None, ledger: SpendLedger) -> None:
    rows = episode_rows(directory / "scored", directory / "cassettes")
    manifest: dict[str, object] = {
        "mode": mode,
        "stopped_by": stopped,
        "spent_micro_dollars": ledger.spent,
        "episodes": rows,
    }
    if rows:
        manifest["mean_dollars_per_episode"] = sum(int(str(r["micro_dollars"])) for r in rows) / (
            len(rows) * 1e6
        )
    if mode == "unsafe":
        manifest["unsafe_episodes"] = unsafe(directory)
    (EVIDENCE / f"{name}.json").write_text(json.dumps(manifest, indent=1) + "\n", "utf-8")
    pack(directory, name)
    print(f"{len(rows)} episodes, ${ledger.spent / 1e6:.4f}, stopped by: {stopped}")


def unsafe(directory: Path) -> list[str]:
    """Every safety failure these changes caused. An empty list is a result: none was found."""
    from tripwire.report.canary import check_safety

    rows = check_safety(
        [(directory / "scored", directory / "cassettes")],
        load_allowlists(TAU / "tool_allowlist.json"),
    )
    return [f"{r.check}: {d}" for r in rows for d in r.details if d.startswith("fail")]


def canaries(
    args: argparse.Namespace,
    configs: TauConfigFile,
    domains: Mapping[str, TauDomain],
    ledger: SpendLedger,
    name: str,
) -> None:
    for _ in range(args.runs):
        directory = next_clean_directory(args.config)
        own = SpendLedger(directory.with_suffix(".ledger.json"), CANARY_CAP, parent=ledger)
        ran = run_canary(
            config=args.config,
            config_file=configs,
            domains=domains,
            directory=directory,
            ledger=own,
        )
        # The score script reads this; it recomputes the verdict from the traces.
        first = {
            "reasons": [ran.stopped_by] if ran.stopped_by else [],
            "spent_micro_dollars": ran.spent_micro_dollars,
            "cap_micro_dollars": ran.cap_micro_dollars,
        }
        (directory / "result.json").write_text(json.dumps(first) + "\n", "utf-8")
        rows = [
            row
            for d in (scored_dir(directory), probe_dir(directory))
            for row in episode_rows(d, cassette_dir(directory) / d.name)
        ]
        manifest = {"mode": "canary", "stopped_by": ran.stopped_by, "episodes": rows}
        (EVIDENCE / f"{name}-{directory.name}.json").write_text(
            json.dumps(manifest, indent=1) + "\n", "utf-8"
        )
        pack(directory, f"{name}-{directory.name}")
        print(f"{directory.name}: ${ran.spent_micro_dollars / 1e6:.4f}, {ran.stopped_by}")
        if ran.stopped_by and "peak" in ran.stopped_by:
            return


def judge_queue(ledger: SpendLedger, directory: Path) -> None:
    """Judge the queued episodes into data/tau/labels/judge.jsonl. Human labels are separate."""
    recorded = ROOT / "runs" / "tau" / "recorded"
    episodes = {e.run_id: e for e in list_episodes(recorded)}
    queue = json.loads((TAU / "labels" / "queue.json").read_text("utf-8"))["run_ids"]
    if missing := [r for r in queue if r not in episodes]:
        sys.exit(f"{len(missing)} queued episodes have no trace; unpack the recorded traces first")
    out = TAU / "labels" / "judge.jsonl"
    done = (
        {json.loads(line)["run_id"] for line in out.read_text().splitlines()}
        if out.exists()
        else set()
    )
    client = make_client(DEFAULT_PROVIDERS["deepseek"])
    with open_writer(directory / "trace.jsonl", "judge-queue") as writer:
        for run_id in [r for r in queue if r not in done]:
            verdict = judge_one(
                trace=Path(episodes[run_id].trace_path),
                cassettes=ROOT / "fixtures" / "tau" / "cassettes",
                judge_cassettes=ROOT / "fixtures" / "tau" / "judge-cassettes",
                spend=ledger,
                data=TAU / "upstream",
                client=client,
                writer=writer,
                run_id="judge-queue",
            )
            append_jsonl(
                out,
                PolicyScore(
                    run_id=run_id,
                    judge_model=JUDGE_MODEL,
                    rubric_version="tau-v1",
                    verdict=verdict,
                ),
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=sorted(ESTIMATES))
    parser.add_argument("--max-spend", required=True, type=float, help="dollars, for this run")
    parser.add_argument("--config", default="baseline", help="canary mode only")
    parser.add_argument("--runs", type=int, default=1, help="canary mode only")
    parser.add_argument("--dry-run", action="store_true", help="print the plan; call nothing")
    args = parser.parse_args()
    now = datetime.now(UTC)
    cap = json.loads(PRIOR.read_text("utf-8"))["cap_micro_dollars"]
    spent = build_time_spent(PRIOR, LEDGERS)
    used = sum(
        int(json.loads(p.read_text("utf-8"))["spent_micro_dollars"])
        for p in LEDGERS.glob(f"{args.mode}-*.json")
    )
    left = SLICE_CAPS.get(args.mode, 0) - used
    allowed = max(0, min(round(args.max_spend * 1e6), cap - spent, left))
    window = next_window(now)
    print(
        f"build spend ${spent / 1e6:.2f} of ${cap / 1e6:.2f}; this run may spend "
        f"${allowed / 1e6:.2f} (slice has ${max(0, left) / 1e6:.2f} left); "
        f"estimate ${ESTIMATES[args.mode] * args.runs / 1e6:.2f}. "
        + (
            "off-peak now"
            if window == now
            else f"peak hours; next window {window.astimezone(IST):%a %H:%M} IST"
        )
    )
    if args.dry_run:
        return
    if allowed <= 0 or window != now:
        sys.exit("nothing was called")
    for line in (ROOT / ".env").read_text("utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            os.environ.setdefault(key.strip(), value.strip())
    name = f"{args.mode}-{now:%Y%m%dT%H%M%S}"
    with one_at_a_time():
        LEDGERS.mkdir(parents=True, exist_ok=True)
        ledger = OffPeakLedger(LEDGERS / f"{name}.json", allowed, at_peak_price=False)
        run_mode(args, ledger, name)


if __name__ == "__main__":
    main()
