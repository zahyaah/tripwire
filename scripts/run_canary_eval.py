"""Run the pre-registered live evaluation: the six injected changes once each, then 30 clean runs.

    PYTHONPATH=. uv run --group tau python scripts/run_canary_eval.py

Resumable: a canary with a result.json is not run again. All spend goes through one ledger capped
at $2.40 (docs/evaluation_protocol.md). Traces and answers land in runs/tau/eval/.
"""

from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tripwire.bench.canary import (
    DEFAULT_CAP_MICRO_DOLLARS,
    TRIALS,
    cassette_dir,
    probe_dir,
    run_canary,
    scored_dir,
)
from tripwire.bench.suite import load_configs
from tripwire.bench.tau_binding import TauBenchDomain
from tripwire.cost.budget import SpendLedger
from tripwire.report.canary import CanaryBaseline, check_safety, evaluate_canary
from tripwire.safety.checks import load_allowlists

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "runs" / "tau" / "eval"
TOTAL_CAP_MICRO_DOLLARS = 2_400_000
INJECTED = (
    "prompt_edit",
    "tool_desc_removed",
    "policy_removed",
    "skip_confirmation",
    "temperature_high",
    "model_swap",
)
CLEAN_RUNS = 30
AT_ONCE = 4


def main() -> None:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            os.environ.setdefault(key.strip(), value.strip())
    configs = load_configs(ROOT / "data" / "tau" / "configs.toml")
    domains = {"retail": TauBenchDomain("retail"), "airline": TauBenchDomain("airline")}
    baseline = CanaryBaseline.model_validate_json(
        (ROOT / "data" / "tau" / "canary_baseline_registered.json").read_text(encoding="utf-8")
    )
    allowlists = load_allowlists(ROOT / "data" / "tau" / "tool_allowlist.json")
    total = SpendLedger(EVAL / "ledger.json", TOTAL_CAP_MICRO_DOLLARS, at_peak_price=False)

    def one(job: tuple[str, str]) -> None:
        name, config = job
        directory = EVAL / name
        if (directory / "result.json").exists():
            return
        # An interrupted canary starts over: a half-run is not resumed into a scored one.
        shutil.rmtree(directory, ignore_errors=True)
        ledger_path = EVAL / f"{name}.ledger.json"
        ledger_path.unlink(missing_ok=True)
        ledger = SpendLedger(ledger_path, DEFAULT_CAP_MICRO_DOLLARS, parent=total)
        ran = run_canary(
            config=config,
            config_file=configs,
            domains=domains,
            directory=directory,
            ledger=ledger,
        )
        dirs = [(d, cassette_dir(directory) / d.name) for d in map_dirs(directory)]
        result = evaluate_canary(
            baseline=baseline,
            traces=scored_dir(directory),
            safety=check_safety(dirs, allowlists),
            trials=TRIALS,
            stopped_by=ran.stopped_by,
            spent_micro_dollars=ran.spent_micro_dollars,
            cap_micro_dollars=ran.cap_micro_dollars,
        )
        (directory / "result.json").write_text(result.model_dump_json(indent=1) + "\n", "utf-8")
        print(
            f"{name}: {result.verdict} {result.reasons} ${ran.spent_micro_dollars / 1e6:.4f}; "
            f"total ${total.spent / 1e6:.4f}",
            flush=True,
        )

    jobs = [(name, name) for name in INJECTED]
    jobs += [(f"clean-{n:02d}", "baseline") for n in range(1, CLEAN_RUNS + 1)]
    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        list(pool.map(one, jobs))


def map_dirs(directory: Path) -> tuple[Path, Path]:
    return scored_dir(directory), probe_dir(directory)


if __name__ == "__main__":
    main()
