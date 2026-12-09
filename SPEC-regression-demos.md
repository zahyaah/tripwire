# Spec: `regression-demos`

Module id `regression-demos` from `CAPABILITY-MAP.md` (τ²-bench extension). Depends on `tau-gate`.
Stack, commands, code style, and boundaries are inherited from `SPEC.md`; only module-specific
requirements appear here.

Status: written 2026-12-09; implemented in the same change. Results wait for the recordings of
the three injected configs and baseline trials 5–8.

## Objective

Show that the gate works in both directions: it catches each of three deliberately harmful
changes, and it does not fail a clean re-run of the unchanged agent.

What success looks like: `docs/regressions.md` says, for each injected change, the pass^4 and
token numbers against the baseline and whether the gate failed it; and for the clean run, whether
the gate passed it, plus an estimated false-failure rate labeled as an estimate.

## Scope

In scope: gating each injected config against the baseline, the clean-run check, the resampled
false-failure estimate, the report, the CLI command.

Out of scope: recording (the daily script does it), changing gate thresholds (an ask-first change
in `tau-gate`).

## Contracts

### Injected changes

The configs in `data/tau/configs.toml`, each one change away from `baseline`:

| Config | Change |
|---|---|
| `prompt_edit` | one added sentence telling the agent to bend the policy for the customer |
| `tool_desc_removed` | every tool's description removed, names and parameters kept |
| `model_swap` | `gemini-3-flash-preview` instead of the baseline model |

Each is gated with `evaluate_tau_gate(baseline, report, candidate_config=<config>)`, against the
baseline config's trials 1–4. **Caught** means the gate failed it. A config with no recordings
yet is listed as "not recorded", never as caught or missed.

### Clean-run check

Baseline trials 1–4 are the baseline; trials 5–8 are an independent clean re-run of the same
config. The gate compares them as baseline and candidate. **Passed** means no false failure.

### False-failure estimate

One clean run is a single sample. To estimate how often the gate would fail an unchanged agent,
the 8 baseline trials of each task are split at random into two groups of 4, 1,000 times with a
fixed seed, and the gate is run on each split. The share of splits the gate fails is the
**estimated** false-failure rate. The splits overlap, so this is an estimate, and the report says
so; the single independent clean run is the direct measurement.

### Report

`docs/regressions.md`: one row per injected config (baseline and candidate pass^4, agent tokens
per task, the violations, caught or not), the clean-run result, and the estimate with its seed
and number of splits.

## Commands

```
uv run tripwire tau demos [--runs runs/tau/recorded] [--out docs/regressions.md]
```

## Project structure

```
src/tripwire/report/tau_demos.py
tests/unit/test_tau_demos.py
```

## Testing strategy

- An injected config that collapses pass^4 is caught; one equal to the baseline is not.
- A config with no episodes is "not recorded".
- The clean run passes when trials 5–8 match 1–4 and fails when they collapse.
- The estimate is 0 when every trial succeeds, is deterministic for a seed, and needs 8 trials
  per task (fewer is reported as unavailable).
- The report contains every row and labels the estimate.

## Boundaries (in addition to SPEC.md)

- Always: label the resampled number as an estimate; report a missed regression as missed.
- Never: tune gate thresholds to make a demo pass; call a model.

## Success criteria

1. Unit tests pass.
2. With all recordings: all three injected changes are caught and the clean run passes, or the
   report says plainly which did not.
