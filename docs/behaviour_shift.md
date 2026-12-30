# Behaviour shift: figures

Rebuild with `scripts/measure_shift.py` (no model call). Raw output: `data/tau/shift_eval.json`.
Why it exists: [ADR-0011](decisions/0011-behaviour-shift-warning.md).

**Exploratory.** The test was designed on 2026-12-29, after the pass/fail results on these traces were
known. The distance, statistic, alpha and seed were fixed before its first run and not changed after
it. It has not been tried on a change recorded later.

## Live canaries: 4 fresh trials against 56 of the unchanged agent, 8 tasks

| Change | Pass/fail statistics, registered rule | Behaviour shift |
|---|---|---|
| `policy_removed` | caught | seen, p 0.0005 |
| `prompt_edit` | missed | seen, p 0.0005 |
| `tool_desc_removed` | missed | seen, p 0.0005 |
| `skip_confirmation` | missed | seen, p 0.017 |
| unchanged, each of 14 runs against the other 13 | 2 of 14 failed | 0 of 14 flagged, lowest p 0.055 |
| unchanged, 400 random 4-trial splits | not measured | 18 of 400 flagged (4.5%) |

0.0005 is the smallest p that 2,000 relabellings can give. `temperature_high` and `model_swap` stopped
at the spend cap, so they are not measured.

## Older recordings: 4 trials against 12, 10 tasks

A second data set, recorded separately, with a smaller baseline.

| Change | Result |
|---|---|
| `tool_desc_removed` | seen, p 0.002 |
| `prompt_edit` | **missed**, p 0.059 |
| unchanged, trials 1-4 against 5-12 | not flagged, p 0.24 |

So the size of the stored baseline matters, and 4 of 4 above should not be read as a detection rate.

## First CI run, 2026-12-30

The first CI canary ran on a pull request that changes only the judge, so the agent was unchanged. The
test still flagged it: p 0.015, most on airline/13. That is a false alarm at the 5% level, or a change
on the provider's side since 2026-12-23. One run cannot tell which. The warning blocked nothing.

A [second CI run](https://github.com/zahyaah/tripwire/actions/runs/52726652262) the same day, agent again unchanged, saw no shift (p 0.40). So the
test has flagged one of two unchanged CI runs, which is too few to give a rate.

## Sixteen new unchanged runs, 2026-12-30

These runs were made after the test was designed. It flagged 1 of 16 (`clean-30`, p 0.026; 6.2%, 95% CI
0.2% to 30.2%), in line with its 5% level. The run it flagged is not the one the pass/fail statistics
failed (`clean-21`, shift p 0.058).

## Limits
- One canary per change. No detection rate can be claimed from that.
- The four changes ran before the clean runs, on the same day. A provider change between them would
  look like a shift.
- A shift says where to look (it names the furthest tasks), not whether the change is bad.
- It cannot see changes in wording that leave the tool calls and message count alone.
