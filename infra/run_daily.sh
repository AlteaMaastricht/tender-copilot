#!/bin/bash
# infra/run_daily.sh – run the daily job and backup (deploy.md V3, B10 part 3)
# All output goes through systemd-cat.
# Rules: no debug tracing; no reading of .env files.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Route all output through systemd-cat so it appears in journald.
# Re-exec ourselves under systemd-cat if not already running under it.
if [ "${TENDER_COPILOT_LOGGED:-}" != "1" ]; then
    export TENDER_COPILOT_LOGGED=1
    exec systemd-cat -t tender-copilot "$0" "$@"
fi

LOCK_FILE="${TENDER_COPILOT_LOCK_FILE:-/run/lock/tender-copilot.lock}"

# Acquire an exclusive non-blocking lock.  Exit 4 (like P14) when busy.
(
    flock -n 9 || { echo "Lock held; another run is active" >&2; exit 4; }

    # Run the daily job and capture its exit code (do NOT let set -e kill us here).
    JOB_EXIT=0
    docker compose --profile job run --rm worker || JOB_EXIT=$?

    # Always run the backup afterwards, regardless of job outcome.
    BACKUP_EXIT=0
    "$SCRIPT_DIR/backup.sh" || BACKUP_EXIT=$?

    if [ "$JOB_EXIT" -ne 0 ]; then
        echo "Daily job failed with exit code $JOB_EXIT" >&2
        exit "$JOB_EXIT"
    fi

    if [ "$BACKUP_EXIT" -ne 0 ]; then
        echo "Backup failed with exit code $BACKUP_EXIT" >&2
        exit "$BACKUP_EXIT"
    fi

    exit 0
) 9>"$LOCK_FILE"
