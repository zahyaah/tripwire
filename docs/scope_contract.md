# Scope contract

Written before the two-lane gate was built. If the code and this page disagree, the code is wrong.

**TripWire is a change-aware merge gate for one tool-calling agent, evaluated on ten τ²-bench
retail and airline tasks. It has two lanes and a router that picks between them.**

## Replay lane: a harness regression gate

- Re-runs the agent loop against recorded model answers. Deterministic, no API key.
- **Costs $0 per run after the recordings exist.** Making them is not free: see "Cost".
- Catches: harness bugs, parser regressions, tool-call handling errors, scoring and metrics
  errors, and any code change that alters what is sent to the model (the recording is missing).
- **Does not catch prompt, tool-description, or model changes.** Those change the model calls that
  were frozen. A pass here says nothing about how the model will behave.

## Live canary lane: a small behaviour check

- Runs when a PR touches prompts, tool schemas, model IDs, sampling parameters, or code that
  builds the model request.
- Fresh model calls, never recordings. Reports fresh token cost, pass^1, latency and the safety
  checks.
- **Hard cap of $0.25 per PR**, enforced in code before each call: a call that could pass the cap
  at peak list price is not sent.
- **Fails closed.** Cap reached, key missing, provider down, or trials missing: the lane fails. It
  never passes on partial evidence.

## Safety checks

Tool allowlist, unauthorized access, PII exposure, approval boundary, prompt-injection canary. They
run on every trace either lane produces. Each returns pass, warn or fail, or says it was not
exercised.

## What TripWire does not catch

- **Small behaviour regressions.** The canary is small. The size of drop it can and cannot detect
  is in `docs/evaluation_protocol.md`, computed before it was run.
- Regressions on tasks, tools or domains outside the ten gate tasks.
- Provider-side model changes between PRs. Nothing runs when no PR is open.
- Harm that no check describes. The safety checks are rules over traces, not a judgement of intent.
- Injection attacks in general. One planted instruction is tested, not a red-team suite.
- Bad advice, tone, or false statements to the user. No calibrated judge exists for these: the
  repo has a judge, but no hand labels, so it blocks nothing and no agreement figure is claimed.
- A malicious collaborator. A PR can edit the gate itself. The router flags those files for human
  review, but only review and branch protection stop it.

## Cost

| Item | Cost |
|---|---|
| Replay lane, per run | $0 |
| Live lane, per PR | capped at $0.25 |
| Recording or refreshing the baseline | paid; the measured figure is in `docs/evaluation_results.md` |
| GitHub Actions | $0 on a public repository |

A baseline refresh is needed after every accepted prompt, tool or model change. That is a cost of
using a replay lane.
