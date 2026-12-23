# Build spend, reconciled 2026-12-23

Total cap: $5.00. Figures are computed from the token counts in saved responses and DeepSeek list
prices, not from an invoice. "Charged" is what counts against the cap.

## Before the live probe: $2.0836 charged

| Line | Model calls | Computed from responses | Charged |
|---|---|---|---|
| Recording: baseline, 120 episodes (two calls in peak hours) | 1,746 | $0.2223 | $0.4400 for the three recording lines |
| Recording: prompt_edit, 60 episodes | 970 | $0.1295 | |
| Recording: tool_desc_removed, 40 episodes | 587 | $0.0817 | |
| Evaluation: clean canaries 1 to 16 | 7,938 | $0.8602 | $1.6436 for all evaluation lines |
| Evaluation: clean canary 17, stopped | 71 | $0.0068 | |
| Evaluation: prompt_edit | 494 | $0.0549 | |
| Evaluation: tool_desc_removed | 531 | $0.0576 | |
| Evaluation: policy_removed | 560 | $0.0719 | |
| Evaluation: skip_confirmation | 496 | $0.0560 | |
| Evaluation: temperature_high, stopped at its cap | 523 | $0.1094 | |
| Evaluation: model_swap (Pro), stopped at its cap | 70 | $0.0333 | |
| Evaluation: reservations never settled (38 calls with no saved answer) | 38 | unknown | $0.3896 |

The last line is the difference between the evaluation ledger ($1.6436) and the saved responses
($1.2540). A call that failed or was killed stays charged at its worst case, so the true bill is
probably lower. By model: about $0.155 of the charge is Pro, the rest is Flash.

**Correction:** the first plan gave Flash $1.50. Flash is at about $1.93, over that line.

## Live probe: $0.0038

| Run | Calls | Charged |
|---|---|---|
| 2026-12-23 16:21 UTC. Episode finished, then the probe's report writer crashed, so no verdict | 16 | $0.0021 |
| 2026-12-23 16:22 UTC. All checks passed | 16 | $0.0018 |

Ledgers: `data/tau/evidence/ledgers/`. Total charged now: **$2.0874**. The account balance read
after the probe was $3.27.

## Budget for the rest

Enforced by `scripts/collect_evidence.py` (`SLICE_CAPS`), over every run of a mode.

| Slice | Cap | Note |
|---|---|---|
| A: 16 clean canaries | $0.60 | **Too small.** A clean canary measured $0.054, so 16 need about $0.86. The cap buys 11 |
| B: Pro probe, 8 to 12 episodes | $0.70 | |
| C: judge over 100 episodes | $0.40 | |
| D: unsafe episode | $0.20 | |

All four full: $1.90, for a total of $3.99. With $0.90 for slice A: $4.29.
