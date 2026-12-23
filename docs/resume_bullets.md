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
  edits it was tuned on, 2 of 6 missed on later obfuscated ones, 14 of 27 harmless edits
  over-routed.

Do not claim: an external user, a calibrated judge, a validated live gate, or a false-failure rate
under 5%.

PENDING, so not usable yet: judge kappa (`tripwire label`, then `collect_evidence.py --mode judge`),
the 30-run canary false-failure rate (`--mode canary --runs 16`), and dollars per task for
`deepseek-v4-pro` (`--mode probe`).
