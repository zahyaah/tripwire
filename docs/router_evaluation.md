# Router evaluation

Written from `scripts/eval_router.py`. Ground truth is executed: the request probe runs on both sides
of each change, and a moved hash means the live lane was needed. The router sees only the diff.

"Correct" covers whether the live lane was chosen. Limits:

- The rules and the synthetic edits have the same author, so the edits are not an independent sample.
- Only two past commits needed the live lane. 0 of 2 missed says very little.
- The probe cannot see a dependency change, because it does not rebuild the environment. The router
  sends every lockfile change to both lanes.
- Nor can it see a request path its two scripted episodes never reach.

## First measurement

Synthetic edits: 44 of 55 correct, 1 of 26 under-routed, 10 of 29 over-routed. Past commits: 25 of 51
correct, 0 of 2 under-routed, **26 of 49 over-routed**, mostly commits of recordings and CI files.

## After sending those files to replay

Measured on the same changes that prompted the fix, plus one new commit, so it is optimistic.

### Synthetic edits

| Changes | Correct | Under-routed (missed) | Over-routed (wasted) |
|---|---|---|---|
| 55 | 44 (80%) | 1 of 26 that needed live | 10 of 29 that did not |

- under-routed: `src/tripwire/core/store.py: from openai.resources.chat.completions import Comp`
- over-routed: `data/tau/configs.toml: max_steps = 30`
- over-routed: `agents/tau/loop.py: _RESULT_TRUNCATE_BYTES = 16_384`
- over-routed: `agents/tau/loop.py: HARNESS_VERSION = "0.1.0"`
- over-routed: `agents/tau/loop.py: steps = sum(conversation.calls.values())`
- over-routed: `src/tripwire/llm/gateway.py: json.dumps(payload, sort_keys=True`
- over-routed: `src/tripwire/bench/tau_binding.py: id=f"tripwire-{self._task.id}"`
- over-routed: `src/tripwire/bench/quota.py: requests_per_minute=20,`
- over-routed: `src/tripwire/bench/quota.py: RETRY_DELAYS_S = (10.0, 20.0, 40.0)`
- over-routed: `src/tripwire/bench/suite.py: MAX_TRANSIENT_IN_A_ROW = 2`
- over-routed: `src/tripwire/bench/protocol.py: "###OUT-OF-SCOPE###")`

### This repo's own commits

| Changes | Correct | Under-routed (missed) | Over-routed (wasted) |
|---|---|---|---|
| 52 | 39 (75%) | 0 of 2 that needed live | 13 of 50 that did not |

- over-routed: `3b6fd80 feat(bench): derive expected agent actions from τ²-bench task data`
- over-routed: `4cc6c3e fix(gateway): normalize streamed completions before recording`
- over-routed: `562ad70 chore: remove the inbox-triage half`
- over-routed: `ac9c751 refactor: simplify gateway, trace store, loop, judge, assertions and gate; strict ruff/mypy/eslint`
- over-routed: `8c40f17 fix(tau): never score network failures, and protect the quota and context limits`
- over-routed: `0c21ded refactor: cut dead spans, fields and duplicate code`
- over-routed: `b54d2fc docs: drop references to removed specs`
- over-routed: `9299ba5 fix(ci): pin Python 3.12; tau2 imports audioop, which 3.13 removed`
- over-routed: `a6ed3b3 docs: pre-register the live canary protocol; exact permutation test, Holm, power analysis`
- over-routed: `ba7ed3d feat(safety): five trace checks, developed on the recorded episodes`
- over-routed: `3a6de94 feat(cost): hard spend cap, reserved before every live call`
- over-routed: `ade7170 feat: live canary lane, exact replay lane, request fingerprint`
- over-routed: `e42bce3 feat: change router with request-hash guard, two-lane workflow, known-failure list`

2 commits left out: the probe does not run on one side.

The under-routed edit is deliberately hostile: a file the rules call harmless patches the SDK at
import. `tripwire route --verify` fails it, because the request hash moves.

## Re-measured after the security and evidence work (2026-12-23)

Same router rules. Synthetic edits: unchanged, 44 of 55. Past commits, now including this work:
43 of 59 correct, 0 of 2 under-routed, 16 of 57 over-routed. Two commits are left out because the
probe cannot run on one side.
