# TripWire τ²-bench gate (GitHub Action)

Compares two metrics reports written by `tripwire metrics` and fails when the candidate is
significantly worse (stratified permutation test on pass^4 and pass^1, `docs/gate_rules.md`) or uses
more tokens per task than allowed.

**It compares files. It does not run an agent, so it cannot see a prompt, tool or model change
unless someone records that change first.** The two-lane gate in `.github/workflows/eval.yml` is
separate and is not packaged as an action.

## Usage

```yaml
- uses: zahyaah/tripwire/action@<ref>
  with:
    baseline: baselines/tau.json
    candidate: runs/tau/metrics.json
```

| Input | Default | Meaning |
|---|---|---|
| `baseline` | required | Baseline metrics report |
| `candidate` | required | Metrics report to check |
| `baseline-config` | `baseline` | Config in the baseline report |
| `candidate-config` | `baseline` | Config in the candidate report |
| `max-token-rise` | `0.25` | Largest allowed rise in agent tokens per task (fraction) |

Output `passed` is `"true"` or `"false"`. The result is also written to the job summary. The
step fails when the gate fails.

## How it runs

It installs `uv`, then runs `tripwire gate` from this repository's own source tree at the ref
you pin (`uv run --project`), with Python 3.12. It runs from source rather than an installed
package because the agent under `agents/` is not part of the wheel. Pin a commit SHA rather than a branch so the gate rules cannot change under
you.

Publishing it on the GitHub Marketplace needs the action in its own repository with
`action.yml` at the root; this folder is ready to move as it is, with a step that checks out
`zahyaah/tripwire` at a pinned SHA and points `TRIPWIRE_SOURCE` at it.
