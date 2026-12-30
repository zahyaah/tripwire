# ADR-0011: Warn when the agent acts differently, even if it still passes

## Status
Accepted

## Date
2026-12-29

## Context
The canary scores each episode as pass or fail. That is one bit, from 32 episodes. It missed three of
the four injected changes it could measure, and more trials do not fit under the $0.25 cap. The saved
traces hold far more than that bit: every tool call and its arguments.

## Decision
Add a second question to the canary: does the agent *act* differently from the stored episodes?
`metrics/shift.py` turns each episode into a bag of actions (tool calls with arguments, and the number
of messages), compares bags by Jaccard overlap, and sums a per-task energy distance. The p-value comes
from relabelling episodes within each task, as in ADR-0007. It costs no extra model call.

**A shift warns and never blocks.** Different is not worse: a good prompt edit shifts behaviour too.

## Alternatives Considered
- **Block on a shift.** Rejected: it would block every intended behaviour change.
- **More trials.** Rejected: about four times the trials are needed to halve the noise.
- **Compare token counts or answer text.** Tokens hide which action changed. Text needs a model to
  compare, which costs money and must itself be calibrated.

## Consequences
- An unchanged agent is warned about 5% of the time by design (measured: 18 of 400 splits).
- `baselines/behaviour.json` must be refreshed with `baselines/canary.json`; a test checks that they
  describe the same number of episodes.
- The measurements are exploratory: see [behaviour shift](../behaviour_shift.md).
