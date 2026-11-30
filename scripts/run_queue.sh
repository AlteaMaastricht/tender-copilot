#!/usr/bin/env bash
# Runs the build queue one entry at a time, each in a fresh Claude Code session.
# Waits out Claude Pro usage limits, pushes after every entry that made commits,
# and stops with a Mac notification at a hard stop or repeated failure.
# Usage (repo root):  caffeinate -dims scripts/run_queue.sh      Stop: Ctrl+C
set -u
cd "$(dirname "$0")/.." || exit 1

QUEUE=docs/BUILD_QUEUE.md
LOG=data/run_queue.log
LOCKDIR=.claude/run_queue.lockdir
WAIT_LIMIT=3600*5      # after a usage limit: wait 60 min, then try again
WAIT_SKIP=1800       # when every todo entry is waiting for a "Not before" time
WAIT_ERROR=300
MAX_ERRORS=3
MAX_IDLE=3
PROMPT='Run the build workflow defined in .claude/commands/build.md with the argument "one": run exactly one queue entry, then stop.'

notify() {
  echo "$(date '+%F %T') $1" | tee -a "$LOG"
  osascript -e "display notification \"$1\" with title \"Tender Copilot build\"" 2>/dev/null || true
}

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  echo "Another run_queue.sh is running ($LOCKDIR exists). Remove it only if none is." >&2
  exit 1
fi
trap 'rmdir "$LOCKDIR" 2>/dev/null' EXIT

errors=0; idle=0
while grep -qE '^## [0-9]+[a-z]?\..*— todo' "$QUEUE"; do
  before=$(git rev-parse HEAD)
  rm -f .claude/build.lock
  echo "$(date '+%F %T') starting one entry" >> "$LOG"

  out=$(claude -p "$PROMPT" --model sonnet --permission-mode acceptEdits 2>&1)
  code=$?
  printf '%s\n' "$out" >> "$LOG"

  if printf '%s' "$out" | grep -qiE 'usage limit|limit reached|rate limit|resets at|try again later'; then
    notify "Claude Pro limit reached; waiting $((WAIT_LIMIT / 60)) min"
    sleep "$WAIT_LIMIT"; continue
  fi
  if printf '%s' "$out" | grep -q 'HARD STOP'; then
    git push -q origin main 2>>"$LOG" || true
    notify "Hard stop: Arthur is needed. See $LOG"
    exit 0
  fi
  if printf '%s' "$out" | grep -q 'WAITING:'; then
    notify "All remaining entries wait for a later time; sleeping $((WAIT_SKIP / 60)) min"
    sleep "$WAIT_SKIP"; continue
  fi
  if [ "$code" -ne 0 ]; then
    errors=$((errors + 1))
    [ "$errors" -ge "$MAX_ERRORS" ] && { notify "Stopped after $MAX_ERRORS errors in a row. See $LOG"; exit 1; }
    sleep "$WAIT_ERROR"; continue
  fi
  errors=0

  if [ "$(git rev-parse HEAD)" = "$before" ]; then
    idle=$((idle + 1))
    [ "$idle" -ge "$MAX_IDLE" ] && { notify "No new commit in $MAX_IDLE runs; stopping. See $LOG"; exit 1; }
  else
    idle=0
    git push -q origin main 2>>"$LOG" && echo "$(date '+%F %T') pushed" >> "$LOG" || notify "Push failed; the loop continues. See $LOG"
  fi
done

notify "Queue finished: no entries left marked todo"
