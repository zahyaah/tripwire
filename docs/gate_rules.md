# Rules of the offline comparison (`tripwire gate`)

This page covers `tripwire gate`, which compares two recorded metrics reports. The two-lane merge
gate has its own rules: `docs/evaluation_protocol.md` for the live lane, exact comparison for the
replay lane. The sign-flip test described below **failed calibration** and is not used.

These rules are fixed before the next round of recordings. They are not tuned on any injected
regression, and changing one is a deliberate edit of this file.

## The checks

1. **Per task.** Two-sided Fisher exact test on trial-level pass/fail, baseline against
   candidate. A task is flagged when p < 0.05 and its pass rate moved by more than 0.25.
2. **Aggregate (stratified permutation, ADR-0007).** Per task, `delta = candidate - baseline`
   with re-run trials pooled (Rule 1). The statistic is the mean of those deltas, primary on
   pass^4 and secondary on pass^1. Its reference distribution comes from relabelling the pooled
   baseline and candidate trials **within each task**, so every task keeps its trial counts and
   its number of successes (10,000 seeded permutations, seed 20261227). The aggregate fails when
   two-sided p < 0.05 and the mean delta is negative, on either metric. There is no independent
   tolerance (ADR-0006).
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

**Consequence of the permutation test:** when the flagged task is the only one that can vary (the
rest always pass or always fail), the aggregate test reduces to that task's own exact test and
fails with it, so there is nothing left to escalate. Warn-and-confirm is reached when other
tasks that can vary dilute the evidence, as the flaky tasks of a real suite do.

## Why a stratified permutation, and what it can and cannot detect

The first aggregate check compared the two mean pass^4 values against `max(0.05, 2 x sigma)`,
sigma being the bootstrap spread of the baseline alone. That treats the two sides as independent;
they cover the same tasks. On the 8-trial baseline the tolerance was 0.300 and hid a 0.229 drop.
It is removed, not kept as a guard: failing on either check only adds false failures, and one task
collapsing is the per-task Fisher test's job.

The replacement (ADR-0006) was a sign-flip test on the per-task deltas. Simulation showed its null
is invalid: it assumes a delta is as likely to be positive as negative, but pass^4 deltas on a
flaky task are skewed (usually a small negative one, rarely a large positive one). Identical
candidates failed it **31.2%** of the time at 20 tasks with 4 candidate trials. The stratified
permutation (ADR-0007) keeps each task's counts and relabels trials within the task, so its null
holds whatever the shape of the deltas.

**Calibration** (candidate drawn at each task's baseline rate, so any failure is a false failure;
`scripts/simulate_gate_calibration.py`, 8 baseline trials, 1,000 repetitions, 2,000 permutations):

| tasks | candidate trials per task | sign-flip false-failure rate | stratified permutation |
|---|---|---|---|
| 20 | 4 | 0.312 | 0.001 |
| 20 | 8, 12, 16 | 0.016, 0.004, 0.012 | 0.002, 0.000, 0.000 |
| 10 | 4, 8, 12, 16 | 0.000 | 0.002, 0.001, 0.000, 0.000 |

At the production setting (10,000 permutations) the 20-task, 4-trial cell gives 0.003 over 300
repetitions, and the 1,000 random 4-vs-8 splits of the real baseline trials 1-12 (ten tasks) fail
the gate 6 times (0.6%), with 2 of those splits asking for a re-run. The test is conservative:
discreteness and the many tasks that cannot vary keep it well under the nominal 0.05.

**Sensitivity bound.** The sign-flip needed six of ten tasks to move the same way. The
permutation test has no such count floor, but it still cannot see what the data do not contain.
The clearest case is a ceiling suite: ten stable tasks, 4 candidate trials each, each moved task
losing exactly one trial (`8/8 -> 3/4`). With an 8-trial baseline it is detected when at least
**four** of ten tasks do this (p = 0.025; three give 0.077). With a 4-trial baseline (`4/4 ->
3/4`) it needs at least **six** (p = 0.029; five give 0.068). A single task losing one trial is
never detected; a single task collapsing (`8/8 -> 0/4`) is (p about 0.004). Two ceiling tasks
losing one trial each (p = 0.22) cannot make a 0.2 pass^4 drop significant: a lost trial on a
task with 8/8 behind it is not unlikely. Selection bias remains a stated limit: a
re-run happens only after a bad first sample, then is pooled.

**Rules fixed before any result of the final statistic existed:** the statistic, alpha, seed,
permutation count and the selection rule were written in ADR-0007 before it was implemented. The
injected regressions were scored once, afterwards, and play no part in the choice.
