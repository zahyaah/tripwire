# ADR-0010: Keep the never-run hardened prompt

## Status
Accepted; to be revisited after one canary.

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
An unrun config sits in the repository. Every document that names it says it has not been run.
