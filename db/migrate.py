"""Migration runner for Tender Copilot.

Applies numbered SQL files from `db/migrations/NNNN_name.sql` in order, records each in
`schema_migrations` with its SHA-256, and uses a Postgres advisory lock so two containers cannot
migrate at once.

Usage:
    python -m db.migrate           # apply all pending migrations
    python -m db.migrate --dry-run # list pending migrations without applying
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

import sqlalchemy as sa

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")

# A fixed advisory lock key for migrations.  hashtext('tender-copilot-migrate') would be ideal
# but requires a DB round-trip; we use a stable constant from a manual hash instead.
_ADVISORY_LOCK_KEY = 7_461_823_409  # arbitrary constant, stable across all containers


def _sha256(path: Path) -> str:
    """Return the hex SHA-256 of a file."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _validate_names(paths: list[Path]) -> None:
    """Raise ValueError for the first filename that does not match _NAME."""
    for path in paths:
        if not _NAME.match(path.name):
            raise ValueError(
                f"Migration filename does not match the required pattern "
                f"NNNN_<lowercase_name>.sql: {path.name}"
            )


def pending(conn: sa.engine.Connection) -> list[Path]:
    """Return migration files not yet recorded in schema_migrations, in numeric order.

    Raises ValueError if any filename in MIGRATIONS_DIR does not match _NAME.
    """
    all_paths = sorted(MIGRATIONS_DIR.glob("*.sql"), key=lambda p: p.name)
    _validate_names(all_paths)

    rows = conn.execute(sa.text("SELECT name FROM schema_migrations")).scalars().all()
    applied: set[str] = set(rows)
    return [p for p in all_paths if p.name not in applied]


def apply(engine: sa.engine.Engine) -> list[str]:
    """Apply all pending migrations; return a list of applied migration names.

    Each migration runs in its own transaction with a row inserted into
    schema_migrations.  The whole run is protected by a Postgres advisory lock.

    Raises:
        ValueError: a filename does not match _NAME (checked before any migration runs).
        RuntimeError: a recorded migration's file hash no longer matches the stored hash.
        Exception: any error raised by the SQL itself (the transaction is rolled back).
    """
    # Pre-flight: validate all filenames before acquiring the lock or touching the DB.
    all_paths = sorted(MIGRATIONS_DIR.glob("*.sql"), key=lambda p: p.name)
    _validate_names(all_paths)

    applied_names: list[str] = []

    with engine.connect() as lock_conn:
        # Acquire a session-level advisory lock.  It is released automatically when the
        # connection is closed, so a crashed process does not leave it held.
        lock_conn.execute(
            sa.text("SELECT pg_advisory_lock(:key)"),
            {"key": _ADVISORY_LOCK_KEY},
        )
        try:
            # Bootstrap: ensure schema_migrations exists before reading from it.
            # This is safe here because the advisory lock is already held.
            with engine.begin() as bootstrap_conn:
                bootstrap_conn.execute(
                    sa.text(
                        """
                        CREATE TABLE IF NOT EXISTS schema_migrations (
                            name       text        PRIMARY KEY,
                            sha256     char(64)    NOT NULL,
                            applied_at timestamptz NOT NULL DEFAULT now()
                        )
                        """
                    )
                )

            # Find recorded migrations and check for hash tampering.
            recorded: dict[str, str] = {}
            with engine.connect() as check_conn:
                rows = check_conn.execute(
                    sa.text("SELECT name, sha256 FROM schema_migrations")
                ).all()
                for name, stored_hash in rows:
                    recorded[name] = stored_hash

            for path in all_paths:
                current_hash = _sha256(path)
                if path.name in recorded:
                    if recorded[path.name] != current_hash:
                        raise RuntimeError(
                            f"Migration file {path.name} has been modified after it was applied "
                            f"(hash mismatch). Never edit a migration that has already run."
                        )
                    # Already applied and hash matches; skip.
                    continue

                # Apply this migration in its own transaction.
                with engine.begin() as txn:
                    sql_text = path.read_text(encoding="utf-8")
                    txn.execute(sa.text(sql_text))
                    txn.execute(
                        sa.text(
                            "INSERT INTO schema_migrations (name, sha256) VALUES (:name, :sha256)"
                        ),
                        {"name": path.name, "sha256": current_hash},
                    )
                applied_names.append(path.name)
        finally:
            # Release the lock explicitly before the connection closes.
            lock_conn.execute(
                sa.text("SELECT pg_advisory_unlock(:key)"),
                {"key": _ADVISORY_LOCK_KEY},
            )

    return applied_names


def main(argv: list[str] | None = None) -> int:
    """Entry point for `python -m db.migrate`.

    Reads DATABASE_URL from the environment (via db.engine.database_url), applies all pending
    migrations, and prints one line per applied file.

    Returns 0 on success, 1 on error.
    """
    import argparse

    from db.engine import database_url, make_engine

    parser = argparse.ArgumentParser(description="Apply pending database migrations.")
    parser.add_argument("--dry-run", action="store_true", help="List pending files without running")
    args = parser.parse_args(argv)

    try:
        url = database_url()
    except RuntimeError as exc:
        print(f"migrate: {exc}", file=sys.stderr)
        return 1

    engine = make_engine(url)
    try:
        if args.dry_run:
            with engine.connect() as conn:
                files = pending(conn)
            if not files:
                print("migrate: no pending migrations")
            else:
                for path in files:
                    print(f"pending: {path.name}")
        else:
            names = apply(engine)
            if not names:
                print("migrate: no pending migrations")
            else:
                for name in names:
                    print(f"applied: {name}")
    except (ValueError, RuntimeError) as exc:
        print(f"migrate: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    return 0


if __name__ == "__main__":
    sys.exit(main())
