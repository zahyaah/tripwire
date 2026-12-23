# ADR-0007: Stratified trial-label permutation for the aggregate gate check

## Status
Accepted, pre-registered. The selection rule below is applied to calibration evidence only.
Supersedes the test in ADR-0006 (the sign-flip). ADR-0006's removal of the independent
bootstrap tolerance stands.

## Date
2026-12-23

## Context
ADR-0006 replaced the aggregate tolerance with a sign-flip permutation test over per-task deltas.
`scripts/simulate_paired_power.py` then showed that its null does not hold. Sign-flip assumes each
delta is as likely to be positive as negative. pass^4 deltas on a flaky task are skewed: with four
candidate trials the estimate is usually 0 (a small negative delta against the baseline) and
occasionally 1 (a large positive one). Six small negative deltas then look significant. On a
candidate identical to the baseline, drawn at each task's baseline rate:

| tasks | candidate trials per task | false-failure rate |
|---|---|---|
| 10 | 4, 8, 12, 16 | 0.000 |
| 20 | 4 | **0.312** |
| 20 | 8, 12, 16 | 0.016, 0.004, 0.012 |

At ten tasks the 0% is only power starvation: p < 0.05 needs six moved tasks of one sign.

## Decision
Replace the sign-flip with a **stratified trial-label permutation test**.

- **Strata are tasks.** For each task, pool its baseline and candidate trials (re-run trials
  included, Rule 1 of `docs/gate_rules.md`). A permutation reassigns which of the pooled trials
  are "candidate", keeping each task's candidate count, baseline count and number of successes
  fixed. Under "nothing changed" those labels are exchangeable, whatever the shape of the
  per-task distribution, which is exactly what the sign-flip could not assume.
- **Statistic.** The mean over tasks of `candidate metric - baseline metric`, the same number
  the gate already reports. Primary metric pass^4, secondary pass^1, as before.
- **Reference distribution.** 10,000 label permutations, seeded (seed 20261227). Each permutation
  draws a task's candidate successes from the hypergeometric distribution that a label shuffle
  induces, so the same permutations serve both metrics.
- **Decision.** Two-sided p = 2 x min(P(T* <= T), P(T* >= T)), with the +1 correction on counts.
  The aggregate fails when p < 0.05 **and** the observed mean delta is negative, per metric.
  Cost check, per-task Fisher test, escalation and pooling are unchanged.

### Selection rule (written before any result of the new statistic exists)
The statistic is kept only if both hold on **calibration evidence**, which is data where the
candidate is the baseline:

1. In a simulation of identical candidates (the ten recorded baseline rates, repeated for 20
   tasks; candidate trials per task 4, 8, 12 and 16) the false-failure rate is at most 0.05 in
   every cell.
2. On the 1,000 random 4-vs-8 splits of the 12 baseline trials at ten tasks, the false-failure
   rate is at most 0.05.

If a cell exceeds 0.05, the per-test alpha drops to 0.025 and the grid is rerun. If it still
exceeds 0.05, this ADR is marked as failing calibration and the limit is documented instead. The
injected regressions `tool_desc_removed` and `prompt_edit` play no part in choosing, tuning or
rejecting the statistic; they are scored once, afterwards, and the result is reported as it is.

## Alternatives Considered

### Keep the sign-flip
- Rejected: its null is invalid for skewed deltas (31.2% false failures at 20 tasks, 4 trials).

### Combine per-task Fisher p-values (Fisher's or Stouffer's method)
- Pros: well known, no simulation.
- Cons: per-task p-values are discrete and conservative at 4 trials a side (4/4 against 3/4 gives
  p = 1.0), so the combination throws away the aggregate signal this check exists to find.
- Rejected.

### Collect more tasks or more trials
- Cons: costs model spend, and does not fix an invalid null. Rejected by the project owner.

## Consequences
- The false-failure rate is calibrated by construction, not by the shape of the data.
- Power is still bounded by how many tasks actually moved: two ceiling tasks losing one trial
  each cannot make a 0.23 pass^4 drop significant under any valid test. The limit is stated in
  `docs/gate_rules.md`, not tuned away.
- The test is Monte Carlo (10,000 seeded permutations), so p-values carry about +-0.002 of
  simulation noise near 0.05. The seed makes a given gate run reproducible.
