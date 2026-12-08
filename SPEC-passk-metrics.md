# Spec: `passk-metrics`

Module id `passk-metrics` from `CAPABILITY-MAP.md` (τ²-bench extension). Depends on `trace-core`.
Stack, commands, code style, and boundaries are inherited from `SPEC.md`; only module-specific
requirements appear here.

Status: written 2026-12-08 from the owner's brief; implemented in the same change.

## Objective

Turn recorded τ²-bench episode traces into the numbers the gate and the write-up use: pass^k for
k = 1..4, agent tokens per task, and p95 agent-call latency, per domain, per config, and per agent
model.

Consumers: `tau-gate` (compares two metrics reports), `results-site` and the README results
table (render them), `regression-demos` (one report per injected config).

What success looks like: `tripwire tau metrics` over a directory of traces prints one table and
writes one JSON file, and every number in both can be recomputed by hand from the traces.

## Scope

In scope: reading traces, grouping episodes, the pass^k estimator, token and latency rollups, a
table and a JSON report, the CLI command.

Out of scope: comparing two reports or deciding pass/fail (`tau-gate`), cost in dollars (every
model in use is free; cost per task is added once a billable model is used), judge scores,
assertions, running episodes.

## Contracts

### Inputs

Every `trace.jsonl` under a runs directory, found recursively. The adapter writes them at
`<runs>/<config>/<domain>/<task_id>/trial-<n>/trace.jsonl`, but the path is never parsed: every
grouping field comes from the `RunRecord`.

Fields read: `RunRecord.benchmark`, `config`, `model` (the agent model), `domain`, `task_id`,
`trial`, `reward`; `ModelCallSpan.role`, `usage`, `latency_ms`.

A trace whose `benchmark` is not `"tau2"`, or that lacks `config`, `domain`, `task_id` or `trial`,
is an error (`MetricsInputError`), not skipped: a wrong directory should fail loudly. Two traces
with the same `(config, model, domain, task_id, trial)` are also an error.

### Success

An episode succeeds when `reward is not None and reward >= 1.0`. `reward is None` (an error,
max steps, a budget stop, a cut-off simulated-user reply, a crash before the run finished) counts
as a failure, never as a missing trial.

### pass^k

Per task, with n = trials recorded and c = successful trials:

```
pass^k(task) = C(c, k) / C(n, k)      for 1 <= k <= n
```

This is the unbiased estimator of the probability that k independently drawn trials all
succeed. pass^1 is the plain success rate.

A task with n < k has no pass^k value and is left out of that k's average. Every average reports
how many tasks it covers, so a pass^4 over 48 tasks is never mistaken for one over 50.

Group averages are unweighted means over tasks.

### Groups

One row per `(config, agent model, domain)`, plus one `domain = "all"` row per
`(config, agent model)` that averages over every task in both domains. The `"all"` row is a mean
over tasks, not a mean of the two domain means, so retail's larger task count weighs more, which
matches how τ²-bench scores are usually reported.

### Tokens and latency

- Agent tokens: `usage.total_tokens` (prompt + completion + reasoning) summed over the
  `role == "agent"` model-call spans of one episode. Per task: the mean over its trials. Per
  group: the mean over tasks. `user_sim` spans and judge spans are never counted.
- p95 agent-call latency: nearest-rank p95 (`tripwire.cost.rollup.p95_nearest_rank`, the method
  the rest of TripWire uses) over every `role == "agent"` model-call span in the group, pooled.

### Report

```python
class TaskMetrics(BaseModel):
    config: str
    agent_model: str
    domain: str
    task_id: str
    trials: int                  # n
    successes: int               # c
    pass_k: dict[int, float]     # only k <= n
    mean_agent_tokens: float


class GroupMetrics(BaseModel):
    config: str
    agent_model: str
    domain: str                  # "retail", "airline" or "all"
    tasks: int
    episodes: int
    pass_k: dict[int, float | None]   # k = 1..4; None when no task has n >= k
    pass_k_tasks: dict[int, int]      # tasks covered by each pass^k average
    mean_agent_tokens_per_task: float
    p95_agent_call_latency_ms: int
    agent_calls: int


class MetricsReport(BaseModel):
    runs_dir: str
    groups: list[GroupMetrics]
    tasks: list[TaskMetrics]
```

Groups and tasks are sorted by config, model, domain, then task id in numeric order where the
id is numeric, so two runs over the same traces give byte-identical JSON.

## Commands

```
uv run tripwire tau metrics                                   # runs/tau/recorded -> runs/tau/metrics.json
uv run tripwire tau metrics --runs <dir> --out <file.json>
```

Prints one table row per group: config, model, domain, tasks, episodes, pass^1..pass^4 (each with
its task count when it covers fewer tasks than the row), mean agent tokens per task, p95 agent
latency.

## Project structure

```
src/tripwire/metrics/
  __init__.py
  passk.py               estimator, grouping, report models, load_reports(runs_dir)
src/tripwire/cli.py      `tripwire tau metrics`
tests/unit/test_passk.py hand-built traces written with TraceWriter into tmp_path
```

`src/tripwire/metrics` imports only `tripwire.core` and `tripwire.cost`. It never imports `tau2`,
`agents`, or `tripwire.bench` (which holds the τ²-bench binding).

## Testing strategy

Unit tests write small traces with the real `TraceWriter` and read them back through the real
loader; no fakes of TripWire code.

- Estimator: hand-computed values, e.g. n = 4, c = 3 gives pass^1 = 0.75, pass^2 = 0.5,
  pass^3 = 0.25, pass^4 = 0; c = n gives 1 for every k; c = 0 gives 0.
- `reward=None` counts as a failure; a reward below 1.0 counts as a failure.
- A task with fewer trials than k is left out of that k's average, and the covered-task count
  shows it.
- Grouping by config, model and domain, and the `"all"` row as a mean over tasks.
- Tokens exclude `user_sim` spans; p95 pools agent calls only.
- Non-τ²-bench trace, missing field, and duplicate trial each raise `MetricsInputError`.
- Deterministic JSON: the same traces give identical output.
- Import boundary: `tests/unit/test_boundaries.py` checks `src/tripwire/metrics`.
- CLI smoke test: the command writes the JSON and exits 0.

One manual run over `runs/tau/recorded`, reported in the change description. `runs/` is
gitignored, so no committed test can depend on it.

## Boundaries (in addition to SPEC.md)

- Always: report each pass^k with the number of tasks it covers.
- Ask first: changing the success threshold or the estimator; weighting tasks unequally.
- Never: drop a failed or errored episode from n; infer a grouping field from a file path.

## Success criteria

1. pass^k matches the hand-computed values in the tests for k = 1..4.
2. Errored episodes lower pass^k exactly as a reward of 0 would.
3. `tripwire tau metrics` prints the table and writes the JSON for `runs/tau/recorded`.
4. Agent tokens and p95 latency never include simulated-user calls.
5. `src/tripwire/metrics` passes the import-boundary test.
6. `uv run pytest -q`, `uv run ruff check .`, `uv run mypy src` pass, except the 47 inbox golden
   failures that already fail on this branch.

## Open questions

1. Cost per task in dollars: left out while every model is free. Add it when a billable model is
   recorded, from span `micro_dollars`, agent role only (SPEC-tau-adapter.md § Cost caps).
2. Partial rewards: τ²-bench rewards observed so far are 0.0 or 1.0. If a fractional reward ever
   appears, the `>= 1.0` rule counts it as a failure; confirm that is the intended reading.
