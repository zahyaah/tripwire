#!/bin/zsh
# Record today's share of the τ²-bench plan. PAID.
#
#     scripts/tau_daily_record.sh --max-spend DOLLARS
#
# Without --max-spend it stops before doing anything. `tripwire run` also refuses to start in
# DeepSeek's peak hours, and this script stops when it does. The cap covers every run together: it is
# checked against runs/tau/run-ledger.json, which keeps the spend of earlier runs.
#
# Works through the queue below in order. Each step is the same resumable command a person would
# run; it stops cleanly at the cap or at peak hours, and a later run continues it. A step
# is done when its run reports "remaining 0". Not scheduled: the launchd job is removed.
# Run it only with the owner's permission. Never runs twice at once.
#
# model_swap is not in the queue yet: it first needs Google's Gemini 3 temperature
# guidance to be checked before it is recorded.

set -u
if [[ $# -ne 2 || "$1" != "--max-spend" || -z "$2" ]]; then
  print -ru2 -- "usage: ${0:t} --max-spend DOLLARS (paid calls; nothing was sent)"
  exit 2
fi
MAX_SPEND="$2"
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

# The lock holds the owner's pid: a killed run must not block every later day.
owner=$(cat "$LOCK/pid" 2>/dev/null)
if [[ -n "$owner" ]] && kill -0 "$owner" 2>/dev/null; then
  log "another recording run (pid $owner) holds $LOCK; exiting"
  exit 0
fi
mkdir -p "$LOCK" && print $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT

caffeinate -i -s -w $$ &  # stay awake until done

RETRIES=3
for step in "${QUEUE[@]}"; do
  config="${step%% *}"
  trials="${step##* }"
  log "step: $config trials $trials"
  for (( attempt = 0; ; attempt++ )); do
    output=$(uv run --group tau tripwire run --config "$config" --trials "$trials" --mode record \
      --max-spend "$MAX_SPEND" 2>&1)
    rc=$?
    print -r -- "$output" >> "$LOG"
    if (( rc != 0 )); then
      log "step failed (exit $rc); stopping"
      exit "$rc"
    fi
    print -r -- "$output" | grep -q "transient errors" || break
    if (( attempt == RETRIES )); then
      log "network still failing after $RETRIES retries; run it again later"
      exit 1
    fi
    log "network errors; retrying in 5 minutes"
    sleep 300
  done
  if print -r -- "$output" | grep -q "remaining 0"; then
    log "step complete: $config trials $trials"
    continue
  fi
  log "stopped early during $config trials $trials; run it again later"
  exit 0
done
log "recording queue complete"
