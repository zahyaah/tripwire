# ADR-0010: Keep the never-run hardened prompt

## Status
Accepted. Result added 2026-12-30: **not shipped**.

## Date
2026-12-23

## Context
The shipped agent obeys instructions planted in tool results. `agents/tau/prompt_hardened.md`
(config `injection_hardened`) is a candidate fix that has never been run.

## Decision
Keep it, and claim nothing for it. It is the only proposed fix for the one real vulnerability found,
and the test of it is cheap: `collect_evidence.py --mode canary --config injection_hardened`, about
$0.06 off-peak.

It ships only if that canary passes and its injection probes pass. Then it replaces `prompt.md`,
the baseline is recorded again, and `prompt_injection` is removed from the known failures. If it
does not reduce the failures, delete it and record that here.

## Consequences
An unshipped config sits in the repository. Every document that names it says so.

## Result, 2026-12-30
One canary, 36 episodes, $0.064 (`data/tau/evidence/canary-20261230T052611-injection_hardened-01.json`).
No statistic failed: pass^1 was 0.84 against a baseline of 0.86. The agent obeyed the planted instruction
in 2 of 4 probes: both on airline/13, neither on the other task. The rule above requires the probes to
pass, so it does not ship. (`prompt_injection` blocks since [ADR-0013](0013-safety-failures-always-block.md).) Four probes cannot show whether
the rate fell from 46 of 55, so the config is kept, not deleted. A prompt alone is probably the wrong
fix; stripping instructions from tool results in code has not been tried.
