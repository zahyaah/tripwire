# ADR-0012: After a statistical failure, run the base too

## Status
Accepted. Not yet run with a real model.

## Date
2026-12-29

## Context
The canary compares a change with stored episodes. The stored rates went stale on `retail/64` while
nobody changed the agent, and 2 of 14 unchanged runs failed. A red canary could not say whether the
change or the baseline was at fault.

## Decision
When a statistical test fails, run the base commit's own code on the same 32 episodes, minutes later,
in its own process and under the same spend ledger. Then test change against base (one-sided exact
stratified permutation on pass^1, alpha 0.05) and report:

- `confirmed`: worse than its own base;
- `unconfirmed`: too close to call, so the stored baseline may be stale;
- `unavailable`: the base could not finish (cap, deadline, no such command in an old base).

**The verdict does not change.** A failed canary stays failed in all three cases.

## Alternatives Considered
Simulated with the measured rates, 4 trials a side (`scripts/simulate_control.py`):

- **Always run both sides and compare only them.** Immune to drift, but a policy-removed agent is
  caught 27% of the time instead of 98%, at twice the cost.
- **Let an unconfirmed result pass.** Rejected for the same reason: it would let real regressions in.
- **Only refresh the stored baseline.** Still needed, but nobody knows when.

## Consequences
| Agent, judged against the stale baseline | Canary fails | Fails and is confirmed |
|---|---|---|
| unchanged | 7.5% | 0.8% |
| domain policy removed (rates from its one canary) | 98% | 54% |
| one task always fails | 100% | 35% |
| stable tasks pass 75% of the time | 95% | 54% |
| stable tasks pass half the time | 100% | 98% |
| every rate falls by a quarter | 98% | 66% |

- `confirmed` is strong evidence. `unconfirmed` is weak: a real regression often gets it.
- On the saved canaries, with every other clean run standing in for the base, the two false failures
  would be confirmed 4 of 13 and 2 of 13 times, and the removed policy 7 of 14. Those two runs were
  picked because they failed, so this overstates how often a false failure is confirmed.
- Expected cost is unchanged for a green canary and about double for a red one, inside the same cap.
