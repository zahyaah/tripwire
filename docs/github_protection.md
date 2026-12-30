# GitHub protection

Verified with `gh api` on 2026-12-23 against `zahyaah/tripwire` (public, user-owned). These are
repository settings, not files, so re-run the commands before trusting this page.

Set `R=repos/zahyaah/tripwire` first.

| Setting | Value | Command |
|---|---|---|
| `live-canary` required reviewer | `zahyaah` | `gh api $R/environments/live-canary` |
| Admins can bypass the environment | no (`can_admins_bypass: false`) | same |
| Reviewer may approve their own run (`prevent_self_review`) | yes; there is one collaborator | same |
| Deployment branches | `main` only | `gh api $R/environments/live-canary/deployment-branch-policies` |
| Environment secrets | `DEEPSEEK_API_KEY` | `gh api $R/environments/live-canary/secrets` |
| Repository Actions and Dependabot secrets | none | `gh api $R/actions/secrets`, `gh api $R/dependabot/secrets` |
| Organisation secrets | not applicable (user account; the endpoint returns 422) | `gh api $R/actions/organization-secrets` |
| Required status on `main` | `gate`, from the GitHub Actions app (id 15368) | `gh api $R/branches/main/protection` |
| Branch must be up to date (`strict`) | no | same |
| Admins enforced | no | same |
| Required pull request reviews | none | same |
| Force push and deletion of `main` | blocked | same |
| Default workflow token | read; cannot approve PRs | `gh api $R/actions/permissions/workflow` |
| Fork PR workflows need approval | all external contributors | `gh api $R/actions/permissions/fork-pr-contributor-approval` |
| Collaborators | `zahyaah` (admin) | `gh api $R/collaborators` |

The fork approval policy was tightened from `first_time_contributors`:

```sh
gh api -X PUT $R/actions/permissions/fork-pr-contributor-approval -f approval_policy=all_external_contributors
```

Fork `pull_request` runs get no secrets and a read-only token, and the environment refuses every ref
except `main`.

Not enabled: GitHub secret scanning and push protection (`gh api $R -q .security_and_analysis`), and
the repository rule that requires SHA-pinned actions (`sha_pinning_required: false`). Turn on the
latter only after `action/action.yml` is pinned.

## Action pins

`.github/workflows/eval.yml` and `action/action.yml` pin every `uses:` to a full commit SHA.

## Secret scan

On 2026-12-23 the working tree (`.env` excluded, never read), all commits in `git log --all` and the
`tar.xz` archives (current and historical) were matched against key shapes (`sk-`, `sk-ant-`,
`AIza`, `gh?_`, `Bearer`). The only hits are the made-up values in `tests/unit/test_guards.py`
(lines 16 and 21), added in commit `64a36a2`. A shape match does not find a key in another format.

On 2026-12-30 every archive in `git rev-list --objects --all` was unpacked into a temporary directory
and each file inside was matched again (`sk-`, `gsk_`, `AIza`, `gh?_`, `github_pat_`, `Bearer`), by
file and line only. **0 hits in 5 archives:**

| Archive | Blob | Where | Files inside | Hits (file:line) |
|---|---|---|---|---|
| `data/tau/evidence/live_probe-20261223162128.tar.xz` | `4e80dea` | current | 18 | none |
| `data/tau/evidence/live_probe-20261223162211.tar.xz` | `819647f` | current | 18 | none |
| `fixtures/tau/canary-eval-2026-12-23.tar.xz` | `c55b679` | current | 10,508 | none |
| `fixtures/tau/recorded-traces-2026-12-23.tar.xz` | `ebcfd06` | current | 220 | none |
| `fixtures/tau/canary-eval-2026-12-23.tar.xz` | `d2a84cb` | history only | 22,132 | none |

## Residual threats

- **The dispatched commit runs with the key.** A maintainer dispatches from `main` with `sha=<PR
  commit>`, and the canary job checks out and runs that commit. An approved PR can read the key,
  send it elsewhere, or raise or remove the `$0.25` cap. Read the whole diff, including dependencies
  and `uv.lock`, before approving.
- **A collaborator with write access** can change workflows or code. The environment keeps the key
  off their branches, but their code can still reach it once merged or approved.
- **The `gate` status can be forged.** Pinning it to the Actions app stops statuses posted with a
  personal token, not ones posted by another workflow. Anyone who can push a branch can add a
  workflow with `statuses: write` that posts `gate=success`. Check that the status links to a
  dispatch run of `eval.yml` on `main`.
- **An admin can bypass branch protection** (`enforce_admins: false`), or change any setting above.
- **The cap is code, not a billing limit.** Its per-PR ledger lives in the Actions cache, which can
  expire. Use a DeepSeek key on a prepaid account with a small balance and no auto top-up, so the
  balance is the hard limit. This balance has not been verified from GitHub. Revoke the key if a
  run looks wrong.

## Merging PR #1

The live lane is started by `workflow_dispatch`, which GitHub only offers once the workflow with that
trigger is on the default branch, and the environment accepts only `main`. So PR #1 cannot earn a
green `gate` through the live lane before it is merged. After reading the diff and confirming that
`checks` and `replay` pass, the owner merges it once with an admin bypass:

```sh
gh pr merge 1 --admin --merge
```

This merges without the live canary having run. Later PRs should not need the bypass.
