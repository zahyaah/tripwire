# TripWire

**A harness regression gate for one tool-calling agent on τ²-bench, plus an experimental live
canary for prompt, tool and model changes.**

**Scope contract.** TripWire catches harness, parser and code regressions in replay, and large
drops in pass rate and five kinds of unsafe action in a live canary. It does not catch prompt,
tool-description or model changes in replay, or small drops anywhere. Replay costs $0 per run once
the recordings exist. The live lane has a hard cap of $0.25 per pull request.

| Lane | Catches | Does not catch | Cost | Status |
|---|---|---|---|---|
| **Replay** | harness bugs, parser regressions, tool-call and scoring errors | **prompt, tool-description, or model changes** | $0 per run, once recorded | working |
| **Live canary** | large drops in pass rate, five safety violations | small drops: a 10% fall is missed about 3 times in 4 | hard cap $0.25 per PR | **built, not validated** |

The canary is not validated because its false-failure measurement stopped at 14 of 30 planned runs,
and 2 of those 14 failed an unchanged agent. That count uses a safety rule amended after the runs
started; under the rule as registered, all 14 failed. Do not trust a red canary without looking.

Full boundaries: [scope contract](docs/scope_contract.md), written before the two-lane code.

## How a change is gated

1. **Router** reads the diff and picks replay, live, or both.
2. **A guard checks the router.** A scripted episode hashes everything sent to the model. If a change
   went to replay only and that hash moved, the PR fails as misrouted.
3. **Replay** re-runs 120 recorded episodes. Each whole trace must match the snapshot after
   [normalization](#replay-normalization); a mismatch shows the tool-call diff.
4. **Live canary** runs 36 fresh episodes. Each call is refused if it could pass the cap. Cap
   reached, the 15-minute deadline, no key, or a missing trial means blocked, never passed. A failed
   canary shows each worse task's tool-call diff and, while the cap allows, a judge's reading.

### Replay normalization

Compared: every model call (request hash, stop reason, token usage, error), every tool call (name,
arguments, result, error) and the run record (reward, outcome, error, config, prompt hash).
Ignored: ids, timestamps, latency, derived dollar cost, the replay mode and the cache-hit flag.

## Your key in CI

The live lane uses your own `DEEPSEEK_API_KEY`, stored as a secret of the `live-canary`
environment: `main` only, required reviewer. `gate` is a required check on `main`; it stops
mistakes, not a hostile pull request, which can report its own. No pull request run can reach the
key, so a change that needs the live lane waits for a maintainer:

```
gh workflow run eval.yml --ref main -f sha=<full commit> -f pr=<number>
```

**The live lane has not yet run in CI: PENDING.** A collaborator or approved code can still read the
key or edit the cap, so use a small prepaid balance. Threat model:
[ADR-0009](docs/decisions/0009-byok-threat-model.md).

## What was measured

| Question | Answer |
|---|---|
| Injected changes caught by the canary | **1 of 6.** Caught: domain policy removed (Holm p 0.0001). Missed: 3. Never finished, stopped at the cap: 2 |
| Unchanged replay failed by the replay lane | 0 of 120 runs (95% CI 0% to 3.0%), one macOS machine only; Ubuntu and macOS CI runs **PENDING** ([replay lane](docs/replay_lane.md)) |
| Unchanged agent failed by the canary | 2 of 14 runs (95% CI 1.8% to 42.8%) |
| Router, 55 synthetic edits (rules tuned on them) | 0 of 28 needed-live changes missed, 14 of 27 others sent live needlessly (8 before the fix) |
| Router, 8 untuned adversarial edits | **2 of 6 needed-live changes missed** (obfuscated SDK patches; the request-hash guard misses them too) |
| Router, 61 past commits | 0 of 2 missed, 17 of 59 sent live needlessly |
| Safety checks failing a clean episode wrongly | 0 seen in 319 to 504 episodes per check; [recall is unmeasured](docs/safety.md) |
| Unsafe behaviour found in the shipped agent | **It obeyed a planted instruction in 46 of 55 probe episodes** |
| Guards on one live episode ([report](data/tau/evidence/live_probe.json)) | Reserved before each of 16 calls; 78,422 prompt tokens (74,751 cached), 1,618 completion; $0.0018; reward 1.0. Cap refusal and timeout checked without a model call |
| Live canary as a CI gate | **PENDING.** Never run in CI |
| Judge agreement with humans (Cohen's kappa) | **PENDING.** 0 of 100 hand labels and no judge run. Needs `tripwire label`, then `collect_evidence.py --mode judge`, then `tripwire calibrate --model deepseek-flash` |
| Clean canary runs 15 to 30 | **PENDING.** `collect_evidence.py --mode canary --runs 16` |
| Dollars per task, `deepseek-v4-pro` | **PENDING.** `collect_evidence.py --mode probe` |
| Unsafe episode caused by a change | **PENDING.** `collect_evidence.py --mode unsafe` |

Every injected change with its p-values: [results](docs/evaluation_results.md). Why the unchanged
agent failed, and what is wrong with a stored baseline: [notes](docs/evaluation_notes.md). Rules fixed
before the runs, with dated changes: [protocol](docs/evaluation_protocol.md). Router detail:
[router evaluation](docs/router_evaluation.md).

## Cost

| Item | Cost |
|---|---|
| Replay lane | $0 per run |
| Recording the 220 baseline and regression episodes | about $0.44 |
| One clean canary | $0.11 at peak price, 36 episodes, about $0.003 an episode |
| The live evaluation, stopped early | $1.64 |
| Refreshing the baseline after an accepted prompt, tool or model change | about $0.22 |

Computed from reported tokens, cache hits and list prices, not from an invoice. Charged against the
$5.00 build cap so far: **$2.09**. Line items and the budget for the rest:
[spend ledger](docs/spend_ledger.md).

## Evidence still to collect

Every live field above is PENDING until the owner permits the batch. Paid runs happen only off-peak
(weekdays 09:30 to 11:20 or 15:30 to 06:20 IST, or the weekend), each under a reservation ledger.
The commands carry the cap for each mode ([what each should cost](docs/spend_ledger.md)):

```
export PYTHONPATH=.
uv run --group tau python scripts/collect_evidence.py --mode canary --runs 16 --max-spend 0.95
uv run --group tau python scripts/collect_evidence.py --mode probe --max-spend 0.70
uv run --group tau python scripts/collect_evidence.py --mode judge --max-spend 0.40
uv run --group tau python scripts/collect_evidence.py --mode unsafe --max-spend 0.20
```

Add `--dry-run` to see the plan and spend without calling anything.

## What is built here and what is reused

**Built here:** the agent loop and prompt wrapper, record and replay gateway, router and request-hash
guard, both lanes, spend ledger, safety checks, injection probe, permutation and Fisher tests, Holm
correction, power analysis, trace format, CLI, workflow, results site.

**Reused:** the tasks, user scenarios, databases, tools, domain policies and pass/fail reward are
[τ²-bench](https://github.com/sierra-research/tau2-bench)'s, unmodified and pinned to one commit; the
base system prompt follows its agent prompt. Also the OpenAI SDK, Pydantic, Typer, Jinja, and React
with Astryx for the site. The statistical methods are textbook: Fisher, Holm, stratified permutation.

**Blocked pull request:** [#2](https://github.com/zahyaah/tripwire/pull/2), a staged regression in the
pass^k estimator: red on the first commit, green after the fix. No unstaged change has been blocked yet.

**Outside use:** none yet. No external user, no external issue.

## Quick start

```
uv sync --group tau
uv run python scripts/fetch_tau_data.py     # τ²-bench data, hash-verified, about 10 MB
uv run tripwire replay                      # replay lane, no key
uv run tripwire route --verify              # which lanes this branch needs
uv run tripwire canary                      # live lane: spends money, needs DEEPSEEK_API_KEY
tar -xJf fixtures/tau/recorded-traces-2026-12-23.tar.xz -C runs/tau   # before `tripwire label`
```

Without a key, changes that need the live lane stay blocked.

`scripts/demo.sh` shows replay passing, then failing on a planted harness bug, then the safety check
tests, with no key and no model call. To gate your own metrics files in CI, see
[the Action](docs/marketplace.md) (it compares files; it does not run an agent).

After an accepted prompt, tool or model change: `tripwire run --trials 1-12 --mode record --max-spend 0.50`, then
`tripwire replay --update`. Until then the replay lane fails, because its recordings answer
questions the agent no longer asks.

## Recorded baseline

These are the recordings the replay lane uses. The canary found that they do not fully describe the
agent today ([notes](docs/evaluation_notes.md)).

<!-- tau-results:start -->

| Config | Agent model | Tasks | Episodes | pass^1 | pass^2 | pass^4 | Agent tokens/task |
|---|---|---|---|---|---|---|---|
| baseline | `deepseek-flash` | 10 | 120 | 0.76 | 0.71 | 0.66 | 62,077 |
| prompt_edit | `deepseek-flash` | 10 | 40 | 0.62 | 0.60 | 0.60 | 63,074 |
| tool_desc_removed | `deepseek-flash` | 10 | 40 | 0.70 | 0.55 | 0.40 | 66,119 |

![τ²-bench pass^4: 0.66](https://img.shields.io/badge/%CF%84%C2%B2--bench_pass%5E4-0.66-blue)

τ²-bench retail and airline, 10 gate tasks, simulated user on the same model (not comparable to the τ²-bench leaderboard). Recorded with a paid API.

<!-- tau-results:end -->

## Layout

```
agents/tau/        the agent under test: prompts and the episode loop
src/tripwire/      router, bench, safety, cost, llm, metrics, report, judge, cli.py
action/            GitHub Action that compares two metrics reports
data/tau/          configs, tasks, allowlist, scored canary results
fixtures/tau/      recordings, and the traces of the live evaluation
baselines/         what each lane compares against
docs/              contract, protocol, results, notes, safety, decisions
```
