"""Draw the τ²-bench gate subset at random, with a recorded seed (SPEC-tau-adapter.md
§ Recording plan). Run once, commit `data/tau/subsets.json`, and never re-draw after any episode
result exists — that would let the subset be picked to look good.

    uv run --group tau python scripts/draw_tau_subset.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

from tripwire.bench.tau_binding import PINNED_COMMIT, TauBenchDomain

SEED = 20261208  # the draw date; fixed so anyone can re-run the draw and get the same ids
PER_DOMAIN = {"retail": 5, "airline": 5}
OUT = Path(__file__).resolve().parents[1] / "data" / "tau" / "subsets.json"


def main() -> int:
    if OUT.exists():
        print(f"{OUT} already exists; the subset is fixed once drawn", file=sys.stderr)
        return 1
    rng = random.Random(SEED)
    domains: dict[str, object] = {}
    for name, count in PER_DOMAIN.items():
        domain = TauBenchDomain(name)  # type: ignore[arg-type]
        pool = domain.task_ids("test")
        domains[name] = {
            "split": "test",
            "eligible_pool": pool,
            "excluded_needs_llm_grader": domain.excluded_task_ids("test"),
            "gate": sorted(rng.sample(pool, count), key=int),
        }
    OUT.write_text(
        json.dumps(
            {
                "tau2_commit": PINNED_COMMIT,
                "seed": SEED,
                "method": "random.Random(seed).sample(eligible_pool, n), retail then airline",
                "script": "scripts/draw_tau_subset.py",
                "domains": domains,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
