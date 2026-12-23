# TripWire τ²-bench gate (GitHub Action)

Fails a pull request when an agent gets measurably worse on τ²-bench: a task that always passed in
the baseline drops significantly (Fisher exact test, then a 20-trial re-run to confirm), mean pass^4
falls by more than a bootstrap tolerance, or agent tokens per task rise by more than a set
fraction. A task with mixed baseline results is flaky and is never escalated. When a re-run is
needed the gate fails and prints the `tripwire run` command that records it.

The action compares two metrics reports written by `tripwire metrics`. It never calls a
model and needs no API key: recording happens elsewhere, and this only compares numbers.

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
package because `tripwire.assertions` imports the inbox agent under `agents/`, which the wheel
does not include. Pin a commit SHA rather than a branch so the gate rules cannot change under
you.

Publishing it on the GitHub Marketplace needs the action in its own repository with
`action.yml` at the root; this folder is ready to move as it is, with a step that checks out
`zahyaah/tripwire` at a pinned SHA and points `TRIPWIRE_SOURCE` at it.
