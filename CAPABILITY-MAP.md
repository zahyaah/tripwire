# Capability Map: TripWire on τ²-bench

TripWire gates changes to an agent on τ²-bench retail and airline tasks (telecom excluded). It
takes only the domain data, the tool implementations and the reward checker from τ²-bench; its own
agent loop runs every episode, so every model call, the simulated user's included, goes through
`ModelGateway` and is recorded. τ²-bench's reward is ground truth for pass or fail: assertions and
the judge explain failures, they never overrule the reward.

| Module id | Responsibility | Depends on |
|---|---|---|
| `trace-core` | Run and span records, JSONL traces, price table, the replay / record / live model gateway | — |
| `tau-adapter` | Episode loop, τ²-bench binding, simulated user, per-trial cassettes, free-tier quotas, resumable suites | `trace-core` |
| `passk-metrics` | pass^k per task and group, agent tokens per task, p95 agent-call latency; reads traces only | `trace-core` |
| `tau-assertions` | Diagnostic tool-call checks derived from each task's expected actions | `trace-core`, `passk-metrics` |
| `policy-judge` | Two-question policy judge, hand labels, agreement on a dev/holdout split | `trace-core` |
| `tau-gate` | Gate on pass^4 drop and token rise with a flake rule; keyless replay CI | `passk-metrics` |
| `regression-demos` | Three injected regressions and the clean-run false-failure check | `tau-gate` |
| `results-site` | Static results site with trace replay, README table and badge | `passk-metrics`, `tau-gate` |
| `marketplace-action` | The gate as a reusable GitHub Action (`action/`) | `tau-gate` |

Build order: `trace-core` → `tau-adapter` → `passk-metrics` → `tau-assertions`, `policy-judge` →
`tau-gate` → `regression-demos` → `results-site`, `marketplace-action`

Notes:

- The agent (`agents/tau`) never imports what scores it, and no scoring module imports the agent
  or τ²-bench; only `bench/tau_binding.py` imports τ²-bench (ADR-0004, enforced by
  `tests/unit/test_boundaries.py`).
- `bench/suite.py` is the one orchestrator that runs the agent, so it imports `agents.tau`.

Each module's spec is `SPEC-<module-id>.md`; `SPEC.md` holds what they share.
