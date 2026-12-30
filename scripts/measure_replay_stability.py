"""Replay the recorded baseline N times and count the runs the replay lane would have failed.

    PYTHONPATH=. uv run --group tau python scripts/measure_replay_stability.py --runs 100
    PYTHONPATH=. uv run --group tau python scripts/measure_replay_stability.py \\
        --merge a.json b.json --out data/tau/replay_stability.json

No model call, no key: provider keys are blanked and every network connection is refused in the
trial process. Every failure is a false failure, because nothing changed between runs. Each trial
uses its own temporary directory and hash seed, so ordering bugs have a chance to show.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from scripts.score_canary_eval import interval

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "tau" / "replay_stability.json"
_KEYS = ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
_ONE = """
import socket
import sys

_connect = socket.socket.connect

def _refuse(self, address):
    if self.family == getattr(socket, "AF_UNIX", None):
        return _connect(self, address)
    print("BLOCKED-CONNECT", address, flush=True)
    raise OSError("network is refused during a replay trial")

socket.socket.connect = _refuse
socket.socket.connect_ex = _refuse

from tripwire.cli import app
app(["replay", "--runs", sys.argv[1]])
"""


def code_digest() -> str:
    """One hash over everything a replay reads, so shards of different code are not merged."""
    digest = hashlib.sha256()
    for top in ("src", "agents", "baselines", "fixtures", "data/tau/upstream"):
        for path in sorted((ROOT / top).rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.name != ".DS_Store":
                digest.update(path.relative_to(ROOT).as_posix().encode())
                digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    for name in ("configs.toml", "subsets.json", "tool_allowlist.json"):
        digest.update((ROOT / "data" / "tau" / name).read_bytes())
    return digest.hexdigest()[:16]


def one(seed: int) -> dict[str, Any]:
    """One replay of the unchanged code."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run(  # noqa: S603 - this interpreter, a fixed program
            [sys.executable, "-c", _ONE, tmp],
            cwd=ROOT,
            env={
                **os.environ,
                **dict.fromkeys(_KEYS, ""),  # set, so `.env` cannot fill them in
                "LITELLM_LOCAL_MODEL_COST_MAP": "True",  # tau2's litellm: no price download
                "PYTHONHASHSEED": str(seed),
                "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT)]),
            },
            capture_output=True,
            text=True,
            check=False,
        )
    passed = (
        done.returncode == 0
        and "replay lane: PASS" in done.stdout
        and "120 recorded episodes" in done.stdout
    )
    trial: dict[str, Any] = {
        "seed": seed,
        "passed": passed,
        "seconds": round(time.monotonic() - start, 1),
        "blocked_connects": sorted(
            line.removeprefix("BLOCKED-CONNECT ")
            for line in done.stdout.splitlines()
            if line.startswith("BLOCKED-CONNECT")
        ),
    }
    if not passed:
        trial["output"] = done.stdout[-1500:] + done.stderr[-500:]
    print(f"seed {seed}: {'pass' if passed else 'FAIL'} in {trial['seconds']}s", flush=True)
    return trial


def summarize(environments: list[dict[str, Any]]) -> dict[str, Any]:
    """Totals over every environment, with the exact two-sided 95% Clopper-Pearson interval."""
    trials = [t for e in environments for t in e["trials"]]
    failed = sum(not t["passed"] for t in trials)
    low, high = interval(failed, len(trials))
    return {
        "runs": len(trials),
        "failed": failed,
        "ci95": [low, high],
        "ci_method": "Clopper-Pearson, two-sided 95%",
        "environments": environments,
    }


def merge(paths: list[Path]) -> dict[str, Any]:
    """Join shard results. One environment per (OS, arch, Python, code); seeds stay distinct."""
    joined: dict[tuple[str, ...], dict[str, Any]] = {}
    for path in paths:
        for env in json.loads(path.read_text("utf-8"))["environments"]:
            key = (env["os"], env["arch"], env["python"], env["code_sha256"])
            into = joined.setdefault(key, {**env, "trials": []})
            seen = {t["seed"] for t in into["trials"]}
            if seen & {t["seed"] for t in env["trials"]}:
                raise SystemExit(f"{path}: repeats seeds already merged for {key}")
            into["trials"] += env["trials"]
    if len({key[3] for key in joined}) > 1:
        raise SystemExit("shards ran different code (code_sha256 differs); do not merge them")
    return summarize([joined[key] for key in sorted(joined)])


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=100)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--start", type=int, default=1, help="first hash seed (for shards)")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--merge", type=Path, nargs="+", help="join result files, run nothing")
    args = parser.parse_args()
    if args.merge:
        result = merge(args.merge)
    else:
        digest = code_digest()
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            trials = list(pool.map(one, range(args.start, args.start + args.runs)))
        if code_digest() != digest:
            raise SystemExit("the code changed during the trials; run them again")
        environment = {
            "os": platform.system(),
            "os_release": platform.release(),
            "arch": platform.machine(),
            "python": platform.python_version(),
            "jobs": args.jobs,
            "code_sha256": digest,
            "trials": trials,
        }
        result = summarize([environment])
    args.out.write_text(json.dumps(result, indent=1) + "\n", "utf-8")
    print({k: v for k, v in result.items() if k != "environments"})
    if result["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
