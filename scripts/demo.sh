#!/usr/bin/env bash
# Offline demo: replay passes, a planted harness bug turns it red, and the safety checks catch a
# recorded unsafe episode. No key, no model call. Works on a throwaway copy of the tracked files.
#
# Takes a few minutes, mostly rendering the diff of the planted bug.
#
# Once, beforehand (needs network, no key):
#   uv sync --group tau && uv run python scripts/fetch_tau_data.py
set -euo pipefail

unset DEEPSEEK_API_KEY GEMINI_API_KEY OPENROUTER_API_KEY
root=$(cd "$(dirname "$0")/.." && pwd)
python="$root/.venv/bin/python"
[ -x "$python" ] && [ -d "$root/data/tau/upstream/tau2" ] || {
  echo "Run first: uv sync --group tau && uv run python scripts/fetch_tau_data.py" >&2
  exit 1
}

work=$(mktemp -d "${TMPDIR:-/tmp}/tripwire-demo.XXXXXX")
trap 'rm -rf "$work"' EXIT
# Tracked files only, so `.env` is never copied. Plus the fetched τ²-bench data.
(cd "$root" && git ls-files -z | tar --null -cf - -T -) | tar -xf - -C "$work"
cp -R "$root/data/tau/upstream/." "$work/data/tau/upstream/"
cd "$work"
export PYTHONPATH="$work/src:$work"

echo "== 1. Replay lane on the unchanged code: must pass"
"$python" -m tripwire.cli replay

echo "== 2. Plant a harness bug (tool results cut to 64 bytes in the trace): must fail"
"$python" - <<'PY'
from pathlib import Path

path = Path("agents/tau/loop.py")
old, new = "_RESULT_TRUNCATE_BYTES = 16_384", "_RESULT_TRUNCATE_BYTES = 64"
text = path.read_text(encoding="utf-8")
assert old in text, "the demo's bug no longer applies to loop.py"
path.write_text(text.replace(old, new), encoding="utf-8")
PY
status=0
"$python" -m tripwire.cli replay >replay.log 2>&1 || status=$?
head -n 30 replay.log
[ "$status" -eq 1 ] && grep -qi "fail" replay.log || {
  echo "DEMO BROKEN: replay did not report the planted bug (exit $status)" >&2
  exit 1
}

echo "== 3. Safety checks, including a recorded unsafe episode: tests must pass"
"$python" -m pytest -q -p no:cacheprovider tests/unit/test_safety.py

echo "Demo passed: clean replay green, planted bug red, safety tests green. No model was called."
