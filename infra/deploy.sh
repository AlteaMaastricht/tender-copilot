#!/bin/bash
# infra/deploy.sh – Deploy or roll back the tender-copilot app on the OVH VPS.
#
# Usage:
#   infra/deploy.sh --domain tenders.02one.work
#   infra/deploy.sh --domain tenders.02one.work --rollback
#
# APD24: SSH alias is 'tender-ovh' (host, user ubuntu, key in Arthur's ~/.ssh/config).
# Rule 2: This script never reads or sources any .env, local or remote.
# Rule 1: No secrets in command lines, output or git.
# Prints: SHA, HTTP status code, and service states only.

set -euo pipefail

SSH_ALIAS="tender-ovh"
DEPLOY_DIR="/srv/tender-copilot"
RELEASES_DIR="$DEPLOY_DIR/releases"
SHARED_DIR="$DEPLOY_DIR/shared"
RELEASES_KEEP=3

DOMAIN=""
ROLLBACK=0

# ---------------------------------------------------------------------------
# Parse arguments
# ---------------------------------------------------------------------------

while [ $# -gt 0 ]; do
    case "$1" in
        --domain)
            if [ -z "${2:-}" ]; then
                echo "ERROR: --domain requires a value." >&2
                echo "Usage: $0 --domain <hostname> [--rollback]" >&2
                exit 1
            fi
            DOMAIN="$2"
            shift 2
            ;;
        --rollback)
            ROLLBACK=1
            shift
            ;;
        *)
            echo "ERROR: Unknown argument '$1'." >&2
            echo "Usage: $0 --domain <hostname> [--rollback]" >&2
            exit 1
            ;;
    esac
done

if [ -z "$DOMAIN" ]; then
    echo "ERROR: --domain is required." >&2
    echo "Usage: $0 --domain <hostname> [--rollback]" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Rollback path
# ---------------------------------------------------------------------------

if [ "$ROLLBACK" -eq 1 ]; then
    echo "--- Rollback mode ---"

    # Get current and previous release SHAs from the VM
    CURRENT_SHA=$(ssh "$SSH_ALIAS" "readlink $RELEASES_DIR/../current 2>/dev/null | xargs basename" 2>/dev/null || true)
    if [ -z "$CURRENT_SHA" ]; then
        echo "ERROR: Cannot determine current release." >&2
        exit 1
    fi

    # Find previous release (the one before current)
    PREV_SHA=$(ssh "$SSH_ALIAS" "ls -1t $RELEASES_DIR | grep -v '$CURRENT_SHA' | head -1" 2>/dev/null || true)
    if [ -z "$PREV_SHA" ]; then
        echo "ERROR: No previous release found." >&2
        exit 1
    fi

    # Compare db/migrations/ file lists
    CURRENT_MIGS=$(ssh "$SSH_ALIAS" "ls $RELEASES_DIR/$CURRENT_SHA/db/migrations/ 2>/dev/null | sort" || true)
    PREV_MIGS=$(ssh "$SSH_ALIAS" "ls $RELEASES_DIR/$PREV_SHA/db/migrations/ 2>/dev/null | sort" || true)

    if [ "$CURRENT_MIGS" != "$PREV_MIGS" ]; then
        echo "ERROR: Migration lists differ between current ($CURRENT_SHA) and previous ($PREV_SHA)." >&2
        echo "Rollback not safe (migrations are forward-only). Fix forward instead." >&2
        exit 1
    fi

    echo "Migration lists match. Rolling back to $PREV_SHA."
    ssh "$SSH_ALIAS" "
        export SNAPSHOT_HOST_DIR=/srv/tender-copilot/shared/snapshot &&
        export EVAL_RESULTS_HOST_DIR=/srv/tender-copilot/shared/eval_results &&
        export EMBED_CACHE_HOST_DIR=/srv/tender-copilot/shared/embeddings &&
        cd $RELEASES_DIR/$PREV_SHA &&
        docker compose up -d &&
        ln -sfn $RELEASES_DIR/$PREV_SHA $DEPLOY_DIR/current
    "
    echo "SHA: $PREV_SHA"
    HTTP_CODE=$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/" || echo "000")
    echo "HTTP: $HTTP_CODE"
    ssh "$SSH_ALIAS" "cd $RELEASES_DIR/$PREV_SHA && docker compose ps --format 'table {{.Name}}\t{{.Status}}'"
    exit 0
fi

# ---------------------------------------------------------------------------
# Deploy path
# ---------------------------------------------------------------------------

# 1. Check for tracked changes
DIRTY=$(git status --porcelain --untracked-files=no 2>/dev/null || true)
if [ -n "$DIRTY" ]; then
    echo "ERROR: There are tracked changes. Commit or stash before deploying." >&2
    echo "$DIRTY" >&2
    exit 1
fi

# 2. Determine the commit SHA
SHA=$(git rev-parse HEAD)
echo "SHA: $SHA"

# 3. Archive the repo and unpack on VM into releases/<sha>
echo "Sending archive to VM..."
git archive HEAD | ssh "$SSH_ALIAS" "
    set -euo pipefail
    mkdir -p $RELEASES_DIR/$SHA
    tar -x -C $RELEASES_DIR/$SHA
    ln -sfn $SHARED_DIR/.env $RELEASES_DIR/$SHA/.env
"

# 4. Build images, bring up services, and symlink current
echo "Building images on VM..."
ssh "$SSH_ALIAS" "
    set -euo pipefail
    export SNAPSHOT_HOST_DIR=/srv/tender-copilot/shared/snapshot
    export EVAL_RESULTS_HOST_DIR=/srv/tender-copilot/shared/eval_results
    export EMBED_CACHE_HOST_DIR=/srv/tender-copilot/shared/embeddings
    cd $RELEASES_DIR/$SHA
    docker compose --profile job build --build-arg GIT_COMMIT=$SHA
    docker compose up -d
    ln -sfn $RELEASES_DIR/$SHA $DEPLOY_DIR/current
"

# 5. Wait for api to be healthy (up to 60 seconds)
echo "Waiting for api to be healthy..."
for i in $(seq 1 30); do
    STATUS=$(ssh "$SSH_ALIAS" "
        cd $RELEASES_DIR/$SHA &&
        docker compose ps --format '{{.Name}} {{.Status}}' 2>/dev/null | grep api || true
    " 2>/dev/null || true)
    if echo "$STATUS" | grep -qi "healthy"; then
        echo "api is healthy"
        break
    fi
    if [ "$i" -eq 30 ]; then
        echo "WARNING: api did not become healthy within 60 seconds." >&2
    fi
    sleep 2
done

# 6. Check DOMAIN returns 401
HTTP_CODE=$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/" || echo "000")
echo "HTTP: $HTTP_CODE"

# 7. Print service states
ssh "$SSH_ALIAS" "cd $RELEASES_DIR/$SHA && docker compose ps --format 'table {{.Name}}\t{{.Status}}'"

# 8. Prune old images to reclaim disk
ssh "$SSH_ALIAS" "docker image prune -f" >/dev/null 2>&1 || true

# 9. Keep only the last RELEASES_KEEP releases
echo "Pruning old releases (keeping last $RELEASES_KEEP)..."
ssh "$SSH_ALIAS" "
    set -euo pipefail
    all_releases=\$(ls -1t $RELEASES_DIR)
    count=0
    for rel in \$all_releases; do
        count=\$((count + 1))
        if [ \$count -gt $RELEASES_KEEP ]; then
            echo \"Removing old release: \$rel\"
            rm -rf \"$RELEASES_DIR/\$rel\"
        fi
    done
"

echo "Deploy complete."
