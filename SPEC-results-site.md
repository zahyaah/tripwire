# Spec: `results-site`

Module id `results-site` from `CAPABILITY-MAP.md` (τ²-bench extension). Depends on `report` and
`passk-metrics` (and reads `tau-assertions`, `tau-gate` and `policy-judge` output when present).
Stack, commands, code style, and boundaries are inherited from `SPEC.md`; only module-specific
requirements appear here.

Status: written 2026-12-09; implemented in the same change. It shows real numbers once episodes
are recorded.

## Objective

Let anyone see TripWire's τ²-bench results without running anything: a static site with the
score table, every episode replayable as a conversation, and a README results table with a badge.

What success looks like: `tripwire tau site` writes a folder of plain HTML files that open
offline, from the committed recordings alone, and `tripwire tau site --readme` refreshes the
results table in `README.md`.

## Scope

In scope: an index page, one page per episode, the README table and badge, the CLI command.

Out of scope: hosting (GitHub Pages or similar is the owner's choice), live data, anything that
calls a model.

## Contracts

### Inputs

Read only, all optional except the metrics report:

- `runs/tau/metrics.json` (`MetricsReport`), required.
- Traces under `runs/tau/recorded` and their cassettes in `fixtures/tau/cassettes`, for episode
  pages.
- `runs/tau/assertions.json` (`AssertionReport`), shown on episode pages.
- `baselines/tau.json`, to show the gate result for every config against the baseline.
- `docs/tau-judge-calibration.md` is linked when present; judge verdicts are not shown until a
  dimension is gate-eligible.

### Index page (`index.html`)

- One row per config and agent model: tasks, episodes, pass^1 to pass^4, agent tokens per task,
  p95 agent-call latency, and the gate result against the baseline when one exists.
- A task grid per config: one cell per task with its trials as ✓ and ✗, each linking to that
  episode's page.
- A note on what the numbers mean: τ²-bench reward is ground truth, the simulated user is a local
  model so results are not comparable to the leaderboard, and spend is $0.

### Episode page (`episodes/<run_id>.html`)

The conversation in order (user and agent messages, every tool call with arguments and result),
the reward and outcome, and the episode's tool-call assertion results.

### README

`README.md` holds a results table between `<!-- tau-results:start -->` and
`<!-- tau-results:end -->`, plus a static shields.io badge for the baseline's pass^4. `--readme`
rewrites only that block.

### Output

Static files that open offline, straight from disk: every page is a small HTML shell that embeds
its own data as JSON in `<script id="tripwire-data" type="application/json">` and loads one shared
bundle from `assets/` (`tau-site.js`, a classic script so it runs from `file://`, and
`tau-site.css`, with the theme fonts inlined). Nothing is loaded from the network.

The pages are built with the Astryx design system (`@astryxdesign/core`, theme `neutral`, React
19) in `site-app/`. Python owns the data; the bundle only renders it.

- Every value on a page comes from recorded model output, so the bundle renders it as text, never
  as markup, and the embedded JSON escapes `<`, `>` and `&` so no value can end the script element.
- The built bundle is committed under `src/tripwire/report/static/tau_site/`, so
  `tripwire tau site` and CI need no Node. After any change under `site-app/`, rebuild with
  `npm ci && npm run build` in `site-app/` and commit the result.
- Light and dark theme from the reader's system setting.

## Commands

```
uv run tripwire tau site [--out site/] [--readme]
```

## Project structure

```
src/tripwire/report/tau_site.py                 page data, page shells, README table
src/tripwire/report/templates/tau_page.html.j2  the shell every page shares
src/tripwire/report/static/tau_site/            the built bundle (committed)
site-app/                                       the Astryx pages: IndexPage.tsx, EpisodePage.tsx
  src/types.ts                                  the embedded data's shape; keep in step with tau_site.py
tests/unit/test_tau_site.py
```

## Testing strategy

- Index lists every config with its pass^k numbers and links every episode.
- Episode page shows user, agent and tool turns in order, and the failed assertions.
- Recorded text containing HTML is escaped.
- The gate column appears only with a baseline.
- `--readme` replaces only the marked block and is idempotent.

## Boundaries (in addition to SPEC.md)

- Always: build only from recorded files; escape every recorded value.
- Never: call a model; load anything from the network on page view.

## Success criteria

1. Unit tests pass.
2. With recorded episodes, the site opens offline and every episode link works.
