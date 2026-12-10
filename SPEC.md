# Spec: TripWire (project foundations)

Shared by every module spec (`SPEC-<module-id>.md`, indexed by `CAPABILITY-MAP.md`). Module specs
add only what is specific to them.

## Objective

Answer one question for a reviewer: **did this change to the agent's prompt, tools, or model make
it worse on a public benchmark, before merging, without running anything locally?**

TripWire runs its own agent on τ²-bench retail and airline tasks, records every model call,
scores each episode with τ²-bench's own reward, and gates a pull request on pass^4 and agent
tokens per task against a committed baseline. CI replays recordings; it never calls a model.

Success criteria:

- pass^1 and pass^4 for two agent models on the gate subset, from recorded episodes.
- Three injected regressions (prompt edit, model swap, removed tool descriptions) each fail the
  gate; clean re-runs of the baseline pass it.
- A policy judge whose agreement with hand labels is reported on a holdout split, and which is
  trusted only where holdout kappa is at least 0.7.
- Every number in the README and on the results site traces to a committed recording.

## Tech Stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Environment | `uv` (`pyproject.toml` + `uv.lock`, committed) |
| Benchmark | τ²-bench, pinned commit, optional `tau` dependency group (ADR-0005) |
| Model access | `openai` SDK against OpenAI-compatible endpoints: OpenRouter free, Gemini free, local Ollama (ADR-0001, ADR-0005) |
| Schemas | `pydantic` v2; tagged unions for every variant (span kinds, gateway modes) |
| CLI | `typer` |
| Results site | React 19 + Astryx in `site-app/`, built bundle committed (SPEC-results-site.md) |
| Statistics | hand-written kappa and bootstrap (ADR-0003); no scikit-learn |
| Lint | `ruff` with `select = ["ALL"]` minus formatter conflicts; complexity capped (`pyproject.toml`) |
| Types | `mypy --strict` on `src/` and `agents/`, with `warn_unreachable`; `match` on a union ends in `assert_never` |

Model-call rules, because getting them wrong invalidates the metrics:

- Token counts come from `response.usage` only. No third-party tokenizer.
- Tool arguments are parsed as JSON objects, never string-matched.
- The agent loop is TripWire's own, not a vendor tool runner: the harness records every step.
- Judge output is structured (`response_format` JSON schema from the pydantic verdict model),
  never parsed from prose.

## Commands

```
uv sync --group tau                                   # τ²-bench, pinned
uv run python scripts/fetch_tau_data.py               # its data, hash-verified
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest -q
uv run tripwire --help                                # run, metrics, assertions, gate, judge, site, ...
```

## Project Structure

```
agents/tau/            the agent under test: prompt variants and the episode loop
src/tripwire/
  core/                run and span records, ids, JSONL trace store
  cost/                price table
  llm/                 model gateway: replay / record / live, cassettes
  bench/               τ²-bench binding, free-tier quotas, resumable suites
  metrics/             pass^k, agent tokens, p95 latency
  assertions/          diagnostic tool-call checks
  judge/               policy judge, agreement statistics
  report/              gate, injected-regression demos, results site
  cli.py
site-app/              results-site source (React + Astryx)
data/tau/              configs, gate subset, expectations, labels
fixtures/tau/          committed cassettes
baselines/tau.json     the gate's baseline
tests/unit/            fast, no network
tests/integration/     the real τ²-bench binding, skipped without the `tau` group and data
```

## Testing Strategy

- Unit tests use an in-memory fake domain and scripted model clients (`tests/unit/tau_fakes.py`);
  no test calls a model or the network.
- Statistics are tested against hand-computed values.
- Import boundaries are tested on the AST (`tests/unit/test_boundaries.py`, ADR-0004).

## Boundaries

**Always:**

- Run lint, format check, mypy and pytest before committing.
- Keep `uv.lock` in sync with `pyproject.toml`.
- Update the relevant spec before changing a documented decision.
- Record model, provider, temperature, prompt hash and harness version on every run record.
- Report a judge question with its agreement number, never alone.

**Ask first:**

- Adding a dependency.
- Changing the gate subset, the judge rubric, or the gate thresholds: they are the measuring
  instruments.
- Re-recording cassettes in bulk, or changing an agent or user model, which invalidates baselines.
- A trace-record change that committed traces cannot be read under.

**Never:**

- Commit an API key or real customer data.
- Spend money on model calls: free tiers and local models only (ADR-0005).
- Let the agent import what scores it, or scoring code import the agent or τ²-bench.
- Tune the judge prompt against the holdout split.
- Fabricate a metric. A number not measured in a recorded run does not go in a report.
