# ADR-0008: Two lanes and a router

## Status
Accepted. The live lane is experimental until its false-failure rate has been measured in full.

## Date
2026-12-23

## Context
The gate replayed recordings and was described as gating prompt, tool and model changes. It could
not: those changes alter the requests that were recorded, so there is no recorded answer to replay.

## Decision
- **Replay lane** for harness code, compared exactly with a snapshot. The earlier statistical test
  on replayed trials was the wrong tool: a replay has no sampling noise, and the test could pass a
  bug that flipped one task.
- **Live canary lane** for model-facing changes: fresh calls, a cap reserved before each call, five
  safety checks, blocked on anything short of a complete run.
- **Router** on the diff, with a guard that hashes the real requests.

## Alternatives considered
- **Always run live.** Simplest and never misroutes. Rejected: it spends on every documentation
  change and puts provider noise in front of every merge.
- **Route on the request hash alone.** More accurate than the path rules on everything the probe
  reaches. Rejected as the only signal: it is blind to dependency changes and unprobed paths.
  Kept as the guard.
- **Base and head side by side in the canary.** Removes stale-baseline error, which the evaluation
  showed to be real. Costs about twice as much. Not built; it is the recommended next step.

## Consequences
- An accepted prompt change needs the baseline recorded again, which costs about $0.22.
- Without an API key secret, changes that need the live lane stay blocked.
- The router over-routes some harmless harness edits, at about $0.11 each.
