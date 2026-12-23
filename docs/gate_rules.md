# Gate rules

These rules are fixed before the next round of recordings. They are not tuned on any injected
regression, and changing one is a deliberate edit of this file.

## The checks

1. **Per task.** Two-sided Fisher exact test on trial-level pass/fail, baseline against
   candidate. A task is flagged when p < 0.05 and its pass rate moved by more than 0.25.
2. **Aggregate.** The candidate's mean pass^4 may not fall below the baseline's by more than
   `max(0.05, 2 x sigma)`, where sigma is the bootstrap standard deviation of the baseline's own
   mean pass^4 (at least 1,000 resamples of tasks and trials, fixed seed). It is applied once.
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
