# Spec: `tau-adapter`

Module id `tau-adapter` from `CAPABILITY-MAP.md` (τ²-bench extension). Depends on `trace-core`.
Stack, commands, code style, and boundaries are inherited from `SPEC.md`; only module-specific
requirements appear here.

Status: approved with changes (2026-12-07), re-scoped the same day to zero spend. Implemented
2026-12-08 (everything except recording, which waits on the pilot's model choices). Binding
checked 2026-12-07 against τ²-bench source (package `tau2` 2.0.0, MIT license, commit
`65e418bb7cea9cbf546811ac9ec96e7f4468e6c4` of 2026-12-04). TripWire code depends only on its own
protocol below, so a later τ²-bench change touches one file.

τ²-bench is Sierra's successor to τ-bench. It keeps the retail and airline domains and the
simulated-user setup, so it serves the same purpose: results on a public benchmark instead of
self-written cases.

## Budget: zero spend

Every model call uses a free tier or a local model. No paid key, no credit purchase. The unit of
budget is **requests per day**, not dollars.

| Role | Provider | Free limit | Source |
|---|---|---|---|
| Agent, baseline config | OpenRouter, a `:free` model | 50 requests/day, 20 requests/minute (accounts with under $10 of lifetime credit purchases) | openrouter.ai/docs/api-reference/limits, checked 2026-12-07 |
| Agent, model-swap config | Gemini API, `gemini-3-flash-preview` | 20 requests/day per model, per project | ADR-0001: limit hit during recording, 2026-09-23 |
| Simulated user | Local model through Ollama | None (limited by the machine: Apple M1, 8 GB RAM) | — |

Consequences:

- A suite runs over many days. It must stop cleanly when a day's quota is used and resume the
  next day without redoing finished episodes.
- Actual spend is $0. Cost figures are **list-price estimates**: tokens × the provider's
  published paid price, labeled as such, and shown only for models with a sourced price entry.
  Tokens per task are always reported.
- Recording is the only step that uses quota. Replay, CI, the gate, and the results page use
  committed cassettes and need no key and no Ollama.
- Gemini's free tier may use request content to improve Google's products. τ²-bench data is
  public, so this is acceptable here. Never send private data through a free tier.
- Results use a different simulated user than τ²-bench's published scores, so they are not
  comparable to the leaderboard. The write-up says so.

## Objective

Run one τ²-bench episode (retail or airline) end to end through TripWire's own agent loop, so
that every model call, the agent's and the simulated user's, is a recorded, replayable span, and
the episode's τ²-bench reward lands in the run record.

Consumers: `passk-metrics` (reads `reward`, `task_id`, `trial`), `tau-assertions` (reads tool-call
spans), `policy-judge` (reads the transcript), `tau-gate` (runs suites in replay).

What success looks like: a reviewer replays a committed recording with no API key and gets the
same reward, the same spans (except span ids and timestamps), and the same token counts as when
it was recorded.

## Scope

In scope:

- Loading retail and airline tasks from τ²-bench, by domain, split, and task id.
- Exposing the domain's tools to the model as OpenAI function schemas, and running tool calls
  against a fresh copy of the domain database per episode.
- A simulated user driven by a local model through the gateway, with a fixed model shared by
  every agent configuration under test.
- Three gateway providers behind one interface: Gemini, OpenRouter, and Ollama, all through
  their OpenAI-compatible endpoints.
- The episode loop: user turn, agent turn (tool calls or a message), repeat until the simulated
  user ends the conversation (including after a transfer to a human) or a limit is hit.
- An explicit sampling temperature for the agent and the user, recorded on every run.
- Calling τ²-bench's reward checker on the finished episode and storing the reward.
- Per-trial cassettes, so trials 1–4 of one task never overwrite each other.
- Daily request quotas per provider and model, with pacing, clean stop, and resume.
- A 5-episode pilot that measures calls, tokens, and wall time per episode, and projects how many
  days the full plan takes at the configured quotas.

Out of scope: pass^k computation, assertions, judging, gating, reports, the telecom domain,
τ²-bench's own agent classes, and τ²-bench's own LLM client (it is never called).

## Contracts

### τ²-bench protocol

TripWire depends on this protocol only. One implementation wraps τ²-bench; unit tests use a fake
in-memory domain with two tools and one task, so tests never need τ²-bench installed.

```python
class TauDomain(Protocol):
    name: Literal["retail", "airline"]

    def task_ids(self, split: str) -> list[str]: ...
    def load_task(self, task_id: str) -> TauTask: ...
    def new_env(self, task: TauTask) -> TauEnv: ...      # fresh DB copy, no shared state
    def policy_text(self) -> str: ...                    # the domain policy given to the agent


class TauEnv(Protocol):
    def tool_schemas(self) -> list[dict[str, Any]]: ...  # OpenAI function-tool format
    def call_tool(self, call_id: str, name: str, arguments: dict[str, Any]) -> ToolResult: ...
    def reward(self, transcript: list[dict[str, Any]]) -> float: ...  # τ²-bench's checker, 0.0 or 1.0


class TauTask(BaseModel):
    domain: Literal["retail", "airline"]
    task_id: str
    user_system_prompt: str         # τ²-bench's user guidelines plus this task's scenario
    agent_opener: str               # the agent's first message, as τ²-bench sends it
```

The transcript format passed to `reward` is documented in `src/tripwire/bench/protocol.py`.

### τ²-bench binding (checked 2026-12-07)

Facts from the source at commit `65e418bb`:

- **License:** MIT. Allows use as a dependency and copying its data with the license notice.
- **Package:** `tau2` 2.0.0, `requires-python = ">=3.12,<3.14"`. Not on PyPI under that pin;
  install from git. Core dependencies include `litellm`, `fastapi`, `uvicorn`, `pandas`, and
  `numpy`, so importing `tau2` is heavy. TripWire's `requires-python` (`>=3.12`) must gain the
  same `<3.14` cap for uv to resolve it.
- **Data is not in the package.** Domain data lives in the repo's top-level `data/` folder, which
  the wheel does not include. `tau2` reads it from `TAU2_DATA_DIR`, once, at import. TripWire
  needs 10 files, about 10 MB: `db.json`, `policy.md`, `tasks.json`, `split_tasks.json` per
  domain, the English language pack (`multilingual/en/pack.yaml`, which renders the simulated
  user's guidelines), and `LICENSE`.
- **Splits:** retail has 114 tasks (`train` 74, `test` 40); airline has 50 (`train` 30, `test` 20).
- **Default temperatures:** `tau2.config` sets 0.0 for both the agent and the user.
- **Episode ending.** τ²-bench differs from τ-bench here. `transfer_to_human_agents` only returns
  `"Transfer successful"`; it does not end the episode. The simulated user then emits
  `###TRANSFER###`. The user simulator's stop check accepts `###STOP###`, `###TRANSFER###`, and
  `###OUT-OF-SCOPE###`. Retail and airline define no agent stop tools (only the `intake` domain
  does). So every natural ending is a user stop, and `TauEnv` needs no done signal.
- **Reward needs `EvaluationType.ALL`**, the default in `tau2.run`. It returns 0.0 unless the run
  ended on `USER_STOP` or `AGENT_STOP`. It always replays the episode's tool calls on a fresh
  environment and compares the database (`DB`). It adds other checks only when the task's
  `reward_basis` names them:

  | Check | In `reward_basis` of | LLM call? |
  |---|---|---|
  | `DB` | every retail and airline task | No |
  | `NL_ASSERTION` | 112 of 114 retail tasks | Yes, one per assertion, but only when the task's `nl_assertions` list is non-empty; an empty list scores 1.0 with no call |
  | `COMMUNICATE` | every airline task | Yes (semantic judge by default), but only when `communicate_info` is non-empty; an empty list scores 1.0 with no call |

  Test-split tasks whose reward needs an LLM:
  - Retail, non-empty `nl_assertions`: 36, 38, 39, 40, 45, 60, 62, 68, 70, 108, 111 (11 tasks).
  - Airline, non-empty `communicate_info`: 18 (1 task).

**Decision: exclude those 12 tasks.** The other 29 retail and 19 airline test tasks are scored by
the database check alone, with no model call, so the "never call τ²-bench's LLM client" rule
holds and rewards cost no quota. The write-up lists the excluded ids and why. Caveat to state
there: the excluded tasks may differ in difficulty from the rest.

Mapping (all inside `src/tripwire/bench/tau_binding.py`):

| Protocol | τ²-bench |
|---|---|
| `task_ids(split)` | `tau2.domains.<domain>.environment.get_tasks_split()[split]`, minus the excluded ids |
| `load_task(id)` | `get_tasks("base")`, matched by `id`; `user_system_prompt` is `UserSimulator(llm="unused", instructions=str(task.user_scenario)).system_prompt` (no model call), as `tau2.runner.build` builds it; `agent_opener` is `task.agent_opener` or `DEFAULT_FIRST_AGENT_MESSAGE` |
| `new_env(task)` | `get_environment()` (loads a fresh DB), then `env.set_state(initialization_data, initialization_actions, message_history=[])` from `task.initial_state`, as `Orchestrator._initialize_environment` does |
| `policy_text()` | `env.get_policy()` |
| `tool_schemas()` | `[tool.openai_schema for tool in env.get_tools()]` |
| `call_tool(id, name, args)` | `env.get_response(ToolCall(...))`, content and error flag unchanged: the evaluator replays tool calls with `strict_replay=True` and fails on any output mismatch |
| `reward(transcript)` | convert the transcript to `tau2` messages, build a `SimulationRun` with `termination_reason=USER_STOP`, call `evaluate_simulation(..., evaluation_type=EvaluationType.ALL, solo_mode=False, communicate_scoring=CommunicateScoring())`, return `.reward` |

Tasks that start mid-conversation (`initial_state.message_history`) or give the user tools are
also ineligible, because the loop supports neither. No retail or airline task does either at the
pinned commit.

Install: an optional dependency group `tau` with
`tau2 @ git+https://github.com/sierra-research/tau2-bench@65e418bb7cea9cbf546811ac9ec96e7f4468e6c4`.
Data: `scripts/fetch_tau_data.py` downloads the 10 files from that commit into
`data/tau/upstream/` (gitignored), checks each against `data/tau/upstream.sha256`, and the
binding sets `TAU2_DATA_DIR` before importing `tau2`. Both steps need no API key, so replay CI runs them too.

### Providers

```python
class ProviderConfig(BaseModel):
    name: Literal["gemini", "openrouter", "ollama"]
    base_url: str                    # OpenAI-compatible endpoint
    api_key_env: str | None          # None for ollama
    requests_per_day: int | None     # None = no daily cap (ollama)
    requests_per_minute: int | None  # pacing; None = no pacing
```

Defaults: Gemini `https://generativelanguage.googleapis.com/v1beta/openai/`, 20/day;
OpenRouter `https://openrouter.ai/api/v1`, 50/day, 20/minute; Ollama `http://localhost:11434/v1`,
no caps. Quotas are config, not code, so a changed free tier is a one-line edit.

The agent and the simulated user each get their own `ModelGateway` instance and provider. The
existing inbox-triage path keeps using Gemini with no config change. The model id sent to the
provider is the cassette's `model` field, so ids from different providers never collide
(`gemini-3-flash-preview`, `<vendor>/<model>:free`, `<model>:<size>`).

Rate-limit handling:

- Before each call, the quota tracker checks the provider-model's count for the current quota
  day. At the cap it raises `DailyQuotaReached` before calling.
- Pacing waits so calls never exceed `requests_per_minute`.
- A 429 from the provider is retried with exponential backoff, at most 3 times, then raises
  `DailyQuotaReached`. Each attempt counts against the local counter, since OpenRouter may count
  failed attempts. Clients are built with `max_retries=0`: the SDK's own hidden retries would be
  counted by the provider but not by `quota.json`, so the local count would drift low.
- Quota days: Gemini resets at midnight Pacific, OpenRouter at midnight UTC. Counters persist in
  `runs/tau/quota.json` so a restarted process does not overspend.

ADR-0005 records the move from one provider to three and the zero-spend rule.

### Run record (additive, no schema-version bump)

New optional fields on `RunRecord`, all defaulting to `None`, so every existing trace still
loads:

```python
benchmark: Literal["tau2"] | None = None
domain: str | None = None
task_id: str | None = None
trial: int | None = None         # 1-based
reward: float | None = None      # τ²-bench's reward; None if the episode never finished
config: str | None = None        # baseline | model_swap | prompt_edit | tool_desc_removed
agent_provider: str | None = None
user_model: str | None = None    # the simulated user's model id
user_provider: str | None = None
agent_temperature: float | None = None
user_temperature: float | None = None
```

Token and cost figures stay derived from spans. Reports split them by span `role`: agent and
simulated user are separate figures, never one total.

### Spans

The simulated user's calls are `ModelCallSpan`s with a new optional field
`role: Literal["agent", "user_sim"] = "agent"`. Default `"agent"` keeps every existing span valid.
No new span kind.

### Temperature

`ModelRequest` gains `temperature: float | None = None`. The gateway sends it only when set, so
the inbox-triage agent keeps the provider default it uses today.

Default for both the agent and the simulated user: `0.0`, τ²-bench's own default. Exception:
a model whose provider docs advise against lowering temperature keeps the provider's
recommended value. Before recording `model_swap`, check Google's Gemini docs for Gemini 3; if
they advise 1.0, that config uses 1.0. Record each doc URL and date in `docs/tau-pilot.md`. The
value is set per run, not per call, and is stored on the run record. pass^k still sees variance
at 0.0, because provider outputs are not deterministic; the pilot reports whether trials of one
task actually differ.

### Cassette key

`compute_cassette_key` gains three optional arguments: `temperature`, `trial`, and `scope` (the
task, `tau2/<domain>/<task_id>`, so two tasks whose opening turns happen to match never share a
recorded answer). Each is added to the hashed payload **only when not `None`**, so every
existing inbox-triage cassette keeps its key. τ²-bench cassettes live in `fixtures/tau/cassettes/`.

`ModelGateway` gains `role` (stamped on its spans), `trial` and `cassette_scope` (passed to the
key), `before_call` (runs before each real API call, never on replay; the quota tracker hooks in
here), and `reuse_cassettes` (record mode serves existing cassettes and calls the API only on a
miss, which is how a quota-cut episode resumes for free).
Without `trial`, trial 2 of a task would hit trial 1's cassette in record mode and replay the same
episode four times, making pass^4 meaningless.

### Episode loop

```
agent opener (TauTask.agent_opener) -> user_sim
loop:
    agent call (system = domain policy, tools = env.tool_schemas())
        tool_calls  -> env.call_tool for each, one role="tool" message each, continue agent
        message     -> hand to user_sim
    user_sim call -> message, or a stop token (###STOP###, ###TRANSFER###, ###OUT-OF-SCOPE###) -> end episode
stop on: user_sim stop token | max_steps | DailyQuotaReached | error
reward = env.reward(transcript) only when the episode ended on a user_sim stop token
```

Outcome values reuse `LoopResult`'s `completed | budget_exceeded | error`. A user stop token is
`completed`, whichever of the three it is. Only `completed` episodes get a reward.

An episode cut by `DailyQuotaReached` or by a transient provider error (timeout, connection
error, HTTP 5xx) is **discarded, not recorded as a failure**: its partial
cassettes stay on disk, and the next run replays them up to the cut and continues live. Quota
and the network are properties of the free tier, not of the agent, so they must never lower
pass^k. Episodes ended
by `max_steps` or `error` record `reward=None`, and `passk-metrics` counts them as failures.

### Limits (set from the pilot, 2026-12-09)

- `max_steps = 30` model calls per episode, agent and user together. The pilot's finished
  episodes used 9 to 15; a 60-step limit let a simulated-user goodbye loop (the user kept saying
  thank you and never sent a stop token) spend 33 agent calls. Hitting the limit is still
  `budget_exceeded`, a failure.
- `agent_max_tokens = 8192`, `user_max_tokens = 2000`. Nemotron reasons before it answers, and a
  2,000-token limit cut it off mid-reasoning (`finish_reason="length"`), which counted against
  the agent for a limit TripWire set. Above the gateway's 4,096 threshold, agent calls stream;
  streaming was checked live on OpenRouter on 2026-12-09.
- Both token limits are part of the cassette key, so episodes recorded under other limits are
  not reused.

### Simulated-user context

The Ollama server must run with `OLLAMA_CONTEXT_LENGTH=8192`. Its 4096 default overflows on long
conversations (observed prompts up to 3868 tokens by 2026-12-11), and the HTTP 400 would count
against the agent. `scripts/tau_daily_record.sh` sets it and refuses to record without it. The
model name is unchanged, so cassette keys are unaffected.

### Resumable suites

A suite run is a list of `(config, domain, task_id, trial)` episodes, ordered trial by trial with
domains interleaved. Traces go to `runs/tau/recorded/<config>/<domain>/<task_id>/trial-<n>/`
(record and live) or `runs/tau/replay/...` (replay). In record and live mode it skips every
episode with a finished run record; replay always re-runs everything, since it is free and is the
check that recordings still reproduce. On `DailyQuotaReached`, or after transient errors on 2
episodes in a row, it writes what is finished, prints the remaining count (discarded episodes
included) and the quota reset time when there is one, and exits 0. A single transient error
discards that episode and moves on. Running the same command again continues.

## Recording plan

All counts are episodes. The plan is sized for the free quotas above.

- **Gate subset:** 10 tasks, 5 retail and 5 airline, drawn at random with a recorded seed by
  `scripts/draw_tau_subset.py` from the eligible test tasks (29 retail, 19 airline, after the
  exclusions above), committed before the pilot.
- **Configs:**

| Config | Agent | Trials | Episodes |
|---|---|---|---|
| `baseline` | OpenRouter free model | 8 (1–4 baseline, 5–8 one independent clean run) | 80 |
| `prompt_edit` | same | 4 | 40 |
| `tool_desc_removed` | same | 4 | 40 |
| `model_swap` | `gemini-3-flash-preview` | 4 | 40 |
| **Total** | | | **200** |

- `model_swap` doubles as the second model for the pass^1 and pass^4 comparison.
- Order: pilot, `baseline` trials 1–4, the three regression configs, then `baseline` trials 5–8.
  If quota runs short, the clean run is what gets cut.
- `model_swap` uses Gemini's quota and the others use OpenRouter's, so they record in parallel.
- Days needed = agent calls per config ÷ that provider's daily quota. The pilot measures agent
  calls per episode and writes this projection. At an assumed 12 agent calls per episode,
  OpenRouter's 160 episodes take about 38 days and Gemini's 40 take about 24, run in parallel.
  This estimate is replaced by the pilot's number.

The baseline agent model is chosen at the pilot from OpenRouter's free models that support tool
calling. Pin the exact id. A free model can be withdrawn later; committed cassettes still replay.

The simulated user model is chosen at the pilot from small Ollama models that fit the machine
(under about 3 GB on disk; 5.4 GB disk was free on 2026-12-07). Downloading it needs the
owner's approval. It must follow the stop-signal protocol on all 5 pilot episodes.

## Commands

```
uv run tripwire run --config <baseline|prompt_edit|tool_desc_removed|model_swap> \
    --tasks subset:gate --trials 1-4 --mode <live|record|replay>
uv run tripwire pilot --episodes 5     # writes docs/tau-pilot.md
uv run tripwire quota                  # today's used and remaining requests per provider-model
```

Configs live in `data/tau/configs.toml`: agent provider and model, user provider and model,
temperatures, and which prompt or tool-description variant to load. `prompt_edit` and
`tool_desc_removed` take `model_from = "baseline"`, so only the injected change differs. Models
left empty are chosen at the pilot; until then `--model` and `--user-model` fill them in, and the
commands refuse to start without them.

## Project structure

```
agents/tau/              agent under test: system prompt, loop (no assertions/judge imports)
  loop.py                episode loop
  user_sim.py            simulated user (prompt + gateway call)
  prompt.md
  prompt_edit.md         the injected prompt regression
src/tripwire/bench/
  tau_binding.py         the only file that imports τ²-bench
  protocol.py            TauDomain, TauEnv, TauTask
  quota.py               ProviderConfig, quota tracker, pacing, DailyQuotaReached, 429 retry
  suite.py               configs, episode planning, resumable suite runner
  pilot.py               pilot measurements, projection, docs/tau-pilot.md
fixtures/tau/cassettes/  recorded τ²-bench model calls (committed once recorded)
data/tau/subsets.json    the gate subset (5 retail + 5 airline task ids), seed and draw script
                         recorded in it, committed before the pilot
data/tau/configs.toml    the four configs
data/tau/upstream.sha256 SHA-256 of each upstream data file at the pinned commit
data/tau/upstream/       fetched τ²-bench data (gitignored)
scripts/draw_tau_subset.py  draws the subset from the eligible test tasks with a fixed seed
scripts/fetch_tau_data.py   downloads and verifies the pinned data files
docs/decisions/0005-free-tier-providers.md
tests/unit/test_tau_*.py fake domain (tests/unit/tau_fakes.py), scripted model client, fake clock
tests/integration/test_tau_binding.py  the real binding; skipped without the tau group and data
```

## Testing strategy

All unit tests use the fake domain, a scripted model client, and a fake clock; none import
τ²-bench, call the network, or need Ollama.

- Episode loop: tool calls, user turns, each of the three user stop tokens, max steps, error
  finish reason.
- Reward is recorded only on `completed`.
- Quota: the call that would exceed the daily cap raises `DailyQuotaReached` before any request
  is sent; counters survive a restart; the counter resets at each provider's own reset time.
- Pacing: 21 calls on a 20/minute provider take at least one minute of fake-clock time.
- 429 handling: three retries with backoff, each counted, then `DailyQuotaReached`.
- A quota-cut episode gets no run record and no reward, and resumes from its partial cassettes.
- Resume: a suite stopped partway and run again records only the missing episodes.
- Trial and temperature in the cassette key: same request with trial 1 and trial 2 gives
  different keys, and likewise two temperatures; both `None` gives the exact key the current code
  gives (regression test on a committed inbox cassette).
- Temperature: sent to the provider only when set; stored on the run record.
- Token split: agent and user figures are computed from span `role` and never summed into the
  agent figure.
- Import boundary: extend `tests/unit/test_boundaries.py` to cover `agents/tau`.
- Replay round trip: one recorded fake-domain episode replays to identical spans (except span
  ids and timestamps) and reward.

Binding tests (`tests/integration/test_tau_binding.py`, skipped unless the `tau` group and the
fetched data are present):

- Every id in the eligible pool scores with the network blocked (no LLM call), using a scripted
  transcript.
- Every excluded id has a non-empty `nl_assertions` (retail) or `communicate_info` (airline), so
  the exclusion list stays correct if the data changes.
- Replaying one recorded episode's tool calls through `call_tool` gives byte-identical outputs.

One integration check, run by hand after binding: one retail and one airline episode in `record`
mode, then the same in `replay` with every API key unset and Ollama stopped.

## Boundaries (in addition to SPEC.md)

- Always: run τ²-bench's reward checker unmodified. Record agent and user model ids and
  providers on every run. Label every dollar figure as a list-price estimate.
- Ask first: adding τ²-bench as a dependency; downloading a local model; any change to the gate
  subset's task ids once committed; switching the simulated user's model; changing either
  temperature; any spend, including credit purchases.
- Never: call τ²-bench's own LLM client; let a reward be computed for an episode that did not
  finish; count a quota-cut episode as a failure; edit τ²-bench's task data or reward code; pick
  or re-draw the gate subset after seeing any episode result; use several accounts to multiply a
  free quota; send private data through a free tier.

## Success criteria

1. One retail and one airline episode run in `record` mode and produce a trace with agent and
   `user_sim` model-call spans, tool-call spans, and a reward on the run record.
2. Replaying them with every API key unset and Ollama stopped gives identical spans (except span
   ids and timestamps), reward, and token counts.
3. Four trials of one task produce four distinct cassette sets.
4. Every existing inbox-triage cassette still replays (no key change).
5. A suite never sends a request past a provider's configured daily cap, stops cleanly, and
   resumes the next day without re-recording finished episodes. Shown by unit tests.
6. The 5-episode pilot writes `docs/tau-pilot.md` with, per episode: agent calls, user calls,
   agent and user tokens, and wall time; plus the projected days to finish the 200-episode plan
   at the configured quotas. No larger run starts before it exists.
7. `data/tau/subsets.json` is committed, with its seed, before the pilot records anything.

## Decided after the pilot

### Clean-run false-failure study (`regression-demos`)

The free quotas allow one independent clean run (baseline trials 5–8), not ten. Report:

- the gate's result on that one clean run, and
- a resampled estimate of the false-failure rate from the 8 baseline trials, labeled as an
  estimate.

The claim is "0 false failures on 1 independent clean run; estimated false-failure rate [X]%",
not "0 false failures over 10 clean runs".

## Open questions

1. ~~Adding the `tau` dependency group and the `<3.14` Python cap~~ — approved and done
   2026-12-08 (`uv sync --group tau`). It left about 3.9 GB of disk free.
2. List prices for the agent models, from each provider's official pricing page, with URL and
   date, for `PRICE_TABLE`. Needed only for the list-price cost estimate; recording does not wait
   on it.
3. Which OpenRouter free model is the baseline agent, and which Ollama model is the simulated
   user. Both chosen at the pilot.
4. Gemini's current free-tier limits for `gemini-3-flash-preview`: confirm on the owner's AI
   Studio rate-limit page before the pilot. ADR-0001's 20/day figure is from 2026-09-23.
