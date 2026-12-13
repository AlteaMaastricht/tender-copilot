"""HubSpot API calls and the approval sync (C4).

sync_approval is the only function that writes to HubSpot.  It runs only for
an approvals row with decision = 'approved', and reads that decision from the
store itself; it never trusts a caller flag.

CR1: idempotency is enforced by both a unique deal property (tc_memo_id) and
the approvals row (crm_deal_id).  A lookup is done before every create and after
any create whose outcome is unknown.

Rule 1: no agent/, pipeline/ or llm/ code may import crm.  An import-graph test
in tests/test_crm_sync.py covers this.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from crm.deal import MEMO_ID_PROPERTY, build_properties
from crm.http import CrmHttp, CrmHttpError, hubspot_token
from crm.store import AlreadyRecorded, CrmStore
from llm.redact import Redactor

# ---------------------------------------------------------------------------
# CreateOutcome variants
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Created:
    id: str
    kind: str = "created"


@dataclass(frozen=True)
class _Duplicate:
    kind: str = "duplicate"


@dataclass(frozen=True)
class _Unknown:
    kind: str = "unknown"


@dataclass(frozen=True)
class _Rejected:
    error: str
    kind: str = "rejected"


CreateOutcome = _Created | _Duplicate | _Unknown | _Rejected


def created(id: str) -> _Created:
    return _Created(id=id)


def duplicate() -> _Duplicate:
    return _Duplicate()


def unknown() -> _Unknown:
    return _Unknown()


def rejected(error: str) -> _Rejected:
    return _Rejected(error=error)


# ---------------------------------------------------------------------------
# SyncOutcome
# ---------------------------------------------------------------------------


class SyncOutcome(StrEnum):
    CREATED = "created"
    RECOVERED = "recovered"
    ALREADY_CREATED = "already_created"
    NOT_APPLICABLE = "not_applicable"
    FAILED = "failed"
    BUSY = "busy"
    NOT_CONFIGURED = "not_configured"


# ---------------------------------------------------------------------------
# HubSpot client wrapper
# ---------------------------------------------------------------------------

_DEALS_PATH = "/crm/v3/objects/deals"


class HubSpot:
    """Thin wrapper around CrmHttp for the two deal operations needed in C4."""

    def __init__(self, http: CrmHttp) -> None:
        self._http = http

    def find_deal_by_memo(self, memo_id: int) -> str | None:
        """GET /crm/v3/objects/deals/{memo_id}?idProperty=tc_memo_id.

        Returns the deal id string when found, None on 404.
        Raises CrmHttpError on other errors.
        """
        path = f"{_DEALS_PATH}/{memo_id}"
        resp = self._http.get(path, {"idProperty": MEMO_ID_PROPERTY})
        if resp.status == 404:
            return None
        if 200 <= resp.status < 300:
            if isinstance(resp.body, dict):
                return str(resp.body["id"])
            return None
        # Other non-2xx: raise
        CrmHttp.raise_for(resp, "GET", path)
        return None  # unreachable

    def create_deal(self, properties: Mapping[str, str]) -> CreateOutcome:
        """POST /crm/v3/objects/deals.

        Returns one of the CreateOutcome variants; never retries.
        """
        body: dict[str, Any] = {"properties": dict(properties)}
        try:
            resp = self._http.post(_DEALS_PATH, body)
        except CrmHttpError:
            # Network error / timeout before or after commit
            return unknown()

        if resp.status == 201:
            if isinstance(resp.body, dict):
                return created(str(resp.body["id"]))
            return unknown()

        # 409 → duplicate
        if resp.status == 409:
            return duplicate()

        # Any other 4xx whose body names tc_memo_id → treat as duplicate
        if 400 <= resp.status < 500:
            body_str = str(resp.body) if resp.body else ""
            if MEMO_ID_PROPERTY in body_str:
                return duplicate()
            # Other 4xx → rejected
            category = ""
            if isinstance(resp.body, dict):
                category = resp.body.get("category", "") or ""
            error = f"{resp.status}:{category}"
            if len(error) > 200:
                error = error[:200]
            return rejected(error)

        # 5xx or anything else → unknown
        return unknown()


# ---------------------------------------------------------------------------
# CR7 retry waits
# ---------------------------------------------------------------------------

_UNKNOWN_WAITS = (1.0, 4.0)  # seconds between repeats after unknown outcome


# ---------------------------------------------------------------------------
# sync_approval
# ---------------------------------------------------------------------------


def sync_approval(
    approval_id: int,
    *,
    store: CrmStore,
    hubspot: HubSpot | None,
    domain: str | None,
    _sleep: Any = None,
) -> SyncOutcome:
    """Sync one approved approval row to HubSpot.

    Returns a SyncOutcome.  The function is idempotent: repeated calls with the
    same approval_id are safe.

    _sleep is an injection point for tests; defaults to time.sleep.
    """
    sleep = _sleep if _sleep is not None else time.sleep

    # Step 1: no token → NOT_CONFIGURED
    if hubspot is None:
        return SyncOutcome.NOT_CONFIGURED

    # Step 2: advisory lock
    with store.lock(approval_id) as got:
        if not got:
            return SyncOutcome.BUSY

        # Step 3: load and guard
        item = store.load(approval_id)
        if item is None:
            print(
                f"sync_approval: approval {approval_id} not found in store",
                file=sys.stderr,
            )
            return SyncOutcome.FAILED

        if item.decision != "approved":
            return SyncOutcome.NOT_APPLICABLE

        if item.crm_status == "created":
            return SyncOutcome.ALREADY_CREATED

        if item.crm_status == "not_applicable":
            return SyncOutcome.NOT_APPLICABLE

        deal = item.deal

        # Step 4: cancellation and duplicate-tender checks
        if deal.is_cancelled:
            store.record_not_applicable(approval_id, "tender_cancelled")
            return SyncOutcome.NOT_APPLICABLE

        existing_deal_id = store.deal_of_tender(deal.tender_id, excluding=approval_id)
        if existing_deal_id is not None:
            store.record_not_applicable(approval_id, f"deal_exists_for_tender:{existing_deal_id}")
            return SyncOutcome.NOT_APPLICABLE

        # Step 5: begin attempt
        store.begin_attempt(approval_id)

        # Step 6: pre-create lookup
        try:
            found_id = hubspot.find_deal_by_memo(deal.memo_id)
        except CrmHttpError:
            found_id = None

        if found_id is not None:
            try:
                store.record_created(approval_id, found_id)
            except AlreadyRecorded:
                return SyncOutcome.ALREADY_CREATED
            print(
                f"sync_approval: approval={approval_id} memo={deal.memo_id} "
                f"outcome=recovered deal={found_id}",
                file=sys.stderr,
            )
            return SyncOutcome.RECOVERED

        # Step 7: build properties and create deal
        contact_rows = store.contact_rows(deal.tender_id)
        redactor = Redactor.from_contacts(contact_rows, organisations=[deal.buyer_name])
        properties = build_properties(deal, redactor=redactor, domain=domain)

        # At most 2 repeats total (1 initial + 1 repeat on unknown = 2 attempts max per plan)
        max_posts = 2
        outcome: CreateOutcome = unknown()
        for post_attempt in range(max_posts):
            outcome = hubspot.create_deal(properties)

            if isinstance(outcome, _Created):
                # created(id) → record and return CREATED
                try:
                    store.record_created(approval_id, outcome.id)
                except AlreadyRecorded:
                    return SyncOutcome.ALREADY_CREATED
                print(
                    f"sync_approval: approval={approval_id} memo={deal.memo_id} "
                    f"outcome=created deal={outcome.id}",
                    file=sys.stderr,
                )
                return SyncOutcome.CREATED

            if isinstance(outcome, _Duplicate):
                # 409 or body names tc_memo_id → lookup
                try:
                    found_id = hubspot.find_deal_by_memo(deal.memo_id)
                except CrmHttpError:
                    found_id = None
                if found_id is not None:
                    try:
                        store.record_created(approval_id, found_id)
                    except AlreadyRecorded:
                        return SyncOutcome.ALREADY_CREATED
                    print(
                        f"sync_approval: approval={approval_id} memo={deal.memo_id} "
                        f"outcome=recovered(dup) deal={found_id}",
                        file=sys.stderr,
                    )
                    return SyncOutcome.RECOVERED
                # Duplicate signal but nothing found — record failure
                store.record_failed(approval_id, "duplicate_but_not_found")
                return SyncOutcome.FAILED

            if isinstance(outcome, _Unknown):
                # Timeout / 5xx / 429: wait then lookup
                if post_attempt < max_posts - 1:
                    wait = _UNKNOWN_WAITS[min(post_attempt, len(_UNKNOWN_WAITS) - 1)]
                    sleep(wait)
                # Lookup after wait
                try:
                    found_id = hubspot.find_deal_by_memo(deal.memo_id)
                except CrmHttpError:
                    found_id = None
                if found_id is not None:
                    try:
                        store.record_created(approval_id, found_id)
                    except AlreadyRecorded:
                        return SyncOutcome.ALREADY_CREATED
                    print(
                        f"sync_approval: approval={approval_id} memo={deal.memo_id} "
                        f"outcome=recovered(unknown) deal={found_id}",
                        file=sys.stderr,
                    )
                    return SyncOutcome.RECOVERED
                # Not found: if more attempts remain, loop back; else record_failed
                if post_attempt < max_posts - 1:
                    continue
                # All repeats exhausted
                store.record_failed(approval_id, "network:TimeoutError")
                return SyncOutcome.FAILED

            if isinstance(outcome, _Rejected):
                # Other 4xx: one lookup in case API reports duplicates differently
                try:
                    found_id = hubspot.find_deal_by_memo(deal.memo_id)
                except CrmHttpError:
                    found_id = None
                if found_id is not None:
                    try:
                        store.record_created(approval_id, found_id)
                    except AlreadyRecorded:
                        return SyncOutcome.ALREADY_CREATED
                    return SyncOutcome.RECOVERED
                error = outcome.error[:200]
                store.record_failed(approval_id, error)
                print(
                    f"sync_approval: approval={approval_id} memo={deal.memo_id} "
                    f"outcome=failed error={error!r}",
                    file=sys.stderr,
                )
                return SyncOutcome.FAILED

        # Fallthrough (should not be reached)
        store.record_failed(approval_id, "unknown:exhausted")
        return SyncOutcome.FAILED


# ---------------------------------------------------------------------------
# sync_pending
# ---------------------------------------------------------------------------


def sync_pending(
    *,
    store: CrmStore,
    hubspot: HubSpot | None,
    domain: str | None,
    max_attempts: int = 3,
    _sleep: Any = None,
) -> dict[SyncOutcome, int]:
    """Sync all pending / failed approvals under the attempt limit.

    Returns a dict mapping SyncOutcome → count.
    """
    counts: dict[SyncOutcome, int] = {}
    ids = store.pending(max_attempts)
    for approval_id in ids:
        result = sync_approval(
            approval_id,
            store=store,
            hubspot=hubspot,
            domain=domain,
            _sleep=_sleep,
        )
        counts[result] = counts.get(result, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """python -m crm.hubspot --approval ID | --pending"""
    parser = argparse.ArgumentParser(prog="crm.hubspot")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--approval", type=int, metavar="ID")
    group.add_argument("--pending", action="store_true")
    args = parser.parse_args(argv)

    token = hubspot_token()
    if token is None:
        print("HUBSPOT_TOKEN is not set; nothing sent")
        return 0

    # Lazy import to avoid loading db dependencies when there is no token
    from db.crm_store import PgCrmStore  # noqa: PLC0415
    from db.engine import database_url, make_engine  # noqa: PLC0415

    engine = make_engine(database_url())
    store = PgCrmStore(engine)
    http = CrmHttp(token)
    hs = HubSpot(http)
    deploy_domain = _read_deploy_domain()

    if args.approval is not None:
        outcome = sync_approval(args.approval, store=store, hubspot=hs, domain=deploy_domain)
        print(f"approval {args.approval}: {outcome}")
        return 0

    # --pending
    counts = sync_pending(store=store, hubspot=hs, domain=deploy_domain)
    if not counts:
        print("sync_pending: nothing to sync")
    else:
        for outcome, n in sorted(counts.items()):
            print(f"  {outcome}: {n}")
    return 0


def _read_deploy_domain() -> str | None:
    """Read DEPLOY_DOMAIN from env / .env without importing llm.env at module level."""
    from llm.env import read_key  # noqa: PLC0415

    return read_key("DEPLOY_DOMAIN")


if __name__ == "__main__":
    sys.exit(main())


__all__ = [
    "CreateOutcome",
    "HubSpot",
    "SyncOutcome",
    "created",
    "duplicate",
    "rejected",
    "sync_approval",
    "sync_pending",
    "unknown",
]
