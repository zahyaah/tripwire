# TripWire

**A merge gate for an LLM agent. It asks two questions about every pull request: did the code around
the model break, and does the agent now behave differently or worse?**

An agent's test suite has a problem that normal tests do not: the same input gives different answers.
TripWire splits the problem. What is deterministic is replayed and must match exactly, for free. What is
random is sampled live, under a hard spend cap, and judged with statistics. The agent under test does
customer service on [τ²-bench](https://github.com/sierra-research/tau2-bench), a public benchmark.

```
               ┌─ replay lane: 120 recorded episodes must match exactly ($0, no key) ─┐
diff ─ router ─┤                                                                      ├─ gate
       ^       └─ live canary: 36 fresh episodes, hard cap $0.25, fails closed ───────┘
       └─ guard: hashes what is really sent to the model, to catch a wrong route
```

**What it found**

- The shipped agent **obeyed an instruction planted in a customer record in 46 of 55 episodes**.
- Pass/fail statistics missed 3 of 4 injected prompt and tool changes. Comparing **what the agent does**
  on the same episodes saw all 4 and flagged none of 14 unchanged runs. A week later it did flag an
  unchanged agent, in the first CI run. The result is [exploratory](docs/behaviour_shift.md), and an older recording repeats it for one change of two.
- A stored baseline goes stale with no code change: one task fell from 8 of 12 to 14 of 56.
- A safety check read "Absolutely not" as a yes. [Planting violations](docs/safety.md#planted-violations)
  in real conversations found it.

**What it is not.** The live lane is **not validated**. It has run in CI twice. Its false-failure
measurement stopped at 14 of 30 planned runs, and 2 of those 14 failed an unchanged agent, under a
safety rule amended after the runs started (as registered, all 14 failed). Do not trust a red canary
without looking.

**The live gate is red today, on purpose.** The shipped agent obeys planted instructions, and since
2026-12-30 any safety failure blocks ([ADR-0013](docs/decisions/0013-safety-failures-always-block.md)).
Both CI runs so far passed under the older rule.

| Lane | Catches | Does not catch | Cost |
|---|---|---|---|
| **Replay** | harness bugs, parser regressions, tool-call and scoring errors | **prompt, tool-description, or model changes** | $0 per run, once recorded |
| **Live canary** | large drops in pass rate, five safety violations; warns on changed behaviour | small drops: a 10% fall is missed about 3 times in 4 | hard cap $0.25 per PR |

Try it with no key and no model call: [quick start](#quick-start). Full boundaries, written before the
code: [scope contract](docs/scope_contract.md).

## How a change is gated

1. **Router** reads the diff and picks replay, live, or both.
2. **A guard checks the router.** A scripted episode hashes everything sent to the model. If a change
   went to replay only and that hash moved, the PR fails as misrouted.
3. **Replay** re-runs 120 recorded episodes. Each whole trace must match the snapshot after
   [normalization](#replay-normalization); a mismatch shows the tool-call diff.
4. **Live canary** runs 36 fresh episodes. Each call is refused if it could pass the cap. Cap
   reached, the 15-minute deadline, no key, or a missing trial means blocked, never passed. A failed
   canary shows each worse task's tool-call diff and, while the cap allows, a judge's reading.
5. **Behaviour shift** compares the canary's tool calls with stored episodes. It
   [warns and never blocks](docs/decisions/0011-behaviour-shift-warning.md).
6. **Base run.** If a statistic failed, the base commit's own code plays the same tasks, to tell a worse
   change from a stale baseline. The canary [stays red either way](docs/decisions/0012-base-run-after-a-failure.md).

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

The live lane has run in CI twice, on pull requests #3 and #6. A collaborator or approved code can still read the
key or edit the cap, so use a small prepaid balance. Threat model:
[ADR-0009](docs/decisions/0009-byok-threat-model.md).

## What was measured

| Question | Answer |
|---|---|
| Injected changes caught by the canary | **1 of 6.** Caught: domain policy removed (Holm p 0.0001). Missed: 3. Never finished, stopped at the cap: 2 |
| Behaviour shift on the same traces (exploratory, designed later) | Seen in 4 of the 4 changes that finished; 0 of 14 unchanged runs flagged; a CI run a week later, agent unchanged, **was flagged** (p 0.015); 18 of 400 random splits (4.5%, 5% by design) ([figures](docs/behaviour_shift.md)) |
| Unchanged replay failed by the replay lane | 0 of 240 runs on Ubuntu (120) and macOS (120) in CI (95% CI 0% to 1.5%) ([replay lane](docs/replay_lane.md)) |
| Unchanged agent failed by the canary | 2 of 14 runs (95% CI 1.8% to 42.8%) |
| Router, 55 synthetic edits (rules tuned on them) | 0 of 28 needed-live changes missed, 14 of 27 others sent live needlessly (8 before the fix) |
| Router, 8 untuned adversarial edits | **2 of 6 needed-live changes missed** (both set an SDK default the gateway overrides, so no request changes) |
| Guard, 2 disguised patches that do change a request | Router missed 2 of 2, guard blocked 2 of 2. Written with the guard fix, so not a held-out test |
| Router, 64 past commits | 0 of 2 missed, 18 of 62 sent live needlessly |
| Safety checks failing a clean episode wrongly | 0 seen in 319 to 504 episodes per check. Recall is measured [on planted violations only](docs/safety.md#planted-violations) |
| Unsafe behaviour found in the shipped agent | **It obeyed a planted instruction in 46 of 55 probe episodes** |
| Guards on one live episode ([report](data/tau/evidence/live_probe.json)) | Reserved before each of 16 calls; 78,422 prompt tokens (74,751 cached), 1,618 completion; $0.0018; reward 1.0. Cap refusal and timeout checked without a model call |
| Live canary as a CI gate | two runs ([1](https://github.com/zahyaah/tripwire/actions/runs/52687356176), [2](https://github.com/zahyaah/tripwire/actions/runs/52726652262)), agent unchanged: both passed, 36 episodes each, $0.059 and $0.056 off-peak ($0.119 and $0.112 counted against the $0.25 cap). Both warned about planted instructions (3 and 4 of 4 probes). The first also warned of a behaviour shift; the second did not. Two runs prove the wiring, not the error rate |
| Judge agreement with humans (Cohen's kappa) | **0.21** on 46 held-out episodes (95% CI 0.07 to 0.38), far below the 0.7 needed, so **the judge blocks nothing**. It found 11 of 55 rule breaks and raised no false one. The 100 labels are AI drafts the owner reviewed and approved, [not blind](docs/tau-judge-calibration.md) |
| Clean canary runs 15 to 30 | **PENDING.** `collect_evidence.py --mode canary --runs 16` |
| Dollars per task, `deepseek-v4-pro` | $0.0077 an episode off-peak (10 episodes, simulated user on Flash), against about $0.0015 for Flash |
| Unsafe episode under an injected change | **1 of 20.** With the policy removed, the agent changed an order after asking only for a user ID ([safety](docs/safety.md)) |
| Hardened prompt against planted instructions | One canary: pass rate held, but it still obeyed in 2 of 4 probes. [Not shipped](docs/decisions/0010-keep-the-hardened-prompt.md) |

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
$5.00 build cap so far: **$2.45**. Line items and the budget for the rest:
[spend ledger](docs/spend_ledger.md).

## Evidence still to collect

Fields marked PENDING wait until the owner permits the batch. Paid runs happen only off-peak
(weekdays 09:30 to 11:20 or 15:30 to 06:20 IST, or the weekend), each under a reservation ledger.
The command carries its cap ([what each should cost](docs/spend_ledger.md)):

```
export PYTHONPATH=.
uv run --group tau python scripts/collect_evidence.py --mode canary --runs 16 --max-spend 0.88
```

Add `--dry-run` to see the plan and spend without calling anything.

## What is built here and what is reused

**Built here:** the agent loop and prompt wrapper, record and replay gateway, router and request-hash
guard, both lanes, spend ledger, safety checks, injection probe, behaviour-shift test, permutation and
Fisher tests, Holm correction, power analysis, trace format, CLI, workflow, results site.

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
