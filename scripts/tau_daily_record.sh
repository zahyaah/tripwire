#!/bin/zsh
# Record today's share of the τ²-bench plan (SPEC-tau-adapter.md § Recording plan).
#
# Works through the queue below in order. Each step is the same resumable command a person would
# run; it stops cleanly at the free tier's daily quota, and the next day's run continues it. A step
# is done when its run reports "remaining 0". Safe to run by hand, from cron, or from the launchd
# job in scripts/launchd/. Never runs twice at once.
#
# model_swap is not in the queue yet: SPEC-tau-adapter.md asks for Google's Gemini 3 temperature
# guidance to be checked before it is recorded.

set -u
REPO="${0:A:h:h}"
cd "$REPO" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

QUEUE=(
  "baseline 1-4"
  "prompt_edit 1-4"
  "tool_desc_removed 1-4"
  "baseline 5-8"
)

LOG_DIR="runs/tau/logs"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/$(date +%Y-%m-%d).log"
LOCK="runs/tau/record.lock"

log() { print -r -- "$(date '+%H:%M:%S') $*" | tee -a "$LOG"; }

if ! mkdir "$LOCK" 2>/dev/null; then
  log "another recording run holds $LOCK; exiting"
  exit 0
fi
trap 'rmdir "$LOCK"' EXIT

# The simulated user runs on Ollama; start the app if its endpoint is not answering.
if ! curl -sf http://localhost:11434/api/version >/dev/null; then
  log "Ollama not answering; starting it"
  open -a Ollama
  for _ in {1..30}; do
    sleep 2
    curl -sf http://localhost:11434/api/version >/dev/null && break
  done
  if ! curl -sf http://localhost:11434/api/version >/dev/null; then
    log "Ollama did not start; nothing recorded"
    exit 1
  fi
fi

for step in "${QUEUE[@]}"; do
  config="${step%% *}"
  trials="${step##* }"
  log "step: $config trials $trials"
  output=$(uv run --group tau tripwire tau run --config "$config" --trials "$trials" --mode record 2>&1)
  rc=$?
  print -r -- "$output" >> "$LOG"
  if (( rc != 0 )); then
    log "step failed (exit $rc); stopping for today"
    exit "$rc"
  fi
  if print -r -- "$output" | grep -q "remaining 0"; then
    log "step complete: $config trials $trials"
    continue
  fi
  log "daily quota reached during $config trials $trials; continuing tomorrow"
  exit 0
done
log "recording queue complete"
