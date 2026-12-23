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
| Fork or branch code reads the key | The key is a secret of the `live-canary` environment, which accepts only runs of `main`. A `pull_request` run cannot use it. The trigger is never `pull_request_target`. The live lane fails closed |
| Maintainer runs unreviewed code with the key | `workflow_dispatch` on `main` takes an exact commit, and the environment waits for a required reviewer. Admins cannot skip the wait |
| Key printed or stored | Key values and key-shaped strings are redacted from traces, recordings, label files and summaries. The evidence script refuses to archive a file holding the key |
| Another step or action reads the key | The key is set on one step only. Actions are pinned to commit SHAs. Checkout keeps no token |
| Runaway spend | A reservation is made before every paid call; the gateway refuses a paid call with no reservation. Per-PR cap $0.25, 120 s per call, 15 minutes per canary, 30 model calls per episode |

## What this does not stop
- **A collaborator, or approved pull request code, can read the key or edit the cap.** The approved
  commit's own code runs with the key, and the cap lives in that code. So the account must be
  prepaid with a small balance and no automatic top-up, and the cap must stay small. Rotate the key
  if in doubt.
- **A collaborator can forge the `gate` status.** Anyone with write access can post a commit status,
  and a same-repository pull request can edit the workflow that posts it. The required check stops
  mistakes, not a hostile collaborator.
- A repository admin can merge past the required check (`enforce_admins` is off, so that the
  change that introduces the dispatch path can be merged), and can change these settings.
- A dependency changed in the lockfile runs during `uv sync` on the same runner as the later key
  step. Review lockfile changes; the router flags them.
- Redaction matches known values and shapes. An encoded or split key passes.
- The provider receives the prompts and tool results. The τ²-bench data is synthetic; real customer
  data would need its own review.

## Settings, applied 2026-12-23
- Environment `live-canary`: required reviewer `zahyaah`; deployment branches: `main` only; admins
  cannot bypass; `DEEPSEEK_API_KEY` is its secret. No repository secret holds the key.
- Branch `main`: protected, `gate` status required, no force push, no deletion.

## Running the live lane
`gh workflow run eval.yml --ref main -f sha=<full commit> -f pr=<number>`, then approve the
deployment. The run posts `gate` on that commit. This works only once this workflow is on `main`.
A fork's token cannot post a status, so a fork pull request also needs this step to get `gate`.

## Proven, and not
`scripts/live_probe.py` showed, with the real key on one episode, that each call is reserved on disk
before it is sent and that tokens and dollars are logged. Refusal at the cap and the timeout were
shown without a model call. **The live lane has never run in CI.**
