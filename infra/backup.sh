#!/bin/bash
# infra/backup.sh – nightly pg_dump backup (deploy.md V3, B10 part 3)
# Usage: backup.sh
# Rules: no debug tracing; no reading of .env files.
set -euo pipefail
umask 077

BACKUP_DIR="${BACKUP_DIR:-/srv/tender-copilot/shared/backups}"
BACKUP_KEEP="${BACKUP_KEEP:-14}"

mkdir -p "$BACKUP_DIR"

DATE=$(date +%Y-%m-%d)
TMP="${BACKUP_DIR}/${DATE}.sql.gz.tmp"
DEST="${BACKUP_DIR}/${DATE}.sql.gz"

# Clean up any leftover tmp from a previous failed run
rm -f "$TMP"

# pg_dump uses the POSTGRES_USER and POSTGRES_DB from the container's environment.
# They are never passed on this script's command line.
if ! docker compose exec -T db \
        sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' \
        | gzip > "$TMP"; then
    rm -f "$TMP"
    echo "ERROR: pg_dump or gzip failed; no backup written" >&2
    exit 1
fi

# Verify the compressed file is a valid gzip archive
if ! gzip -t "$TMP" 2>/dev/null; then
    rm -f "$TMP"
    echo "ERROR: gzip integrity check failed" >&2
    exit 1
fi

# Verify the dump ends with the expected completion marker
LAST_LINE=$(gzip -dc "$TMP" | tail -1)
if [ "$LAST_LINE" != "-- PostgreSQL database dump complete" ]; then
    rm -f "$TMP"
    echo "ERROR: dump does not end with '-- PostgreSQL database dump complete'" >&2
    exit 1
fi

mv "$TMP" "$DEST"

# Rotate: keep only the BACKUP_KEEP newest files whose names match YYYY-MM-DD.sql.gz
# Use a plain while-read loop (compatible with bash 3 on macOS).
ALL_DUMPS=$(
    find "$BACKUP_DIR" -maxdepth 1 -type f -name '*.sql.gz' \
    | grep -E '/[0-9]{4}-[0-9]{2}-[0-9]{2}\.sql\.gz$' \
    | sort
)

TOTAL=$(echo "$ALL_DUMPS" | grep -c . || true)
DELETE_COUNT=$(( TOTAL - BACKUP_KEEP ))

if [ "$DELETE_COUNT" -gt 0 ]; then
    echo "$ALL_DUMPS" | head -n "$DELETE_COUNT" | while IFS= read -r f; do
        rm -f "$f"
    done
fi

KEPT=$(( TOTAL < BACKUP_KEEP ? TOTAL : BACKUP_KEEP ))
SIZE=$(du -sh "$DEST" | cut -f1)
echo "Backup written: $DEST ($SIZE); files kept: $KEPT"
