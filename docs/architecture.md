# Architecture

TripWire runs an agent on τ²-bench tasks, records everything it did as a flat, typed trace, and
reads only those traces afterwards. Scoring, gating and the results site never touch a live
agent, so the same code works on an episode from five seconds ago or a recording from last month.

## The pipeline

```
data/tau/configs.toml        agent configs (baseline + injected regressions), the shared user model
data/tau/subsets.json        the fixed gate subset of retail and airline tasks
        |
        v
bench/suite.py               resumable suite: one episode per (config, task, trial)
agents/tau/loop.py           the episode: simulated user and agent take turns
        |  every model call through llm/gateway.py: replay | record | live
        v
runs/tau/.../trace.jsonl     append-only run record + spans, crash-safe
fixtures/tau/cassettes/      the recorded answers, committed
        |
        +--> metrics/passk.py       pass^k, agent tokens, p95 latency
        +--> assertions/tau.py      which tool call went wrong (diagnostic)
        +--> judge/policy.py        policy questions, calibrated against hand labels
        |
        v
report/tau_gate.py           offline comparison of two metrics reports (docs/gate_rules.md)
report/tau_site.py           static results site (site-app/ bundle) and README table
.github/workflows/eval.yml   router, replay lane, live canary lane, one final check
```

## Record and replay

`ModelGateway`'s mode is a tagged union. `Replay` reads cassettes only and never needs a key;
`Record` serves a request from its cassette when one exists and calls the API only on a miss, so
an episode cut off by a daily quota resumes for free the next day; `Live` calls the API and saves
nothing. A cassette key hashes everything that determines the answer, plus the trial number (so
four trials are four samples) and the task (so two tasks never share an answer). Full rationale:
ADR-0002.

## Boundaries

The agent never imports the modules that score it, and scoring never imports the agent or
τ²-bench. Only `bench/tau_binding.py` imports τ²-bench, so a τ²-bench change touches one file.
`bench/suite.py` is the single orchestrator that runs the agent. Rationale: ADR-0004; enforced on
the AST by `tests/unit/test_boundaries.py`.

## The merge gate

```
diff ──> router.py ──┬── replay ──> report/replay.py    every recorded episode must match exactly
                     └── live ────> bench/canary.py     36 fresh episodes, each call through
                                      cost/budget.py    the spend cap
                                      safety/checks.py  five checks on every trace
                                      report/canary.py  verdict; incomplete means blocked
                                      metrics/shift.py  acts differently? warns, never blocks
                                      base run, only after a failure: is the baseline stale?
```

The router reads only the diff. `bench/fingerprint.py` checks it: a scripted episode per domain runs
through the real loop and SDK with a stub network, and everything sent to the model is hashed. The
whole package is imported first, so a patch hidden in any of its modules is in force. If a
change was routed to replay only and that hash moved, the route job fails. The hash is compared with
the base branch's copy, so a change cannot vouch for itself.

## Money

`SpendLedger` reserves the worst case of a call before sending it (each request byte counted as a
token, full `max_tokens` of output, peak price) and refuses a call that could pass the cap. The bill
then replaces the reservation. A model without a listed price cannot be used in the live lane.
`bench/quota.py` separately counts free-tier requests for providers that limit by request.

## Judge calibration, not judge trust

The policy judge answers two yes/no questions per episode through structured output. Its answers
are compared with the owner's hand labels on a dev/holdout split chosen by a hash of the run id;
a question counts only once 100 episodes are labeled and its holdout kappa is at least 0.7 on at
least 20. **Measured kappa is 0.21, so the judge is not calibrated and blocks nothing.** The statistics are hand-written so the number can be checked (ADR-0003).
