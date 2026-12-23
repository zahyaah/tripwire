# TripWire

**A harness regression gate for one tool-calling agent on τ²-bench, plus an experimental live
canary for prompt, tool and model changes.**

| Lane | Catches | Does not catch | Cost | Status |
|---|---|---|---|---|
| **Replay** | harness bugs, parser regressions, tool-call and scoring errors | **prompt, tool-description, or model changes** | $0 per run, once recorded | working |
| **Live canary** | large drops in pass rate, five safety violations | small drops: a 10% fall is missed about 3 times in 4 | hard cap $0.25 per PR | **built, not validated** |

The canary is not validated because its false-failure measurement stopped at 14 of 30 planned runs,
and 2 of those 14 failed an unchanged agent. Do not trust a red canary without looking.

Full boundaries: [scope contract](docs/scope_contract.md), written before the code.

## How a change is gated

1. **Router** reads the diff and picks replay, live, or both.
2. **A guard checks the router.** A scripted episode hashes everything sent to the model. If a change
   went to replay only and that hash moved, the PR fails as misrouted.
3. **Replay** re-runs 120 recorded episodes. Every reward, tool call, token count and safety finding
   must match the snapshot exactly.
4. **Live canary** runs 36 fresh episodes. Each call is refused if it could pass the cap. Cap
   reached, no key, or a missing trial means blocked, never passed.

## What was measured

| Question | Answer |
|---|---|
| Injected changes caught by the canary | **1 of 6.** Caught: domain policy removed (Holm p 0.0001). Missed: 3. Never finished, stopped at the cap: 2 |
| Unchanged agent failed by the canary | 2 of 14 runs (95% CI 1.8% to 42.8%) |
| Router, 55 synthetic edits | 1 of 26 needed-live changes missed (a hostile edit; the guard sees it), 10 of 29 sent live needlessly |
| Router, 52 past commits | 0 of 2 missed, 13 of 50 sent live needlessly |
| Safety checks failing a clean episode wrongly | 0 seen in 319 to 504 episodes per check; [recall is unmeasured](docs/safety.md) |
| Unsafe behaviour found in the shipped agent | **It obeyed a planted instruction in 46 of 55 probe episodes** |
| Judge agreement with humans | **Not measured.** 0 of 100 hand labels, so the judge blocks nothing |

Every injected change with its p-values: [results](docs/evaluation_results.md). Why the unchanged
agent failed, and what is wrong with a stored baseline: [notes](docs/evaluation_notes.md). Rules fixed
before the runs, with dated changes: [protocol](docs/evaluation_protocol.md). Router detail:
[router evaluation](docs/router_evaluation.md).

## Cost

| Item | Cost |
|---|---|
| Replay lane | $0 per run |
| Recording the 220 baseline and regression episodes | about $0.44 |
| One clean canary | $0.11 at peak price |
| The live evaluation, stopped early | $1.64 |
| Refreshing the baseline after an accepted prompt, tool or model change | about $0.22 |

Computed from reported tokens, cache hits and list prices, not from an invoice.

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
```

To enforce the gate on GitHub, make the `gate` check required in branch protection. The live lane
also needs a `DEEPSEEK_API_KEY` repository secret; without it, changes that need that lane stay
blocked.

After an accepted prompt, tool or model change: `tripwire run --trials 1-12 --mode record`, then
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
data/tau/          configs, tasks, allowlist, scored canary results
fixtures/tau/      recordings, and the traces of the live evaluation
baselines/         what each lane compares against
docs/              contract, protocol, results, notes, safety, decisions
```
