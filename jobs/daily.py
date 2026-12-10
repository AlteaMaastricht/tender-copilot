"""Daily job entry point (stub).

The full job is built in database.md B6 when TenderStore and the pipeline stores are ready.
This module wires in the ``PgCallLog`` sink (B3) so the gateway writes to Postgres instead of
the JSONL file.

Usage:
    python -m jobs.daily
"""

from __future__ import annotations

import sys


def main() -> int:
    """Run the daily tender pipeline.

    Reads ``DATABASE_URL`` from the environment, creates the ``PgCallLog`` sink and passes it
    to the gateway. The pipeline steps are added in B6.
    """

    from db.call_log import PgCallLog
    from db.engine import autocommit_engine, database_url

    try:
        url = database_url()
    except RuntimeError as exc:
        print(f"daily: {exc}", file=sys.stderr)
        return 1

    engine = autocommit_engine(url)
    _call_log = PgCallLog(engine)  # noqa: F841  (used when the pipeline is wired in B6)

    # The full pipeline (ingest, filter, screen, fetch, extract, match, memo) is added in B6.
    print("daily: pipeline not yet wired (B6 pending)", file=sys.stderr)
    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
