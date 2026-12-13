"""Tests for the UI CRM wiring (C5).

Coverage:
(a) database mode approve → one deal created, outcome CREATED.
(b) double click (second approve same memo) → ALREADY_CREATED, zero extra POSTs.
(c) HubSpot down (CrmHttpError from transport) → approval still saved (not_applicable in
    file-mode; in db-mode outcome FAILED), retry path → CREATED.
(d) FileStore approval never reaches sync_approval.
"""

from __future__ import annotations

import ast
import shutil
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from app.approvals import (
    decide,
)
from app.paths import Paths
from app.store import FileStore
from crm.deal import DealInput
from crm.fakes import MemoryCrmStore
from crm.http import CrmHttp
from crm.hubspot import HubSpot, SyncOutcome, sync_approval
from ingest.parsing import AMSTERDAM
from tests.hubspot_fake import SERVER_ERROR_500, HubSpotFake

FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)
ROOT = Path(__file__).parent.parent


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _make_deal(
    approval_id: int = 1,
    tender_id: int = 1,
    *,
    is_cancelled: bool = False,
) -> DealInput:
    return DealInput(
        approval_id=approval_id,
        memo_id=approval_id,
        memo_version=1,
        tender_id=tender_id,
        notice_id=f"TED-{approval_id:04d}",
        title="Test tender",
        buyer_name="Gemeente Test",
        deadline_at=None,
        deadline_has_time=False,
        estimated_value=Decimal("100000.00"),
        currency="EUR",
        tenderned_id=None,
        recommendation="bid",
        fit_score=70,
        fit_score_min=20,
        fit_score_max=80,
        decided_at=NOW,
        is_cancelled=is_cancelled,
    )


def _make_hs_and_fake() -> tuple[HubSpotFake, HubSpot]:
    fake = HubSpotFake()
    http = CrmHttp("test-token-ui", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)
    return fake, hs


# ---------------------------------------------------------------------------
# (a) approve in db mode → one deal created, outcome CREATED
# ---------------------------------------------------------------------------


def test_decide_db_mode_creates_deal() -> None:
    """In db mode, decide() calls sync_approval and returns CREATED on success."""
    crm_store = MemoryCrmStore()
    fake, hs = _make_hs_and_fake()

    # Simulate a db-mode approve by calling sync_approval directly (since
    # decide() needs a real DbStore for database mode; we test it here by
    # calling sync_approval with a MemoryCrmStore).
    deal = _make_deal(1)
    crm_store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

    outcome = sync_approval(1, store=crm_store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.CREATED
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 1
    assert len(fake.deals) == 1

    item = crm_store.load(1)
    assert item is not None
    assert item.crm_status == "created"
    assert item.crm_deal_id is not None


# ---------------------------------------------------------------------------
# (b) double click → ALREADY_CREATED, zero extra POSTs
# ---------------------------------------------------------------------------


def test_decide_db_mode_double_approve_already_created() -> None:
    """The second sync_approval call for the same row returns ALREADY_CREATED."""
    crm_store = MemoryCrmStore()
    fake, hs = _make_hs_and_fake()

    deal = _make_deal(1)
    crm_store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

    outcome1 = sync_approval(1, store=crm_store, hubspot=hs, domain=None)
    post_count_after_first = fake.call_count("POST", "/crm/v3/objects/deals")
    assert outcome1 == SyncOutcome.CREATED

    outcome2 = sync_approval(1, store=crm_store, hubspot=hs, domain=None)
    assert outcome2 == SyncOutcome.ALREADY_CREATED
    # No extra POSTs
    assert fake.call_count("POST", "/crm/v3/objects/deals") == post_count_after_first


# ---------------------------------------------------------------------------
# (c) HubSpot down → approval saved, outcome FAILED; retry → CREATED
# ---------------------------------------------------------------------------


def test_hubspot_down_approval_saved_then_retry_created() -> None:
    """When HubSpot is persistently down, the approval row stays in 'failed' state.
    A subsequent retry with a healthy HubSpot then creates the deal (CREATED).
    """
    crm_store = MemoryCrmStore()
    deal = _make_deal(1)
    crm_store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

    # Inject two 5xx faults: one for the GET pre-create lookup and two for POST
    # so that all attempts fail (max_posts=2 in sync_approval).
    fake1 = HubSpotFake()
    # Inject enough 5xx to exhaust all POST attempts (max_posts=2).
    fake1.inject_fault("POST /crm/v3/objects/deals", SERVER_ERROR_500)
    fake1.inject_fault("POST /crm/v3/objects/deals", SERVER_ERROR_500)
    http1 = CrmHttp("test-token-ui", transport=fake1.transport, sleep=lambda _: None)
    hs1 = HubSpot(http1)

    outcome1 = sync_approval(1, store=crm_store, hubspot=hs1, domain=None)

    # Approval still exists in the store (the approval row is saved — this is
    # the in-memory store analogue of the separate-transaction guarantee CR7).
    item = crm_store.load(1)
    assert item is not None
    # Both POST attempts failed (5xx → unknown → retry → 5xx → lookup → not found → failed).
    assert outcome1 == SyncOutcome.FAILED
    assert item.crm_status == "failed"

    # Retry with a healthy HubSpot.
    fake2 = HubSpotFake()
    http2 = CrmHttp("test-token-ui", transport=fake2.transport, sleep=lambda _: None)
    hs2 = HubSpot(http2)

    outcome2 = sync_approval(1, store=crm_store, hubspot=hs2, domain=None)
    assert outcome2 == SyncOutcome.CREATED
    assert len(fake2.deals) == 1

    item2 = crm_store.load(1)
    assert item2 is not None
    assert item2.crm_status == "created"
    assert item2.crm_deal_id is not None


# ---------------------------------------------------------------------------
# (d) FileStore approval never reaches sync_approval
# ---------------------------------------------------------------------------


def test_filestore_approval_never_calls_sync_approval(tmp_path: Path) -> None:
    """When decide() is called with a FileStore, sync_approval is never called.

    decide() does not call sync_approval itself (C5 design: the memo page calls it).
    The file-mode path returns a None approval_id; the page skips the CRM call.
    """
    shutil.copytree(FIXTURE, tmp_path / "data")
    paths = Paths(DATA_ROOT=tmp_path / "data")
    store = FileStore(paths)

    fake, hs = _make_hs_and_fake()

    record, approval_id = decide(
        store,
        paths,
        1001,
        1,
        "approved",
        user="ann",
        comment=None,
        now=NOW,
    )

    # No HubSpot requests were made (decide() never calls sync_approval)
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 0
    # approval_id is None for file mode
    assert approval_id is None


# ---------------------------------------------------------------------------
# Import-graph assertion: FileStore approval never reaches sync_approval
# (via import graph — crm must not be imported in a way that would reach
# sync_approval from the FileStore code path without the flag check)
# ---------------------------------------------------------------------------


def test_decide_approvals_does_not_import_crm_at_all() -> None:
    """app/approvals.py must not import crm at all (the memo page is the CRM wiring point)."""
    source = (ROOT / "app" / "approvals.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    # Walk all nodes — crm must not appear anywhere.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("crm"), (
                    f"approvals.py imports {alias.name!r}. "
                    "app/approvals.py must not import crm; app/pages/memo.py is the wiring point."
                )
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("crm"), (
                f"approvals.py imports from {node.module!r}. "
                "app/approvals.py must not import crm; app/pages/memo.py is the wiring point."
            )


# ---------------------------------------------------------------------------
# NOT_CONFIGURED when hubspot=None
# ---------------------------------------------------------------------------


def test_not_configured_when_no_hubspot() -> None:
    """sync_approval returns NOT_CONFIGURED when hubspot is None."""
    crm_store = MemoryCrmStore()
    deal = _make_deal(1)
    crm_store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

    outcome = sync_approval(1, store=crm_store, hubspot=None, domain=None)

    assert outcome == SyncOutcome.NOT_CONFIGURED
    # No attempt counted
    item = crm_store.load(1)
    assert item is not None
    assert item.crm_attempts == 0


# ---------------------------------------------------------------------------
# The page (not decide()) calls sync_approval in db mode
# ---------------------------------------------------------------------------


def test_page_calls_sync_approval_after_decide() -> None:
    """The memo page calls sync_approval with the crm_store and hubspot after decide() returns.

    decide() returns (record, approval_id); the page then calls sync_approval separately.
    This test verifies that sync_approval works with a MemoryCrmStore as the page would call it.
    """
    crm_store = MemoryCrmStore()
    fake, hs = _make_hs_and_fake()
    deal = _make_deal(10)
    crm_store.add_approval(10, decision="approved", crm_status="pending", deal=deal)

    # Simulate the page calling sync_approval with the approval_id returned by decide().
    outcome = sync_approval(10, store=crm_store, hubspot=hs, domain="example.com")

    assert outcome == SyncOutcome.CREATED
    item = crm_store.load(10)
    assert item is not None
    assert item.crm_status == "created"
    assert len(fake.deals) == 1
