# ADR-0009: Bring your own key, and what protects it

## Status
Accepted

## Date
2026-12-23

## Context
The live lane needs the user's DeepSeek key in CI, and CI runs code from pull requests.

## Assets and attackers
The key, the money behind it, and the meaning of a green `gate`. Attackers: a stranger opening a
fork pull request, a compromised dependency or GitHub Action, and a collaborator with write access.

## Decision

| Threat | Control |
|---|---|
| A `pull_request` run reads the key | The key is a secret of the `live-canary` environment, which accepts only runs of `main`. The trigger is never `pull_request_target`. No repository secret holds the key |
| The key is used without a decision | `workflow_dispatch` on `main`, then an approval of the environment. Admins cannot skip the approval. This is a pause for reading the diff, not a second person: the sole reviewer may approve their own run |
| Key printed or stored | Key values and key-shaped strings are redacted from traces, recordings and summaries. The evidence script refuses to archive a file holding the key |
| Another step or action reads the key | The key is set on one step only. Actions in `eval.yml` are pinned to commit SHAs. Checkout keeps no token |
| Runaway spend | A reservation is made before every paid call; the gateway refuses a paid call with no reservation. $0.25 per canary run, carried across runs of a pull request by a ledger in the Actions cache. 120 s per call, 15 minutes per canary, 30 model calls per episode |

After a statistical failure the canary also runs the base commit's code with the key (ADR-0012). That
code is already merged on `main`.

## Environment secrets are not enough alone
The controls above decide **when** code gets the key, not what that code does with it. Two more
things are required, and neither can be checked from the repository:

1. **A prepaid account with a small balance and no automatic top-up.** The balance is the only spend
   limit that approved code cannot edit.
2. **A reviewer who reads the whole diff before approving**, including `.github/`, `uv.lock` and any
   added data file.

## What this does not stop

**Green `gate` without the live lane**
- **A pull request can report its own `gate`.** A `pull_request` run uses the workflow file of the
  pull request. Branch protection accepts `gate` from the GitHub Actions app, and a job named `gate`
  produces a check of that name from that app, so a fork needs no write token to add one. Workflows
  from all external contributors wait for approval; that approval is the control. A
  collaborator can also post the status from a new workflow with `statuses: write`. Not tested
  here. Before merging, open the `gate` link and check that it is a dispatch run of `eval.yml` on
  `main`, or that the diff touches no workflow and no router file.
- The router runs from the pull request's own code, so a change to it can mark itself as not needing
  the live lane. The router flags its own files for review; a person has to act on the flag.
- A repository admin can merge past the required check (`enforce_admins` is off) and can change
  every setting below. `strict` is off, so `gate` may predate the current `main`.
- A push to `main` posts a passing `gate` without running the live lane.

**The key and the cap, on an approved commit**
- **The approved commit's own code runs with the key, and the cap lives in that code.** It can send
  the key elsewhere, write it encoded into the uploaded `canary` artifact (the repository is public,
  so signed-in users can download it), or raise the cap. Rotate the key if in doubt.
- The dispatch input `sha` is not checked to be a full commit hash of pull request `pr`. A branch
  name can move between the approval and the checkout, and a wrong `pr` starts a fresh ledger.
  Pass the 40-character hash you read.
- The per-PR ledger is best effort. The Actions cache drops it after 7 days without use or when
  full. A `ledger.json` committed in the pull request is deleted before the cache is read, and a
  ledger with a negative or missing figure stops the run.
- The `checks`, `route` and `replay` jobs of a dispatch run execute the dispatched commit **before**
  the environment approval, in a run of `main`. They get no key, but they can write caches that
  later runs of `main` restore, including the uv cache and the spend ledger. So read the diff before
  dispatching, not only before approving.
- A dependency changed in the lockfile runs during `uv sync` on the same runner as the later key
  step.
- Redaction matches known values and shapes. An encoded or split key passes.

**Outside CI**
- The provider receives the prompts and tool results. The τ²-bench data is synthetic; real customer
  data would need its own review.

## Settings, read with `gh api` on 2026-12-23
- Environment `live-canary`: required reviewer `zahyaah` (self-review allowed); deployment branches:
  `main` only; admins cannot bypass; its one secret is `DEEPSEEK_API_KEY`. No repository secrets.
- Branch `main`: `gate` required from the GitHub Actions app; no force push, no deletion; admins not
  enforced; not strict; no required reviews.
- Workflows from fork pull requests: approval required for all external contributors.

The full list, with the commands, is in [GitHub protection](../github_protection.md).

## Running the live lane
`gh workflow run eval.yml --ref main -f sha=<full commit> -f pr=<number>`, then approve the
deployment. The run posts `gate` on that commit. This works only once this workflow is on `main`.
A fork's token cannot post a status, so a fork pull request also needs this step.

## Proven, and not
`scripts/live_probe.py` showed, with the real key on one episode, that each call is reserved on disk
before it is sent and that tokens and dollars are logged. Refusal at the cap and the timeout were
shown without a model call. **The live lane first ran in CI on
2026-12-30** ([run](https://github.com/zahyaah/tripwire/actions/runs/52687356176)): it waited for the
environment approval, stayed under its cap, masked the key in the log, and posted `gate`.
