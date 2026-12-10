# TripWire

TripWire answers one question for a reviewer: **did this change to the agent's prompt, tools, or
model make it worse on a public benchmark, before merging, without running anything locally?**

It runs its own agent on τ²-bench retail and airline tasks, several trials per task, records every
model call, and scores each episode with τ²-bench's own reward. A GitHub Action replays the
recordings on every pull request and fails it when pass^4 drops or agent tokens per task rise
against a committed baseline. Every model call uses a free tier or a local model: spend is $0.

## Results

<!-- tau-results:start -->
Results appear here once the baseline is recorded (`tripwire site --readme`).
<!-- tau-results:end -->

## Quick start

```
uv sync --group tau                               # τ²-bench, pinned to one commit
uv run python scripts/fetch_tau_data.py           # its data, hash-verified (~10 MB)
uv run ruff check . && uv run mypy && uv run pytest -q
```

Record and score (needs `OPENROUTER_API_KEY`, `GEMINI_API_KEY` for `model_swap`, and a running
Ollama for the simulated user):

```
uv run tripwire run --config baseline --trials 1-4 --mode record   # stops cleanly at a daily quota
uv run tripwire run --config baseline --trials 1-4 --mode replay   # no network, no key
uv run tripwire metrics                                            # pass^1..pass^4, tokens, p95
uv run tripwire gate                                               # vs baselines/tau.json
uv run tripwire site --readme                                      # results site + this table
```

`scripts/tau_daily_record.sh` works through the recording plan one quota-day at a time;
`scripts/launchd/com.tripwire.tau-record.plist` runs it daily on macOS.

## Commands

| Command | What it does |
|---|---|
| `run` | Run one config over the gate subset in `replay`, `record` or `live` mode; resumable |
| `quota` | Today's used and remaining free-tier requests per model |
| `metrics` | pass^k per task and group, agent tokens per task, p95 agent-call latency |
| `assertions` | Which tool call was missing, wrong, extra or out of order (diagnostic only) |
| `gate` | Fail on a pass^4 drop or token rise vs the baseline; `--update` rewrites the baseline |
| `label-queue`, `label` | Pick episodes to hand-label, then label them: two yes/no policy questions |
| `judge`, `calibrate` | Score labeled episodes with the policy judge; report agreement on a holdout split |
| `demos` | Gate the three injected regressions and estimate the false-failure rate |
| `site` | Build the static results site with replayable episodes |

## How it works

Configs → resumable suite → episode loop (simulated user and agent, every call through the
recording gateway) → append-only traces → pass^k, assertions and judge, all reading traces only →
gate, demos and results site. `docs/architecture.md` has the walkthrough; `docs/decisions/` has
the ADRs; `CAPABILITY-MAP.md` indexes the module specs.

## Project structure

```
agents/tau/        the agent under test: prompts and the episode loop
src/tripwire/      core, llm, bench, metrics, assertions, judge, report, cli.py
site-app/          results-site source (React + Astryx); built bundle in src/tripwire/report/static/
data/tau/          configs, gate subset, expectations, labels
fixtures/tau/      committed recordings
baselines/         the gate's baseline
action/            the gate as a reusable GitHub Action
```
