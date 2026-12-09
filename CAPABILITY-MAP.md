# Capability Map: TripWire

An evaluation and observability harness for multi-step agents. The system under test is an
Inbox Triage Agent rebuilt on synthetic data; TripWire is the harness around it.

This initiative bundles several independently testable capabilities, so it is decomposed into
modules before any module spec is written. Module ids are stable and are how specs, plans, and
tasks select work.

| Module id | Responsibility | Depends on |
|---|---|---|
| `trace-core` | Run/span/step record schema, run ids, JSONL trace store, per-step token, cost, and latency accounting, model-call record/replay gateway | — |
| `synthetic-data` | Deterministic synthetic inbox corpus (threads, customers, orders) and the golden set format: inputs plus expected tool calls, arguments, order, and outcomes | — |
| `agent` | The Inbox Triage Agent under test: tool definitions, tool implementations over the corpus, system prompt, instrumented agent loop | `trace-core`, `synthetic-data` |
| `assertions` | Per-step assertion matchers (tool called, arguments, order, forbidden calls, call counts, final outcome, step/cost budgets) and the assertion runner | `trace-core`, `synthetic-data`, `agent` |
| `judge` | LLM-as-judge scoring against a rubric, human label store and labeling CLI, calibration statistics (agreement, Cohen's kappa, quadratic-weighted kappa, bootstrap CI) with a dev/holdout split | `trace-core`, `synthetic-data` |
| `report` | Self-contained HTML trace viewer (waterfall timeline, step drill-down, assertion overlay, cost column) and machine-readable run summaries | `trace-core`, `assertions`, `judge` |
| `ci` | pytest regression suite, baselines, regression gate thresholds, GitHub Actions workflow, PR summary comment | `assertions`, `judge`, `report` |

Build order: `trace-core`, `synthetic-data` → `agent` → `assertions` → `judge` → `report` → `ci`

Dependency notes:

- `agent` depends on `trace-core` for instrumentation; `trace-core` never imports `agent`. The
  agent is one consumer of a generic harness, which is what makes the harness reusable for a
  second agent later.
- `assertions` reads traces produced by `trace-core` and expectations produced by
  `synthetic-data`. Its scoring primitives (`matchers.py`, `results.py`) never import `agent` and
  assert over recorded spans only, never a live agent object — that's what lets them run
  unmodified against a second agent's trace later. The assertion *runner* (`runner.py`) is the
  one exception, by necessity: it is the orchestrator that executes the agent (via
  `agent`'s `run_agent`) and hands the resulting trace to the matchers — something has to call
  the thing being measured. It depends on `agent` today because there is only one agent to run;
  making the runner agent-pluggable is future work, not a Task 10 requirement. (Corrected from
  this map's original Phase 0 draft, which stated the no-`agent`-import rule too broadly — Task
  9's matchers keep it exactly; Task 10's runner could not.)
- `judge` and `assertions` are siblings, not a chain: deterministic assertions cover routing,
  the judge covers quality that assertions cannot express. Either can ship without the other.
- `ci` is the only module that depends on all of the scoring modules, because the regression
  gate is the thing that combines them into a build verdict.

Each module gets its own spec (`SPEC-<module-id>.md`) written in build order, after this map is
approved. `SPEC.md` at the project root holds the foundations shared by every module: stack,
commands, structure, style, testing strategy, and boundaries.

---

# Capability Map: τ²-bench extension

Runs TripWire against a public benchmark: τ²-bench, retail and airline domains only (telecom
excluded). TripWire takes only the domain data, the tool implementations, and the reward checker
from τ²-bench. TripWire's own agent loop runs every episode, so every model call, including the
simulated user's, goes through `ModelGateway` and is recorded.

τ²-bench's reward is ground truth for pass/fail. Assertions and the judge explain failures; they
never overrule the reward.

Zero spend: every model call uses a free tier (OpenRouter, Gemini) or a local model (Ollama, for
the simulated user). Budget is counted in requests per day. Dollar figures are list-price
estimates from token counts. Recording uses quota; replay, CI, and the results page do not.

| Module id | Responsibility | Depends on |
|---|---|---|
| `tau-adapter` | Episode runner over τ²-bench domains: task loading, tool binding, simulated user, agent loop, reward capture, per-trial cassettes, three providers, daily quotas with resume | `trace-core` |
| `passk-metrics` | pass^k (unbiased per-task estimator), per domain and per model, cost per task, p95 latency; reads traces only | `trace-core` |
| `tau-assertions` | Golden expectations derived from each task's expected actions, scored by the existing matchers; diagnostic only | `assertions`, `tau-adapter` |
| `policy-judge` | Policy-violation rubric, 100 stratified hand labels, calibration via the existing kappa code; gate-eligible only at holdout kappa >= 0.7; judge model is a free model no agent config uses, so it never competes for an agent's quota | `judge`, `tau-adapter` |
| `tau-gate` | Gate on pass^4 drop and agent tokens-per-task rise (simulated-user tokens reported apart), per-task flake rule, local record command (free keys and Ollama stay on the owner's machine), keyless replay CI | `passk-metrics`, `policy-judge` |
| `regression-demos` | Three injected regressions (prompt edit, model swap, removed tool description) and the clean-run false-failure study: one independent clean run plus a labeled resampled estimate | `tau-gate` |
| `results-site` | Static results page with trace replay, README results table, badge | `report`, `passk-metrics` |
| `marketplace-action` | The gate packaged as a reusable GitHub Action, under `action/` until it moves to its own repo for the Marketplace | `tau-gate` |

Build order: `tau-adapter` → `passk-metrics`, `tau-assertions` → `policy-judge` → `tau-gate` →
`regression-demos` → `results-site`, `marketplace-action`

Dependency notes:

- The τ²-bench agent lives under `agents/`, like `inbox_triage`, and follows the same import
  boundary (ADR-0004): it never imports `assertions` or `judge`.
- `passk-metrics` reads `RunRecord.reward` and spans only. It never imports τ²-bench, so it works
  on any agent whose run records carry a reward.
- `tau-gate` extends the existing `ci` module's gate rather than replacing it.
