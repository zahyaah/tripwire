# ADR-0005: Free-tier providers and a local simulated user for τ²-bench

## Status
Accepted

## Date
2026-12-08

## Context
The τ²-bench extension (SPEC-tau-adapter.md) needs about 200 recorded episodes, each with tens of
model calls from the agent and from a simulated user. The owner cannot spend money on model APIs:
a $100 paid budget was rejected on 2026-12-07. The available resources are OpenRouter's free
models, Gemini's free tier, and an Apple M1 laptop with 8 GB of RAM that can run a small local
model through Ollama.

ADR-0001 chose one provider, Gemini, for the inbox-triage agent. Its free tier allows 20 requests
per day per model, which alone would take months for the τ²-bench plan.

## Decision
- Three providers behind the same OpenAI-compatible gateway: Gemini, OpenRouter, and Ollama
  (`src/tripwire/bench/quota.py`). The inbox-triage agent is unchanged and still uses Gemini.
- Budget is counted in requests per day per provider and model, not dollars. A quota tracker
  refuses a request that would pass the daily cap, paces per-minute limits, and persists its
  counts. A suite that hits a cap stops cleanly and resumes the next day.
- The simulated user runs on a local Ollama model, so it uses no free-tier quota.
- Every dollar figure is a list-price estimate from token counts. Actual spend is $0.

## Consequences
- Recording takes weeks rather than days (the pilot measures the real figure).
- Results use a different simulated user from τ²-bench's published scores, so they are not
  comparable to the leaderboard. The write-up must say so.
- Free models can be withdrawn. Committed cassettes still replay, and CI needs no key.
- Gemini's free tier may use request content to improve Google's products. τ²-bench data is
  public; private data must never go through a free tier.

## Alternatives considered
- **Paid keys ($100 cap).** Rejected by the owner: no budget.
- **OpenRouter's $10 one-time credit purchase**, which raises the free-model limit from 50 to
  1,000 requests per day. Not chosen: still a purchase. It remains the single largest lever if
  the budget changes.
- **Agent on a local model too.** Unlimited, but a model small enough for 8 GB of RAM is weak at
  tool calling; results would say more about the model than about the gate.
