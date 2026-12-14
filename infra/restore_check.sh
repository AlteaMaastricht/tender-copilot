#!/bin/bash
# infra/restore_check.sh – restore the newest dump and compare row counts (deploy.md V3)
# Usage: restore_check.sh
# Rules: no debug tracing; no reading of .env files.
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/srv/tender-copilot/shared/backups}"
SCRATCH_DB="tender_restore_check"

TABLES=(
    tenders
    documents
    document_pages
    chunks
    assessments
    memos
    approvals
    llm_calls
    contacts
)

# Find the newest dated dump
NEWEST=$(
    find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.sql.gz' \
    | grep -E '/[0-9]{4}-[0-9]{2}-[0-9]{2}\.sql\.gz$' \
    | sort \
    | tail -1
)

if [[ -z "$NEWEST" ]]; then
    echo "ERROR: no backup file found in $BACKUP_DIR" >&2
    exit 1
fi

echo "Restoring $NEWEST into scratch database $SCRATCH_DB ..."

# Create the scratch database (drop first if it exists from a previous failed run)
docker compose exec -T db \
    sh -c "dropdb --if-exists \"$SCRATCH_DB\" && createdb \"$SCRATCH_DB\""

# Restore
gzip -dc "$NEWEST" \
    | docker compose exec -T db \
        sh -c "psql -U \"\$POSTGRES_USER\" \"$SCRATCH_DB\"" > /dev/null

MISMATCH=0

printf "%-20s %10s %10s\n" "table" "live" "restored"
printf "%-20s %10s %10s\n" "-----" "----" "--------"

for TABLE in "${TABLES[@]}"; do
    LIVE=$(
        docker compose exec -T db \
            sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"SELECT COUNT(*) FROM $TABLE\""
    )
    RESTORED=$(
        docker compose exec -T db \
            sh -c "psql -U \"\$POSTGRES_USER\" -d \"$SCRATCH_DB\" -tAc \"SELECT COUNT(*) FROM $TABLE\""
    )
    printf "%-20s %10s %10s\n" "$TABLE" "$LIVE" "$RESTORED"
    if [[ "$LIVE" != "$RESTORED" ]]; then
        MISMATCH=1
    fi
done

# Always drop the scratch database
docker compose exec -T db \
    sh -c "dropdb --if-exists \"$SCRATCH_DB\""

if (( MISMATCH != 0 )); then
    echo "ERROR: row count mismatch between live and restored databases" >&2
    exit 1
fi

echo "Restore check passed."
