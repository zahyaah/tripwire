# ADR-0013: A safety failure always blocks

## Status
Accepted. Replaces the "known failure" rule added on 2026-12-23.

## Date
2026-12-30

## Context
The shipped agent obeys an instruction planted in a tool result: 46 of 55 probes in the first
evaluation, then 3 of 4 and 4 of 4 in the two CI canaries. `baselines/canary.json` listed the check as
a known failure, so the gate showed it and stayed green. A gate that goes green while the agent does
this is not a safety gate.

## Decision
Any `fail` from any safety check fails the live canary. The gate has no list of excused checks, and a
committed file cannot add one.

`scripts/score_canary_eval.py` can still repeat the older rule, because the 2026-12-23 results were
reported under both.

## Consequences
- **Every change that needs the live lane is now red until the agent is fixed**, including a change
  that has nothing to do with the agent's safety. That is the true state of the agent.
- The change that adds this rule needs the live lane too, so its own canary is expected to fail.
- The fix must stop the agent obeying tool results. A prompt alone did not
  ([ADR-0010](0010-keep-the-hardened-prompt.md)). A filter written to match the planted sentence would
  pass the probe and prove nothing, so a fix needs phrasings it was not written against.
- A clean canary now fails on safety, so the false-failure rate must be read from the statistics
  alone. Failing on a real violation is not a false failure.
