#!/bin/sh
# Container entrypoint (deploy.md V1): apply database migrations, then run the command.
# Reads and writes no secrets and prints no environment. A failed migration exits
# non-zero (set -e) and the command never starts. exec so signals reach the main process.
set -eu

python -m db.migrate

exec "$@"
