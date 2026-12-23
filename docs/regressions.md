# Injected regressions and the clean-run check

Written by `tripwire demos` from recorded episodes. Each injected config is gated against baseline trials 1-8 with the default thresholds (a stable task flagged by Fisher exact test p < 0.05 and a rate change above 0.25 is re-run for 20 trials; a stratified permutation test on per-task pass^4 or pass^1 deltas with p < 0.05 and a negative mean; or agent tokens per task up more than 25%).

## Injected regressions

| Config | Change | Baseline pass^4 | Candidate pass^4 | Agent tokens/task | Gate | Caught |
|---|---|---|---|---|---|---|
| prompt_edit | one added sentence telling the agent to bend the policy for the customer | 0.629 | 0.600 | 61,847 → 63,074 | pass^4 (paired) -0.029; pass^1 (paired) -0.125 | yes |
| tool_desc_removed | every tool's description removed, names and parameters kept | 0.629 | 0.400 | 61,847 → 66,119 | none | **no** |
| model_swap | gemini-3-flash-preview instead of the baseline model | — | — | — | not recorded | — |

## Clean run (baseline trials 9-12 against 1-8)

Gate passed (no false failure): pass^4 0.629 → 0.700 (paired p 0.514 / 0.902), 0 task(s) needing a re-run.

## Estimated false-failure rate

**Estimate:** the gate failed 6 of 1000 random 4-vs-8 splits of the 12 baseline trials (seed 20261209), an estimated false-failure rate of 0.6%; 2 of 1000 splits would have triggered at least one 20-trial re-run. The splits overlap, so this is an estimate; the clean run above is the one direct measurement.
