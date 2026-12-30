# Resume bullets

Every number is in `docs/evaluation_results.md` or `docs/router_evaluation.md`. Keep the limits: they
are what an interviewer will ask about first.

- Built a two-lane merge gate for an LLM tool-calling agent on τ²-bench: a deterministic replay lane
  (120 recorded episodes, $0 per run, blind to prompt and model changes by design) and a live
  canary with a $0.25 per-PR cap enforced before each API call.
- Found that the agent under test obeyed instructions planted in tool results in 46 of 55 probe
  episodes (one payload, two tasks), and turned a recorded case into a regression test.
- Pre-registered the canary's evaluation (exact stratified permutation and Fisher tests, Holm
  correction, power analysis) and reported that it fell short: of 6 injected changes, 1 was caught, 3
  were missed and 2 stopped at the spend cap; 2 of 14 unchanged runs failed (95% CI 1.8% to 42.8%),
  under a safety rule amended after the registered one failed 14 of 14. An exploratory analysis
  points to a stale baseline on one task; it is not confirmed.
- Built a change router checked against executed ground truth: no miss on 28 model-facing synthetic
  edits it was tuned on, 2 of 6 missed on later obfuscated ones (a request-hash guard backs it up), 14 of 27 harmless edits
  over-routed.

- Designed a behaviour-shift test (stratified permutation on tool-call distance) that, on the saved
  traces and at no extra model cost, saw all 4 measured changes where pass/fail statistics saw 1, and
  flagged 0 of 14 unchanged runs (and later 1 unchanged CI run). Exploratory: designed after those results were known, one run per
  change; on an older recording it saw 1 of 2.
- Planted violations in up to 319 real conversations and found the approval check read "Absolutely
  not" as consent and the privacy check missed reformatted birth dates; fixed both.

Do not claim: a detection rate for the behaviour-shift test, an external user, a calibrated judge, a validated live gate, or a false-failure rate
under 5%.

PENDING, so not usable yet: the 30-run canary false-failure rate (`--mode canary --runs 16`). The live lane has
run in CI twice, which proves the wiring and not the error rate. The judge's kappa is 0.21 against AI drafts the owner approved: say both parts or neither.
