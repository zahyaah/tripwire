# Spec: `tau-gate`

Module id `tau-gate` from `CAPABILITY-MAP.md` (τ²-bench extension). Depends on `passk-metrics`
(and later `policy-judge`). Stack, commands, code style, and boundaries are inherited from
`SPEC.md`; only module-specific requirements appear here.

Status: written 2026-12-09; implemented in the same change. Judge checks are added when
`policy-judge` exists.

## Objective

Fail a pull request when a change to the agent makes it measurably worse on τ²-bench: less
reliable (pass^4 drops) or more expensive (agent tokens per task rise). One unlucky trial must
not fail the build.

What success looks like: the three injected regressions (`prompt_edit`, `tool_desc_removed`,
`model_swap`) each fail the gate against the baseline, and a clean re-run of the baseline passes.

## Scope

In scope: comparing two metrics groups, the flake rule, the committed baseline file and its
explicit update, the CLI command, a keyless CI job that replays recordings and runs the gate.

Out of scope: recording (a person runs `tripwire tau run --mode record` locally; free keys and
Ollama never reach CI), judge scores (until `policy-judge`), the inbox-triage gate (unchanged).

## Contracts

### Inputs

Two `MetricsReport`s (SPEC-passk-metrics.md): the **baseline** (committed `baselines/tau.json`)
and the **candidate** (from the run being checked). The gate compares one config's `all`-domain
group in each: by default `baseline` against `baseline`, so a PR that changes the agent is
checked against the agent as it was. `--candidate-config` compares another config instead, which
is how the injected regressions are demonstrated.

### Checks

| Check | Fails when | Default |
|---|---|---|
| Coverage | the candidate lacks a baseline task, or has fewer trials than 4 on any task | — |
| pass^4 | baseline pass^4 − candidate pass^4 (after the flake rule) > `max_pass4_drop` | 0.10 |
| Agent tokens | candidate mean agent tokens per task rises by more than `max_token_rise` of the baseline | 25% |

pass^1, per-domain numbers, and p95 latency are reported but never fail the gate: latency on
free tiers depends on provider load, not on the change.

With 10 gate tasks, one task going from 4/4 to 0/4 moves pass^4 by exactly 0.10, which does not
fail the gate; two such tasks do. The thresholds are this project's own choice, to be revisited
once real baselines exist.

### Flake rule

A task is a **flake candidate** when the candidate has exactly one fewer success than the
baseline on it (for example 4/4 → 3/4). Up to `max_flaky_tasks` (default 1) flake candidates are
forgiven: their candidate success count is set back to the baseline's before pass^4 is compared.
When there are more candidates than allowed, the ones with the largest pass^4 impact are forgiven
first. Every forgiven task is named in the output.

A task that lost two or more successes is never a flake. Many tasks each losing one success is a
systematic change, not luck, and only `max_flaky_tasks` of them are forgiven.

### Output

`TauGateResult`: passed or not, each violation with baseline, current and delta, the forgiven
tasks, and the informational numbers. Exit code 1 when the gate fails or coverage is incomplete.

A failing pass^4 message ends with the hint: if the agent changed on purpose, re-record with
`tripwire tau run --mode record`, commit the cassettes, and update the baseline explicitly.

### Baseline

`baselines/tau.json` is a `MetricsReport`, written only by `tripwire tau gate --update` from a
named report. Evaluating the gate never writes it.

### CI

A `tau-gate` job in `.github/workflows/eval.yml`, no API key, no Ollama:

1. `uv sync --locked --group tau` and `scripts/fetch_tau_data.py`.
2. `tripwire tau run --config baseline --trials 1-4 --mode replay` (replays committed cassettes).
3. `tripwire tau metrics --runs runs/tau/replay`.
4. `tripwire tau gate`.

Until `baselines/tau.json` is committed, the job reports that there is no baseline yet and
passes: there is nothing to compare against.

## Commands

```
uv run tripwire tau gate [--baseline baselines/tau.json] [--candidate runs/tau/metrics.json] \
    [--baseline-config baseline] [--candidate-config baseline]
uv run tripwire tau gate --update --candidate runs/tau/metrics.json   # explicit baseline update
```

`--max-pass4-drop`, `--max-token-rise` and `--max-flaky-tasks` override a threshold for one run
(the defaults above are unchanged), and `--summary <file>` appends the result as Markdown, which
the GitHub Action (`action/`) points at the job summary. Given explicit `--baseline` and
`--candidate`, the command works from any directory.

## Project structure

```
src/tripwire/report/tau_gate.py   thresholds, flake rule, evaluation, formatting, baseline update
baselines/tau.json                committed once the baseline is recorded
tests/unit/test_tau_gate.py       hand-built metrics reports
```

## Testing strategy

- Identical reports pass.
- pass^4 drop of exactly 0.10 passes; 0.20 fails, naming baseline, current and delta.
- One task losing one trial is forgiven and named; the same task losing two trials is not.
- Two tasks each losing one trial: one is forgiven, the larger-impact one first.
- Agent tokens rising 30% fails; 20% passes.
- A missing task or fewer than 4 trials fails coverage.
- `--candidate-config` compares a different config from the same report.
- Evaluating never writes the baseline; `--update` does.

## Boundaries (in addition to SPEC.md)

- Always: name every violated threshold with baseline, current and delta.
- Ask first: changing a default threshold or `max_flaky_tasks`; updating `baselines/tau.json`.
- Never: update the baseline automatically; let latency fail the gate; call a model.

## Success criteria

1. Unit tests for every check and the flake rule pass.
2. The CI job runs without a key and passes with no baseline committed.
3. Once recordings exist: each injected regression fails the gate and a clean baseline re-run
   passes (shown in `regression-demos`).
