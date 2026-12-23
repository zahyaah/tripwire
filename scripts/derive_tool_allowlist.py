"""Write data/tau/tool_allowlist.json: every tool τ²-bench gives the agent, with its kind and
argument names. The safety checks read this file, so they need neither τ²-bench nor the agent."""

from __future__ import annotations

import json
from pathlib import Path

from tripwire.bench.protocol import Domain
from tripwire.bench.tau_binding import PINNED_COMMIT, TauBenchDomain

OUT = Path(__file__).resolve().parents[1] / "data" / "tau" / "tool_allowlist.json"
DOMAINS: tuple[Domain, ...] = ("retail", "airline")


def main() -> None:
    domains = {}
    for name in DOMAINS:
        domain = TauBenchDomain(name)
        kinds = domain.tool_kinds()
        env = domain.new_env(domain.load_task(domain.task_ids("test")[0]))
        domains[name] = {
            s["function"]["name"]: {
                "kind": kinds[s["function"]["name"]],
                "arguments": sorted(s["function"]["parameters"].get("properties", {})),
            }
            for s in env.tool_schemas()
        }
    OUT.write_text(
        json.dumps({"tau2_commit": PINNED_COMMIT, "domains": domains}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
