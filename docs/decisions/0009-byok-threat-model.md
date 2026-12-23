# ADR-0009: Bring your own key, and what protects it

## Status
Accepted

## Date
2026-12-23

## Context
The live lane needs the user's DeepSeek key in CI, and CI runs code from pull requests.

## Assets and attackers
The key, and the money behind it. Attackers: a stranger opening a fork PR, a compromised
dependency or GitHub Action, and a collaborator with write access.

## Decision

| Threat | Control |
|---|---|
| Fork code reads the key | Trigger is `pull_request`, never `pull_request_target`: GitHub passes forks no secret. The live lane then fails closed |
| Maintainer runs external code with the key | `workflow_dispatch` takes an exact commit, and the job is bound to the `live-canary` environment so reviewers can be required |
| Key printed or stored | Key values and key-shaped strings are redacted from traces, recordings, label files and summaries. The evidence script refuses to archive a file holding the key |
| Another step or action reads the key | The key is set on one step only. Actions are pinned to commit SHAs. Checkout keeps no token |
| Runaway spend | A reservation is made before every paid call; the gateway refuses a paid call with no reservation. Per-PR cap $0.25, 120 s per call, 15 minutes per canary, 30 model calls per episode |

## What this does not stop
- **A collaborator, or approved external code, can read the key or remove the cap.** The cap lives
  in the code under test. It protects against mistakes, not against hostile code. Use a key with a
  small prepaid balance, and rotate it if in doubt.
- A dependency changed in the lockfile runs during `uv sync` on the same runner as the later key
  step. Review lockfile changes; the router flags them.
- Redaction matches known values and shapes. An encoded or split key passes.
- The provider receives the prompts and tool results. The τ²-bench data is synthetic; real customer
  data would need its own review.

## Setup the maintainer must do
1. Settings, Environments, `live-canary`: add required reviewers.
2. Add `DEEPSEEK_API_KEY` as a secret of that environment, not of the repository.
3. Branch protection: require the `gate` check.

Until step 1 is done, the environment has no reviewers and protects nothing.
