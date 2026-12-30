## What changes, and why

## How it was checked
- [ ] `uv run ruff check . && uv run mypy && uv run pytest -q`
- [ ] `uv run tripwire replay`
- [ ] `uv run tripwire route --verify`

## Does it touch any of these?
- [ ] Prompts, tool schemas, model IDs or sampling parameters (needs the live lane; a maintainer runs it)
- [ ] The gate itself: `.github/`, `router.py`, `cost/`, `safety/`, `baselines/`
- [ ] `uv.lock` or other dependencies

## Numbers
Any number added to docs names the script or committed file it comes from, or says PENDING.

Do not attach API keys, `.env` files or raw logs from a real customer.
