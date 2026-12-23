# The replay lane

`tripwire replay` re-runs 120 recorded `baseline` episodes (10 gate tasks, 12 trials) through the
real agent loop, the replay gateway and τ²-bench's tools and reward, then compares them with
`baselines/replay.json`. No model call, no key. Code: `src/tripwire/report/replay.py`.

## What is compared

Per episode:

- `outcome`, `reward`, `agent_tokens`;
- `trace_hash`: SHA-256 (first 16 hex digits) of the whole normalized trace;
- `calls`: each tool call's name, arguments, error flag and a hash of its result, for the diff;
- `safety`: the status of each safety check.

Per task, pass^k. A changed, missing or extra episode fails. So does a request with no recording
(reported as "replay cannot judge it"), and so does a replay that compared nothing.

## Normalization

The normalized trace is the run record followed by every span in file order, each as JSON with
sorted keys and no spaces. Only these fields are removed (`VOLATILE_RUN`, `VOLATILE_SPAN`):

| Record | Removed | Why |
|---|---|---|
| run | `run_id`, `started_at`, `finished_at` | new on every run |
| run | `llm_mode` | how the answer was fetched, not what it was |
| span | `span_id`, `parent_span_id`, `run_id`, `started_at`, `latency_ms` | ids and clock readings |
| span | `micro_dollars` | derived from the token usage, which is compared |
| span | `cassette_hit` | how the answer was fetched |

Everything else must match exactly, including `cassette_key` (a hash of the whole model request),
stop reason, token usage, tool arguments, tool result text, error text, `prompt_hash` and
`harness_version`. There is no numeric tolerance and no text cleanup.

## Why an exact match of the whole trace

The model's answers are read from disk, and the tools and reward are τ²-bench's own code. Nothing
that is compared should vary between two runs of the same code, so a difference is a change, not
sampling noise, and a statistical test would only hide it. A field-by-field allowlist of what to
compare would miss whatever nobody thought to list; this removes a short list instead.

Limits:

- **Not seen:** bugs in dollar cost, latency, ids, timestamps, the mode or the cache-hit flag.
- **Not covered:** code a replay does not run (record and live calls, retries, quota, spend
  guards), other configs, other tasks. No baseline episode ends in an error or runs out of steps,
  so those paths are not exercised either.
- **Fails on purpose although it may be harmless:** a `HARNESS_VERSION` bump, a one-space prompt
  or policy edit, or reordering the tool list. Each changes what is declared or sent to the model.
  Accept it with `tripwire replay --update` (a changed request must be recorded again first).
- **Would also fail:** rewording an error message that lands in a trace.
- Key order is ignored, both in traces and in the request hash. A change that only reorders the
  keys of a tool schema passes, though the bytes sent to an API would differ.

## Refactors and real changes

`tests/unit/test_replay_refactors.py` runs each case through the real path on trial 1 of the ten
gate tasks (the committed recordings), with the change patched into the code, the recordings or,
for the source refactor, a copy of the checkout. The unmodified replay is also checked against the
committed snapshot.

Must pass:

| Case | Result |
|---|---|
| Run directory moved | pass |
| New run and span ids, clock 400 days later | pass |
| Different model and tool latencies | pass |
| Different provider response ids and `created` in the recordings | pass |
| Recording files rewritten with reversed key order | pass |
| Trace lines written with reversed key order (tool arguments too) | pass |
| Tool schema key order reversed | pass |
| Episodes run in reverse order | pass |
| Episodes run in parallel on 4 threads | pass |
| Every price changed (dollar cost only) | pass |
| Checkout moved, functions renamed, one moved to a new module, comments added | pass |

Must fail:

| Case | Result |
|---|---|
| Reward flipped | fails |
| A space added to every tool result | fails |
| Tool result cut short in the trace only | fails |
| Tool spans not written | fails |
| One completion token miscounted | fails |
| pass^k computed wrongly | fails |
| A space added to the policy | fails |
| Tool list reversed | fails |
| `HARNESS_VERSION` bumped | fails |

Measured on one macOS arm64 machine, Python 3.12: **0 false failures in 11 behaviour-preserving
cases** (exact Clopper-Pearson 95% interval 0% to 28.5%), and 9 of 9 changes caught. The cases
were chosen by hand, not sampled, so the interval only shows how little 11 cases can say about
refactors in general. These tests also pass on Ubuntu in the `checks` job.

## Unchanged code: repeated replays

`scripts/measure_replay_stability.py` replays the unchanged code once per trial, each in a new
process with its own hash seed and temporary directory, with provider keys blanked and network
connections refused. A trial that does not report PASS on 120 episodes is a false failure.
Per-trial results, OS, architecture, Python version and a hash of the code are in
`data/tau/replay_stability.json`. Intervals are exact two-sided 95% Clopper-Pearson.

| Environment | Trials | False failures | 95% CI |
|---|---|---|---|
| `ubuntu-latest`, x86_64, Python 3.12.16 (GitHub Actions) | 120 | 0 | 0% to 3.03% |
| `macos-latest`, arm64, Python 3.12.10 (GitHub Actions) | 60 | 0 | 0% to 5.96% |
| **Both, same code** | **180** | **0** | **0% to 2.03%** |

Run [51397109718](https://github.com/zahyaah/tripwire/actions/runs/51397109718). One of the two
macOS shards never got a hosted runner and was cancelled, so macOS has 60 trials, not 120. An
earlier 120 local macOS trials also had no false failure; they ran different code and are not
counted.

What the interval means: if each trial on that machine failed independently with a fixed
probability, that probability is below the upper bound. What it does not mean: these are repeats
of deterministic code, not independent samples of the ways it could break. They can expose
nondeterminism that changes between processes (hash order, ids, clock, paths, scheduling). They
say nothing about other operating systems or Python versions, about refactors, or about whether
the lane catches a bug.

## Running it in CI and merging the results

The workflow runs 2 shards of 60 trials on each of `ubuntu-latest` and `macos-latest`, with seeds
from 1001, so they never collide with a local run's. It starts on a pull request that touches the
script or the workflow, or by `gh workflow run replay-stability.yml --ref <branch>` once the file
is on the default branch. Then, from the repo root:

```
gh run download <run-id> --dir /tmp/replay-shards
PYTHONPATH=. uv run --group tau python scripts/measure_replay_stability.py \
  --merge /tmp/replay-shards/*/*.json data/tau/replay_stability.json \
  --out data/tau/replay_stability.json
```

The merge refuses shards that ran different code. If the committed code differs from what the
local trials ran, leave `data/tau/replay_stability.json` out of `--merge` or run the local trials
again.
Then commit the file and update the rows above.
