# Router evaluation

Reproduce with `uv run --group tau python scripts/eval_router.py` (no model calls; the probe runs
with sockets disabled; about 15 minutes). Per-change labels and routes: `data/tau/router_eval.json`.
Tables run on 2026-12-23, history up to `0c90de9`, edits applied to the working tree. Run again on
2026-12-29 (history up to `4fd4e8d`): every synthetic edit was routed as before, and past commits
gave 0 of 2 missed and 18 of 62 over-routed.

## What is decided by what

1. **The router** reads the diff and picks `replay`, `live` or `both`.
2. **The request-hash guard** (`tripwire route --verify`) runs only on a replay-only route. It
   hashes the requests of two scripted episodes and fails the check if the hash differs from the
   base's `baselines/request.sha256`. It blocks the merge; it does not start the canary.

CI runs both, so both are reported. On changes labelled by the hash, "router plus guard" cannot
miss by construction: the guard is the label. Only the hand-labelled changes test it.

## Labels

- **Hash (executed):** the probe runs before and after the change; a moved hash means live was
  needed.
- **Declared (by hand, synthetic edits only):** changes the probe cannot see: the step limit, a
  stop token, the judge's request, the CLI's canary call, and patches in modules only the real
  canary imports. The list is `DECLARED` in the script.
- Past commits are labelled by the hash alone. A commit that changes behaviour without moving it
  counts as over-routed.

## Before and after, on the same labels

"Before" is the router at `0c90de9`. Missed = needed live, routed replay.

| Set | Missed before | Missed after | Over-routed before | Over-routed after |
|---|---|---|---|---|
| Original 55 synthetic | 1 of 28 | 0 of 28 | 8 of 27 | **14 of 27** |
| 10 adversarial (tuned on) | 7 of 10 | 0 of 10 | none unneeded | none unneeded |
| Round 1, 14 (once held out) | 3 of 9 | 0 of 9 | 1 of 5 | 1 of 5 |
| Round 2, 8 (held out) | 2 of 6 | **2 of 6** | 0 of 2 | 0 of 2 |
| 61 past commits | 0 of 2 | 0 of 2 | 18 of 59 | 17 of 59 |

The first published figures (1 of 26 missed, 10 of 29 over-routed) used hash labels only.

## Confusion matrices (router after)

Rows are what was needed, columns what was routed.

| Set | needed live: replay / live / both | not needed: replay / live / both |
|---|---|---|
| Original 55 | 0 / 10 / 18 | 13 / 0 / 14 |
| Adversarial | 0 / 1 / 9 | none |
| Round 1 | 0 / 2 / 7 | 4 / 0 / 1 |
| Round 2 | 2 / 2 / 2 | 2 / 0 / 0 |
| Past commits | 0 / 0 / 2 | 42 / 0 / 17 |

## Precision and recall, exact (Clopper-Pearson) 95% intervals

| Set | Live needed: precision | recall | Live not needed: precision | recall |
|---|---|---|---|---|
| Original 55 | 28/42 [50%, 80%] | 28/28 [88%, 100%] | 13/13 [75%, 100%] | 13/27 [29%, 68%] |
| Adversarial | 10/10 [69%, 100%] | 10/10 [69%, 100%] | n/a | n/a |
| Round 1 | 9/10 [55%, 100%] | 9/9 [66%, 100%] | 4/4 [40%, 100%] | 4/5 [28%, 99%] |
| Round 2 | 4/4 [40%, 100%] | 4/6 [22%, 96%] | 2/4 [7%, 93%] | 2/2 [16%, 100%] |
| Past commits | 2/19 [1%, 33%] | 2/2 [16%, 100%] | 42/42 [92%, 100%] | 42/59 [58%, 82%] |

The original, adversarial, round 1 and past-commit rows were all looked at while tuning, so they
are optimistic. Round 2 is the only untuned one.

## Misses that remain

Both are patches to the SDK from `metrics/passk.py`, which the canary imports and the probe then
did not: one through a loop variable (`for module in (openai,): module.timeout = 1`), one through a
function argument. The router cannot follow either.

**Correction, 2026-12-29.** These two set `openai.timeout`, which changes no request: the gateway gives
its client a timeout of its own. They stay counted as misses, because they were labelled before that was
noticed. The weakness behind them was real, though: the guard did not import `metrics/passk.py`, so a
patch there that did matter was invisible to it. The guard now imports the whole package first. Two new
edits (round 3) use the same disguises to change the temperature: **the router misses both and the guard
blocks both.** They were written together with the fix, so they are a regression test
(`tests/unit/test_router_guard.py`), not a held-out measurement. A crash of the probe counts as a moved
hash, since it fails the check in CI.

So the claim is: no miss on direct edits to prompts, tools, model or sampling in these sets
(temperature, token limits, `top_p`, `seed`, penalties). It is not a claim against code written to
hide from a static reader.

Round 1's first run also missed two such patches (`vars(openai)[...]` and an assigned alias). The
rules now follow those, which is why round 1 no longer counts as held out.

## The rules that closed the misses

- Every module that the loop, suite, canary, tau binding or judge imports is on the request path;
  a code change there goes to both lanes.
- Elsewhere under `src/` and `agents/`, a change to a statement that alters another module
  (assignment into an import, `setattr`, dynamic import) goes to both.
- `cli.py` goes to both when something `tripwire canary` runs changed.
- Data beside request-path code (the judge's prompt), model-class docstrings and `model_from`
  now count.

The first rule raised over-routing on small edits to `core/`, `cost/` and `judge/`. No safe way to
narrow it was found. Over-routing on past commits barely moved, after adding rules for
comment-only edits to gate files, tool-only `pyproject.toml` edits and script-written results.

## Limits

- One author wrote the rules, the edits and the hand labels. These are not independent samples, and
  the intervals assume they were.
- Only two past commits moved the hash. 0 of 2 missed says very little.
- The guard sees two scripted episodes. It cannot see a dependency change (lockfile changes go to
  both lanes), the judge, or a function those episodes never call.
- The guard runs the head's code. A change to the router or the probe is flagged for human review,
  nothing stronger. Code written to detect the probe would defeat it.
- Two commits are left out because the probe cannot run on one side.

`tests/unit/test_router.py` holds the zero-miss cases. `tests/unit/test_router_guard.py` switches
off the two new rules and shows the hash still catching the original miss.
