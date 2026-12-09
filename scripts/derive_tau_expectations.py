"""Write `data/tau/expectations.json`: each eligible τ²-bench test task's expected agent actions,
plus each domain's write tools (SPEC-tau-assertions.md § Expectations file).

Derived only from τ²-bench's own task data at the pinned commit; never edit the output by hand.

    uv run --group tau python scripts/derive_tau_expectations.py           # write the file
    uv run --group tau python scripts/derive_tau_expectations.py --check   # exit 1 if stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from tripwire.bench.tau_binding import PINNED_COMMIT, TauBenchDomain

OUT = Path(__file__).resolve().parents[1] / "data" / "tau" / "expectations.json"


def derive() -> dict[str, Any]:
    domains: dict[str, Any] = {}
    for name in ("retail", "airline"):
        domain = TauBenchDomain(name)  # type: ignore[arg-type]
        kinds = domain.tool_kinds()
        domains[name] = {
            "write_tools": sorted(tool for tool, kind in kinds.items() if kind == "write"),
            "tasks": {
                task_id: domain.expected_actions(task_id) for task_id in domain.task_ids("test")
            },
        }
    return {
        "tau2_commit": PINNED_COMMIT,
        "split": "test",
        "source": "task.evaluation_criteria.actions where requestor == 'assistant'",
        "script": "scripts/derive_tau_expectations.py",
        "domains": domains,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = json.dumps(derive(), indent=2, sort_keys=False) + "\n"
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"{OUT} is stale; rerun without --check", file=sys.stderr)
            return 1
        print(f"ok: {OUT} matches the pinned τ²-bench data")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
