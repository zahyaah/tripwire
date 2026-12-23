"""Replay the recorded baseline N times and count runs the replay lane would have failed.

    PYTHONPATH=. uv run --group tau python scripts/measure_replay_stability.py --runs 30

No model call, no key. Every failure is a false failure: nothing changed between runs. Each run
uses its own temporary directory and hash seed, so ordering bugs have a chance to show.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.score_canary_eval import interval

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "tau" / "replay_stability.json"
_ONE = """
import sys
from pathlib import Path
from tripwire.cli import app
app(["replay", "--runs", sys.argv[1]])
"""


def one(seed: int) -> bool:
    """True when a replay of the unchanged code failed."""
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
            [sys.executable, "-c", _ONE, tmp],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": str(ROOT)},
            capture_output=True,
            text=True,
            check=False,
        )
    if "replay lane: PASS" in done.stdout:
        return False
    print(f"run {seed}: {done.stdout[-1500:]}{done.stderr[-500:]}", flush=True)
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=30)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        failed = sum(pool.map(one, range(1, args.runs + 1)))
    low, high = interval(failed, args.runs)
    result = {
        "runs": args.runs,
        "failed": failed,
        "ci95": [low, high],
        "platform": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}",
    }
    OUT.write_text(json.dumps(result, indent=1) + "\n", "utf-8")
    print(result)


if __name__ == "__main__":
    main()
