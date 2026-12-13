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

# The lock holds the owner's pid: a killed run must not block every later day.
owner=$(cat "$LOCK/pid" 2>/dev/null)
if [[ -n "$owner" ]] && kill -0 "$owner" 2>/dev/null; then
  log "another recording run (pid $owner) holds $LOCK; exiting"
  exit 0
fi
mkdir -p "$LOCK" && print $$ > "$LOCK/pid"
trap 'rm -rf "$LOCK"' EXIT

# launchd may run this during a short background wake: stay awake until done, then wait for the
# network, which comes up after the wake.
caffeinate -i -s -w $$ &
online() { curl -sf --max-time 10 https://openrouter.ai/api/v1/models >/dev/null; }
for _ in {1..60}; do
  online && break
  sleep 10
done
if ! online; then
  log "no network after 10 minutes; nothing recorded"
  exit 1
fi

# Ollama's default context is 4096 tokens. A long conversation overflows it, the request fails with
# HTTP 400, and the episode would be scored as an agent failure. The server reads this at start;
# it is lost on reboot, so set it every run.
USER_MODEL="qwen3:4b-instruct"   # [user].model in data/tau/configs.toml
USER_CONTEXT=8192
# `open` hands the app this shell's environment, so export it too, not only setenv.
export OLLAMA_CONTEXT_LENGTH="$USER_CONTEXT"
launchctl setenv OLLAMA_CONTEXT_LENGTH "$USER_CONTEXT"

answers() { curl -sf http://localhost:11434/api/version >/dev/null; }

start_ollama() {
  open -a Ollama
  for _ in {1..30}; do
    sleep 2
    answers && return 0
  done
  return 1
}

# A server that was already running keeps its old context: load the model and check.
context_ok() {
  curl -sf http://localhost:11434/api/generate -d "{\"model\":\"$USER_MODEL\"}" >/dev/null
  curl -sf http://localhost:11434/api/ps | grep -q "\"context_length\":$USER_CONTEXT"
}

# The simulated user runs on Ollama; start the app if its endpoint is not answering.
if ! answers; then
  log "Ollama not answering; starting it"
  if ! start_ollama; then
    log "Ollama did not start; nothing recorded"
    exit 1
  fi
fi

# Started at login, before this script set the context: restart it once.
if ! context_ok; then
  log "Ollama context is not $USER_CONTEXT; restarting Ollama"
  pkill -x Ollama
  pkill -x ollama
  sleep 5
  if ! start_ollama || ! context_ok; then
    log "Ollama context is still not $USER_CONTEXT; nothing recorded"
    exit 1
  fi
fi

RETRIES=3
for step in "${QUEUE[@]}"; do
  config="${step%% *}"
  trials="${step##* }"
  log "step: $config trials $trials"
  for (( attempt = 0; ; attempt++ )); do
    output=$(uv run --group tau tripwire run --config "$config" --trials "$trials" --mode record 2>&1)
    rc=$?
    print -r -- "$output" >> "$LOG"
    if (( rc != 0 )); then
      log "step failed (exit $rc); stopping for today"
      exit "$rc"
    fi
    print -r -- "$output" | grep -q "transient errors" || break
    if (( attempt == RETRIES )); then
      log "network still failing after $RETRIES retries; continuing tomorrow"
      exit 1
    fi
    log "network errors; retrying in 5 minutes"
    sleep 300
  done
  if print -r -- "$output" | grep -q "remaining 0"; then
    log "step complete: $config trials $trials"
    continue
  fi
  log "daily quota reached during $config trials $trials; continuing tomorrow"
  exit 0
done
log "recording queue complete"
