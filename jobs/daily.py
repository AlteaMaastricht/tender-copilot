"""Daily job entry point (stub).

The full job is built in database.md B6 when TenderStore and the pipeline stores are ready.
This module wires in the ``PgCallLog`` sink (B3) so the gateway writes to Postgres instead of
the JSONL file.

C5: ``sync_pending`` is called at the end of the job when ``HUBSPOT_TOKEN`` is set.
Entry 13 (P14) will keep this call when it builds the full pipeline.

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

    # CRM sweep: sync pending/failed approvals to HubSpot (C5, AP12 / APD11a).
    from crm.http import CrmHttp, hubspot_token  # noqa: PLC0415

    token = hubspot_token()
    if token is None:
        print("daily: crm_sync skipped (HUBSPOT_TOKEN not set)", file=sys.stderr)
    else:
        from crm.hubspot import HubSpot, sync_pending  # noqa: PLC0415
        from db.crm_store import PgCrmStore  # noqa: PLC0415
        from llm.env import read_key  # noqa: PLC0415

        crm_store = PgCrmStore(engine)
        http = CrmHttp(token)
        hs = HubSpot(http)
        deploy_domain = read_key("DEPLOY_DOMAIN")
        try:
            counts = sync_pending(store=crm_store, hubspot=hs, domain=deploy_domain, max_attempts=3)
            print(f"daily: crm_sync counts={counts}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            # Print exception type only; the message might contain token fragments.
            print(f"daily: crm_sync error={type(exc).__name__}", file=sys.stderr)

    engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
