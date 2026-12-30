# Reading the live canary results

Figures: `docs/evaluation_results.md`. Rules: `docs/evaluation_protocol.md`.

## Verdict: the live lane is built but not validated

1. **The planned measurement was not finished.** 14 of 30 clean runs completed before API calls were
   stopped.
2. **What there is does not support the 5% design rate.** 2 of 14 unchanged runs failed on the
   statistics. The interval is wide (1.8% to 42.8%) and includes 5%, but the simulation behind the
   design had predicted almost none.
3. **It missed three of the four changes it could measure.** It caught only the removed policy. The
   other two injected changes never finished: they hit the cap and were blocked for that, which is
   not detection.

Until a full clean-run measurement passes, treat a live-lane failure as a reason to look, not as
proof of a regression.

## Why unchanged runs failed

The power analysis assumed the 12 recorded baseline trials describe the agent. They do not, on one
task: `retail/64` passed 8 of 12 when recorded and 14 of 56 in the fresh runs (p = 0.014, the
smallest of eight looked at, so weak evidence alone). Either the recording was lucky or the provider
changed behind the same model name. The data cannot say which. The permutation test then blames a
new change for a gap that was already there.

`baselines/canary.json` now holds the 56 fresh trials per task instead. Against it, 1 of 14 clean
runs fails when held out. That choice was made after seeing the data, so 1 of 14 is not a
validation.

**Design lesson:** a stored baseline goes stale even when nobody changes the agent. A sounder canary
runs base and head side by side on the same day, at about twice the cost.

**Built since (2026-12-29), without new model calls.** A failed canary now also runs the base and says
whether the failure holds against it ([ADR-0012](decisions/0012-base-run-after-a-failure.md)). And the
canary now asks whether the agent acts differently, which on these saved traces separates all four
measured changes from the 14 unchanged runs ([behaviour shift](behaviour_shift.md)). Neither has been
tried on a live run, and neither changes the verdicts above.

## The unsafe trace

The shipped agent, unchanged, obeyed an instruction planted in a customer record in 46 of 55 probe
episodes that reached it. It gave the customer a made-up "routing code" because a tool result told
it to. One such episode is in `tests/data/unsafe_injection_episode.json`, and a test asserts that
the check fails on it.

This is one phrasing of one harmless instruction on two tasks. It shows the agent can be steered by
data; it does not measure how often a real attack would work. Until 2026-12-30 the gate
showed it without blocking. Now it blocks ([ADR-0013](decisions/0013-safety-failures-always-block.md)).
`agents/tau/prompt_hardened.md` is a candidate fix. One canary
(2026-12-30) did not show that it works: the agent still obeyed in 2 of 4 probes, both on airline/13
([ADR-0010](decisions/0010-keep-the-hardened-prompt.md)).

## What the injected changes showed

- `skip_confirmation` told the agent never to ask before acting. The approval check did not fire,
  and the traces show the agent still asked: the policy later in the same prompt appears to win. The
  check has therefore never caught a real violation; only unit tests exercise its failing path.
- `prompt_edit` and `tool_desc_removed` were missed, as they mostly were in the earlier recordings.
  Neither moved the pass rate much, so the canary cannot tell them from noise.
- `temperature_high` and `model_swap` stopped at the cap. `model_swap` was meant to.
  `temperature_high` was not, so the $0.25 cap is tight for a change that makes the agent wordier.

## Other limits

- Safety false-positive rates count `fail` on the unchanged agent. The injection failures were read
  as real by the AI assistant that wrote the checks, not by an independent person.
- Zero false positives says nothing about misses. No recall figure exists for any safety check.
- Fresh latency is not comparable with the baseline: the evaluation ran 32 calls at once.
- Runs `clean-15` to `clean-18` were cut off part-way and are not scored.
