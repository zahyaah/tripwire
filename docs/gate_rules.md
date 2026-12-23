# Gate rules

These rules are fixed before the next round of recordings. They are not tuned on any injected
regression, and changing one is a deliberate edit of this file.

## The checks

1. **Per task.** Two-sided Fisher exact test on trial-level pass/fail, baseline against
   candidate. A task is flagged when p < 0.05 and its pass rate moved by more than 0.25.
2. **Aggregate (paired).** Per task, `delta = candidate - baseline`, with re-run trials pooled
   (Rule 1). Two paired sign-flip permutation tests over those per-task deltas:
   **primary** on pass^4, **secondary** on pass^1. The aggregate fails when either test has
   two-sided p < 0.05 and a negative mean delta. The test is exact: it enumerates every
   assignment of signs to the non-zero deltas (2^10 = 1,024 for ten tasks), so no random draw is
   involved. Above 20 non-zero deltas it falls back to 100,000 seeded sign flips (seed 20261226).
   There is no independent tolerance any more; see "Why paired" below.
3. **Cost.** Agent tokens per task may not rise by more than 25%. Reported in dollars as well.

A baseline task is **stable** when it has the same result on every baseline trial (all passed or
all failed) and **flaky** when its results are mixed. Only a flagged, stable task that got worse
is escalated. There is no "forgive one task" rule.

## Rule 1: re-run pooling

Escalation trials are **pooled** with the first sample. They never replace it.

- A task's candidate figures (pass rate, pass^4, Fisher inputs for the aggregate) use the
  candidate's first-sample trials plus its escalation trials together.
- If the baseline task was also re-run, the baseline re-run trials are pooled with the baseline's
  own trials in the same way, so both sides are treated alike.
- Nothing is discarded. A flake that "reverts" on re-run therefore still costs its first-sample
  failures in the aggregate, and the aggregate check can still fail. That is intended.

## Rule 2: escalation in CI

The gate never records anything. It only reads recorded traces, so it needs no API key and costs
nothing in CI.

When a stable task is flagged and has no escalation trials recorded yet, the gate reports
**escalation required**. That is a **warn-and-confirm** state, not a hard failure:

- the gate exits 0 and the action output `passed` stays `"true"`, with `status` set to `warn`;
- the job summary names each task and prints the exact command that records the re-run;
- a person confirms by running that command, committing the new recordings and re-running the
  gate. The gate then returns a firm pass or fail.

The command the gate prints, for a candidate config `<config>` and task `<domain>/<task>`:

```
tripwire run --config <config> --tasks <domain>/<task> --trials 101-120 --mode record
tripwire run --config <baseline-config> --tasks <domain>/<task> --trials 201-220 --mode record
tripwire metrics
```

Warn does not hide a regression that the other checks find: if the aggregate or the cost check
fails, the gate fails whatever the escalation state is.

## Why paired, and what it cannot do

The first aggregate check compared the two mean pass^4 values against `max(0.05, 2 x sigma)`,
sigma being the bootstrap spread of the baseline alone. That treats the two sides as independent.
They are not: both run the same ten tasks, and most of the spread is task difficulty, which
cancels in a per-task difference. On the 8-trial baseline sigma was 0.150 and the tolerance 0.300,
wide enough to hide a drop of 0.229. The paired test removes the between-task variance and
keeps only whether tasks moved the same way.

The old tolerance is **removed, not kept as a secondary guard.** Failing on either check only
adds false failures. In principle the tolerance could still catch one large concentrated drop
(one task collapsing); that case is the per-task Fisher test's job, and the paired test
deliberately ignores it, because one task moving is exactly what a sign-flip test cannot
distinguish from noise.

**Limits, stated before any result was scored:**

- Zero deltas carry no information. With `m` non-zero deltas all of one sign, the smallest
  possible two-sided p is `2 / 2^m`, so p < 0.05 needs `m >= 6`. On a suite where most tasks are
  stable (4/4 against 8/8), pass^4 deltas are mostly zero and the pass^4 test has little power.
  pass^1 moves on every lost trial, so it usually has more non-zero deltas.
- Tasks are the unit of analysis. Trials within a task are correlated, so they are collapsed to
  one delta per task rather than treated as independent.
- Two tests at 0.05 each allow a family-wise false-failure rate up to about 0.10 if they were
  independent. They are strongly correlated (pass^1 and pass^4 move together), so the real rate
  is lower; it is measured, not assumed, by the 1,000 random 4-vs-8 splits of baseline trials
  1-12 in `docs/regressions.md`. If that estimate comes out above 0.05, the fix is to lower the
  per-test alpha in this file, before looking at any injected regression.
- The rule, the alpha, the seed and the enumeration threshold were written here before the
  paired test was run on any injected config.

## Found after the rule was locked: the sign-flip null is not valid for skewed deltas

`scripts/simulate_paired_power.py` (free, no model calls) draws candidate trials at each task's
baseline rate, so nothing changed, and counts how often the rule fails the gate:

| tasks | candidate trials per task | false-failure rate |
|---|---|---|
| 10 | 4, 8, 12, 16 | 0.000 |
| 20 (the ten repeated) | 4 | **0.312** |
| 20 | 8, 12, 16 | 0.016, 0.004, 0.012 |

A sign-flip test assumes each delta is as likely to be positive as negative. pass^4 deltas on a
flaky task are not: with four candidate trials the estimate is usually 0 (small negative delta)
and occasionally 1 (large positive one). Six or more tasks drifting slightly negative then reads
as significant. At ten tasks the problem is hidden because six moved tasks are almost never
reached, so the measured 0.0% on the real baseline splits shows that the rule is power-starved,
not that it is calibrated. Do not widen the suite beyond ten tasks, or use fewer than 8 candidate
trials, until the statistic is replaced by one whose null holds for skewed deltas (a stratified
trial-label permutation is the obvious candidate). Any replacement must be validated on null
splits of the clean baseline and on simulation, never chosen by its result on the injected
regressions.
