# τ²-bench pilot

> **Superseded settings.** This pilot ran with `max_steps = 60` and a 2,000-token limit per
> call. Two of its five episodes failed on those limits, not on the agent: retail/26 hit the step
> limit in a simulated-user goodbye loop, and airline/29's agent reply was cut off mid-reasoning.
> The limits are now 30 steps and 8,192 agent tokens (SPEC-tau-adapter.md § Limits), and these
> five episodes are re-recorded as baseline trial 1 under the new settings. The measured calls,
> tokens and times below are kept as the pilot's record.

Date: 2026-12-09. Config: `baseline`, trial 1. Agent: `nvidia/nemotron-3-ultra-550b-a55b:free` (openrouter). Simulated user: `qwen3:4b-instruct` (ollama).

Written by `tripwire tau pilot` (SPEC-tau-adapter.md, success criterion 6). Spend: $0;
every call used a free tier or a local model.

## Episodes

| Task | Outcome | Reward | Agent calls | User calls | Agent tokens | User tokens | Wall time (s) |
|---|---|---|---|---|---|---|---|
| retail/9 | completed | 1 | 10 | 4 | 80230 | 5414 | 171.2 |
| airline/13 | completed | 1 | 6 | 3 | 43524 | 3173 | 79.8 |
| retail/26 | budget_exceeded | — | 33 | 27 | 314712 | 57762 | 162.8 |
| airline/29 | error | — | 5 | 1 | 39023 | 792 | 70.6 |
| retail/64 | completed | 1 | 11 | 4 | 90143 | 5102 | 119.0 |

Mean per episode: 13.0 agent calls, 7.8 user calls, 113526 agent tokens, 14449 user tokens, 120.7 s.

## Projection for the 200-episode plan

Agent calls only: the simulated user runs locally and uses no quota. Providers record in
parallel, so the plan takes as long as the slowest provider.

| Agent provider | Configs | Episodes | Agent calls | Requests/day | Days |
|---|---|---|---|---|---|
| gemini | model_swap | 40 | 520 | 20 | 26 |
| openrouter | baseline, prompt_edit, tool_desc_removed | 160 | 2080 | 50 | 42 |

Estimated recording time: 42 days.

## Still to record here by hand

- Agent and user model ids chosen, and why (SPEC open question 3).
- Gemini 3 temperature guidance: doc URL, date, and the value used for `model_swap`.
- Gemini free-tier limit confirmed on the AI Studio rate-limit page, with date.
