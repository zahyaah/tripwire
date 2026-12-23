# ADR-0006: Paired sign-flip test for the aggregate gate check

## Status
Accepted; the sign-flip test is superseded by ADR-0007 (its null is invalid for skewed
deltas). Removing the independent tolerance stands.

## Date
2026-12-23

## Context
The aggregate check failed a candidate when mean pass^4 fell below the baseline's by more than
`max(0.05, 2 x sigma)`, sigma from bootstrapping the baseline alone. With ten tasks and an
8-trial baseline that tolerance was 0.300. The injected `tool_desc_removed` regression dropped
pass^4 by 0.229 and passed; `prompt_edit` dropped it by 0.029. The tolerance treats baseline and
candidate as independent samples, although they cover the same ten tasks, so task difficulty
inflates sigma and cancels nowhere.

## Decision
Replace the independent tolerance with an exact paired sign-flip permutation test over per-task
deltas (candidate minus baseline, re-run trials pooled): primary on pass^4, secondary on pass^1,
each at two-sided p < 0.05 with a negative mean. Remove the old tolerance rather than keep it as
a second guard. Constants and limits are in `docs/gate_rules.md`.

## Alternatives Considered

### Keep the tolerance and add the paired test
- Pros: nothing that failed before stops failing.
- Cons: the tolerance never failed a run the paired test would pass; a union only adds false
  failures and keeps the sigma code, 20 lines and three report fields.
- Rejected.

### Wilcoxon signed-rank or a t-test on the deltas
- Pros: familiar names.
- Cons: ten tasks with mostly zero, bounded deltas break the normal approximation and tie
  handling; the exact sign-flip test needs no assumption beyond exchangeable signs under the null.
- Rejected.

### Bonferroni alpha of 0.025 for the two tests
- Pros: controls the family-wise rate by construction.
- Cons: not what was specified, and the two tests are strongly correlated so it over-corrects.
  The measured false-failure rate on baseline splits is the check instead.
- Not adopted now; the documented fallback if that measurement exceeds 0.05.

## Consequences
- Power is bounded by the number of tasks whose result changed: p < 0.05 needs six non-zero
  deltas of one sign. A suite of mostly stable tasks may still not catch a mild regression; the
  honest remedy is more tasks or more candidate trials, not a looser threshold.
- The report drops `tolerance`, `sigma` and `margin` and gains the two paired tests with their
  per-task deltas.
