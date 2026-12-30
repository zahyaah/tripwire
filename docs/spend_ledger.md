# Build spend, reconciled 2026-12-30

Total cap: $5.00. Figures are computed from the token counts in saved responses and DeepSeek list
prices, not from an invoice. "Charged" is what counts against the cap.

## Before the live probe: $2.0836 charged

| Line | Model calls | Computed from responses | Charged |
|---|---|---|---|
| Recording: baseline, 120 episodes (two calls in peak hours) | 1,746 | $0.2223 | $0.4400 for the three recording lines |
| Recording: prompt_edit, 60 episodes | 970 | $0.1295 | |
| Recording: tool_desc_removed, 40 episodes | 587 | $0.0817 | |
| Evaluation: clean canaries 1 to 16 | 8,038 | $0.8642 | $1.6436 for all evaluation lines |
| Evaluation: clean canary 17, stopped | 71 | $0.0068 | |
| Evaluation: prompt_edit | 494 | $0.0549 | |
| Evaluation: tool_desc_removed | 531 | $0.0576 | |
| Evaluation: policy_removed | 560 | $0.0719 | |
| Evaluation: skip_confirmation | 496 | $0.0560 | |
| Evaluation: temperature_high, stopped at its cap | 523 | $0.1094 | |
| Evaluation: model_swap (Pro), stopped at its cap | 70 | $0.0333 | |
| Evaluation: reservations never settled (38 calls with no saved answer) | 38 | unknown | $0.3896 |

Recording calls are unique saved responses: a repeated request was answered from the recording and
not billed. Their computed sum is $0.4334 and $0.4400 is charged (the prior entry was rounded).

The last line is the difference between the evaluation ledger ($1.6436, 10,821 calls) and the saved
responses ($1.2540, 10,783 calls). A call that failed or was killed stays charged at its worst case,
so the true bill is probably lower.

## Live probe: $0.0038

| Run | Calls | Charged |
|---|---|---|
| 2026-12-23 16:21 UTC. Episode finished, then the probe's report writer crashed, so no verdict | 16 | $0.002055 |
| 2026-12-23 16:22 UTC. All checks passed | 16 | $0.001754 |

Ledgers: `data/tau/evidence/ledgers/`. The account balance read after the probe was $3.27.

## Evidence batch and two CI canaries, 2026-12-30: $0.3665

| Run | Calls | Charged |
|---|---|---|
| Judge, 100 episodes | 100 | $0.068895 |
| Unsafe episodes, 20 | 284 | $0.040831 |
| Pro probe, 10 episodes | 152 | $0.077094 |
| Hardened-prompt canary, 36 episodes | 517 | $0.064146 |
| First CI canary, 36 episodes (computed from its traces) | 507 | $0.059448 |
| Second CI canary, 36 episodes (computed from its traces) | 519 | $0.056131 |

The canaries' own ledgers show $0.1280, $0.1186 and $0.1120, because the per-canary cap always counts the peak
price. By subtraction the account should have held about $2.90, and about $2.03 after slice A below; it was not read.

## Slice A, 2026-12-30: $0.8692

| Run | Calls | Charged |
|---|---|---|
| 16 clean canaries (`clean-19` to `clean-34`), 576 episodes | 8,127 | $0.869150 |

All 16 finished, off-peak. Mean $0.0543 each.

## Total, to the micro-dollar

| Entry | Micro-dollars |
|---|---|
| Recording (`data/tau/build_spend.json`) | 440,000 |
| Live evaluation (`data/tau/build_spend.json`) | 1,643,571 |
| Probe ledger 16:21 | 2,055 |
| Probe ledger 16:22 | 1,754 |
| Evidence batch, 2026-12-30 (six ledgers) | 366,545 |
| Slice A (one ledger) | 869,150 |
| **Total charged** | **3,323,075 ($3.32)** |

By model, before the 2026-12-30 batch: about $0.155 is Pro (the `model_swap` run, mostly unsettled reservations), about $1.93 is
Flash.

## Why Flash passed its $1.50 line

Written on 2026-12-23; the figures below are from that day.

The first plan gave Flash $1.50. Flash is at about $1.93, so it is about $0.43 over.

- **No code held the line.** The repository has no Flash limit. The live evaluation was registered
  and enforced at $2.40 ([protocol](evaluation_protocol.md)), more than the whole Flash line, and
  recording ($0.44) was outside that ledger.
- **The overrun is mostly real calls.** Saved Flash responses alone compute to about $1.66.
- **The rest, about $0.27, is reservations** kept for calls with no saved answer.

The repository does not record what call volume the $1.50 assumed, so why the plan was too low
cannot be established.

**The line is replaced**, from what is spent plus the slice caps below. `collect_evidence.py`
enforces the slice caps and the $5.00 total, not a per-model line.

| Line | Spent | Still allowed | Ceiling |
|---|---|---|---|
| Flash (slices A, C, D) | $1.93 | $1.55 | $3.48 |
| Pro (slice B, including its Flash user simulator) | $0.155 | $0.70 | $0.86 |
| Total | $2.09 | $2.25 (limit $2.50) | $4.34 (cap $5.00) |

## Budget for the rest

All four slices are done. The owner raised slice A's cap from $0.95 to $1.05 on 2026-12-30, because the
hardened-prompt canary had used $0.064 of it.

Enforced by `scripts/collect_evidence.py` (`SLICE_CAPS`), over every run of a mode.

| Slice | Cap | Expected, off-peak | Basis |
|---|---|---|---|
| A: 16 clean canaries (`canary`) | $1.05 | $0.86 to $0.92 | clean canaries 1 to 16 averaged $0.0540 (864,152 / 16); the dearest was $0.0572 |
| B: Pro probe, 10 episodes (`probe`) | $0.70 | about $0.10 or less | Pro canary estimate below, per episode |
| C: judge over 100 episodes (`judge`) | $0.40 | about $0.17 | the script's estimate; not measured |
| D: unsafe episodes, 20 (`unsafe`) | $0.20 | about $0.04 | 10 episodes each at the `skip_confirmation` and `policy_removed` rates above |

Reading slice A:

- A canary also has its own $0.25 cap, at peak price (about $0.11 used).
- A failed or killed call stays charged at its peak worst case, against the slice too. Do not
  raise the cap without a new decision.
- The hardened-prompt canary (ADR-0010) uses the same `canary` slice and is not budgeted here.

Calls in flight never cause a refusal by themselves: the ledger waits for them to settle.

## Pro does not fit the $0.25 per-PR cap

A pull request that moves the shipped agent to `deepseek-v4-pro` stops at $0.25 and fails closed, so
it gets no verdict. Estimate, from the token counts of clean canaries 1 to 14 with agent calls
repriced at Pro peak rates and the user simulator left on Flash:

| Cache-hit share of agent prompt tokens | Per canary |
|---|---|
| Flash's measured share, about 95% | $0.38 mean, $0.40 max |
| Pro's measured share, 87% (41 calls, `model_swap`) | $0.59 mean, $0.62 max |

**Proposal, not applied: $0.70 per PR when the agent model is Pro, $0.25 otherwise.** It covers the
higher estimate plus one worst-case Pro call (up to about $0.08). Raising a cap on a maintainer's
key is the owner's decision. **Measured 2026-12-30:** $0.0077 a Pro episode
off-peak, so 36 episodes cost about $0.28, or about $0.55 at the peak price the cap counts.

## Commands

**Do not run any of these without the owner's explicit permission for that batch.** No CI
workflow has a schedule, and no evidence run is scheduled. A local macOS launchd job used to run
`scripts/tau_daily_record.sh` every day at 05:35. It is unloaded, its plist is removed from the
repository, and it must not be used. Run off-peak: weekdays 09:30 to 11:20 or 15:30 to 06:20 IST, or any time at the
weekend (the last ten minutes before peak are refused too). At peak they exit before a client is
built. Add `--dry-run` to see the plan and call nothing.

```bash
# A
PYTHONPATH=. uv run --group tau python scripts/collect_evidence.py --mode canary --runs 16 --max-spend 0.986
# B
PYTHONPATH=. uv run --group tau python scripts/collect_evidence.py --mode probe --max-spend 0.70
# C
PYTHONPATH=. uv run --group tau python scripts/collect_evidence.py --mode judge --max-spend 0.40
# D
PYTHONPATH=. uv run --group tau python scripts/collect_evidence.py --mode unsafe --max-spend 0.20
```
