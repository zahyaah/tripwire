# The metrics gate as a GitHub Action

**Status: not published.** No separate repository and no Marketplace listing exist. No outside
project uses it.

It compares two `tripwire metrics` JSON reports. It does not run an agent, read a key or call a
model, and it is not the two-lane gate of this repository.

## Use it today, pinned

Pin a full commit SHA, never a branch or a tag, so the rules that judge your change cannot move:

```yaml
permissions:
  contents: read

jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - uses: zahyaah/tripwire/action@0c90de982454a9a836d9094a4b1271138e0adc32
        with:
          baseline: baselines/tau.json
          candidate: runs/tau/metrics.json
```

`0c90de9` is the head of [PR #1](https://github.com/zahyaah/tripwire/pull/1) when this page was
written. After the merge, move to the merge commit. At `0c90de9` the Action's own `setup-uv` step is
pinned to a tag (`v5`), not a SHA; later commits pin it. Inputs and outputs:
[action/README.md](../action/README.md). This snippet has not been run from an outside repository.

The candidate report must be one your job produces or your pull request commits. A committed report
proves only what its author recorded.

## Publishing on the Marketplace

GitHub lists an action only from a public repository with one `action.yml` at its root
([docs](https://docs.github.com/en/actions/how-tos/create-and-publish-actions/publish-in-github-marketplace)).
The layout to copy into that repository:

```
action.yml   from action/marketplace/action.yml (checks out this repository at a pinned SHA)
README.md    from action/README.md, with the `uses:` line changed to the new repository
LICENSE      MIT; this repository declares MIT in pyproject.toml but has no LICENSE file yet
```

Before publishing, the owner has to:

1. Add the `LICENSE` file.
2. Set the pinned `ref` in `action.yml` to the merged commit.
3. Run the action once from a scratch repository, on a passing and on a failing report.
4. Check that the name is free, accept the Marketplace Developer Agreement, enable two-factor
   authentication, then draft a release and tick "Publish this Action".
