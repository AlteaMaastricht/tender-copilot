"""Tests for crm/hubspot.py (C4).

All tests use MemoryCrmStore and HubSpotFake — no live network calls, no database.

Coverage:
- Happy path: one approved row → one POST, one deal, crm_status='created'.
  Second call → ALREADY_CREATED, zero requests.
- Rejected approval → zero requests.
- No token → NOT_CONFIGURED, zero requests, attempts unchanged.
- Crash after create: record_created raises once → next call recovers.
- timeout_after_commit → lookup → RECOVERED, one deal.
- timeout_before_commit → lookup misses → one repeated POST → one deal.
- 409 → RECOVERED.
- 400 validation → FAILED; crm_error = '400:VALIDATION_ERROR', under 200 chars.
- 429 with Retry-After: 2 on lookup → slept 2 s.
- Lock held by another holder → BUSY, zero requests.
- Second memo of same tender approved after first deal → NOT_APPLICABLE.
- Cancelled tender → NOT_APPLICABLE, zero POSTs.
- sync_pending: three rows → two synced, one skipped.
- POST bodies: contact_keys == [] and no planted contact value.
- Import-graph rule 1: agent/, pipeline/, llm/ must not import crm.
"""

from __future__ import annotations

import ast
import threading
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent.tools import contact_keys
from crm.deal import DealInput
from crm.fakes import MemoryCrmStore
from crm.http import CrmHttp
from crm.hubspot import HubSpot, SyncOutcome, sync_approval, sync_pending
from crm.store import AlreadyRecorded
from tests.hubspot_fake import (
    TIMEOUT_AFTER_COMMIT,
    TIMEOUT_BEFORE_COMMIT,
    VALIDATION_ERROR_400,
    HubSpotFake,
)

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_DECIDED_AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

_PLANTED_CONTACT_NAME = "Jan de Vries"
_PLANTED_EMAIL = "j.devries@gemeente.nl"
_PLANTED_PHONE = "06 12345678"


class _PlantedContact:
    """ContactRow with planted personal data."""

    def __init__(self, name: str, email: str) -> None:
        self._name = name
        self._email = email

    @property
    def org_name(self) -> str | None:
        return None

    @property
    def contact_name(self) -> str | None:
        return self._name


def _make_deal(
    approval_id: int = 1,
    tender_id: int = 1,
    *,
    title: str = "Test tender Datalink",
    buyer_name: str = "Gemeente Test",
    is_cancelled: bool = False,
) -> DealInput:
    return DealInput(
        approval_id=approval_id,
        memo_id=approval_id,
        memo_version=1,
        tender_id=tender_id,
        notice_id=f"TED-{approval_id:04d}",
        title=title,
        buyer_name=buyer_name,
        deadline_at=None,
        deadline_has_time=False,
        estimated_value=Decimal("100000.00"),
        currency="EUR",
        tenderned_id=None,
        recommendation="bid",
        fit_score=70,
        fit_score_min=20,
        fit_score_max=80,
        decided_at=_DECIDED_AT,
        is_cancelled=is_cancelled,
    )


def _make_store_and_hs(
    approval_id: int = 1,
    *,
    decision: str = "approved",
    crm_status: str = "pending",
    crm_attempts: int = 0,
    is_cancelled: bool = False,
    tender_id: int = 1,
) -> tuple[MemoryCrmStore, HubSpotFake, HubSpot]:
    store = MemoryCrmStore()
    deal = _make_deal(approval_id, tender_id, is_cancelled=is_cancelled)
    store.add_approval(
        approval_id,
        decision=decision,
        crm_status=crm_status,
        deal=deal,
        crm_attempts=crm_attempts,
    )
    fake = HubSpotFake()
    http = CrmHttp("test-token", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)
    return store, fake, hs


_no_sleep: list[float] = []


def _record_sleep(secs: float) -> None:
    _no_sleep.append(secs)


# ---------------------------------------------------------------------------
# 1. Happy path
# ---------------------------------------------------------------------------


def test_happy_path_creates_deal() -> None:
    store, fake, hs = _make_store_and_hs()

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.CREATED
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 1
    assert len(fake.deals) == 1

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "created"
    assert item.crm_deal_id is not None


def test_second_call_already_created() -> None:
    store, fake, hs = _make_store_and_hs()

    sync_approval(1, store=store, hubspot=hs, domain=None)
    post_count_after_first = fake.call_count("POST", "/crm/v3/objects/deals")

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.ALREADY_CREATED
    # No additional requests
    assert fake.call_count("POST", "/crm/v3/objects/deals") == post_count_after_first


# ---------------------------------------------------------------------------
# 2. Rejected approval → zero requests
# ---------------------------------------------------------------------------


def test_rejected_approval_no_requests() -> None:
    store, fake, hs = _make_store_and_hs(decision="rejected", crm_status="not_applicable")

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.NOT_APPLICABLE
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 0
    assert fake.call_count("GET", "/crm/v3/objects/deals") == 0


# ---------------------------------------------------------------------------
# 3. No token → NOT_CONFIGURED
# ---------------------------------------------------------------------------


def test_no_token_not_configured() -> None:
    store, fake, hs = _make_store_and_hs()

    outcome = sync_approval(1, store=store, hubspot=None, domain=None)

    assert outcome == SyncOutcome.NOT_CONFIGURED
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 0
    # No attempt counted
    item = store.load(1)
    assert item is not None
    assert item.crm_attempts == 0


# ---------------------------------------------------------------------------
# 4. Crash after create: record_created raises once → recovered on next call
# ---------------------------------------------------------------------------


def test_crash_after_create_recovered_on_next_call() -> None:
    store, fake, hs = _make_store_and_hs()

    # Monkey-patch record_created to raise on the first call
    original_record_created = store.record_created
    call_count_rc = [0]

    def raising_record_created(approval_id: int, deal_id: str) -> None:
        call_count_rc[0] += 1
        if call_count_rc[0] == 1:
            raise AlreadyRecorded("simulated crash")
        original_record_created(approval_id, deal_id)

    store.record_created = raising_record_created  # type: ignore[method-assign]

    # First call: record_created raises → ALREADY_CREATED
    outcome1 = sync_approval(1, store=store, hubspot=hs, domain=None)
    assert outcome1 == SyncOutcome.ALREADY_CREATED

    # The deal was stored in the fake even though record_created raised
    assert len(fake.deals) == 1
    deal_id = list(fake.deals.keys())[0]

    # Restore and set up for recovery: set crm_status back to pending, crm_deal_id to None
    store.record_created = original_record_created  # type: ignore[method-assign]
    # Reset the approval row to simulate the crash having left it without a deal id
    store._approvals[1].crm_status = "pending"
    store._approvals[1].crm_deal_id = None

    # Next call: pre-create lookup finds the deal → RECOVERED
    outcome2 = sync_approval(1, store=store, hubspot=hs, domain=None)
    assert outcome2 == SyncOutcome.RECOVERED

    # Still only one deal in fake
    assert len(fake.deals) == 1

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "created"
    assert item.crm_deal_id == deal_id


# ---------------------------------------------------------------------------
# 5. timeout_after_commit → lookup → RECOVERED
# ---------------------------------------------------------------------------


def test_timeout_after_commit_recovered() -> None:
    store, fake, hs = _make_store_and_hs()
    fake.inject_fault("POST /crm/v3/objects/deals", TIMEOUT_AFTER_COMMIT)

    slept: list[float] = []
    outcome = sync_approval(1, store=store, hubspot=hs, domain=None, _sleep=slept.append)

    assert outcome == SyncOutcome.RECOVERED
    # One deal was stored in the fake before the timeout
    assert len(fake.deals) == 1

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "created"


# ---------------------------------------------------------------------------
# 6. timeout_before_commit → lookup misses → one repeated POST → one deal
# ---------------------------------------------------------------------------


def test_timeout_before_commit_repeats_post() -> None:
    store, fake, hs = _make_store_and_hs()
    # Only the first POST raises; the second should succeed
    fake.inject_fault("POST /crm/v3/objects/deals", TIMEOUT_BEFORE_COMMIT)

    slept: list[float] = []
    outcome = sync_approval(1, store=store, hubspot=hs, domain=None, _sleep=slept.append)

    assert outcome == SyncOutcome.CREATED
    # Two POSTs total (one timed out, one succeeded)
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 2
    assert len(fake.deals) == 1

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "created"


# ---------------------------------------------------------------------------
# 7. 409 → RECOVERED
# ---------------------------------------------------------------------------


def test_409_recovered() -> None:
    """When POST returns 409, the duplicate-path lookup finds the deal → RECOVERED."""
    store = MemoryCrmStore()
    deal = _make_deal(1)
    store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

    fake = HubSpotFake()

    # inject_fault makes the NEXT POST /crm/v3/objects/deals return 409.
    # But the HubSpotFake 409 path requires the memo_id to already be in the index.
    # We use the TIMEOUT_BEFORE_COMMIT + pre-seeded index trick:
    # 1) pre-create lookup (GET) misses (index is empty at start of step 6)
    # 2) POST proceeds and returns 409 (because we seed the index just before POST)
    # We instead directly test via inject_fault mechanism: inject a fault that
    # returns 409 without using the internal index by temporarily patching _create_deal.

    original_create_deal = fake._create_deal
    post_calls = [0]

    def patched_create_deal(body: dict, fault: Any) -> tuple[int, Any, bytes]:
        post_calls[0] += 1
        # On first call: return 409 and seed the index so the subsequent GET finds it
        if post_calls[0] == 1:
            fake._memo_id_index["1"] = "7777"
            fake._deals["7777"] = {
                "id": "7777",
                "properties": {"tc_memo_id": "1"},
                "createdAt": "2026-12-13T10:00:00.000Z",
                "updatedAt": "2026-12-13T10:00:00.000Z",
                "archived": False,
            }
            import json

            fixture_body = {
                "status": "error",
                "message": "Duplicate tc_memo_id",
                "category": "VALIDATION_ERROR",
                "subCategory": "DUPLICATE_VALUE",
            }
            return 409, {"content-type": "application/json"}, json.dumps(fixture_body).encode()
        return original_create_deal(body, fault)

    fake._create_deal = patched_create_deal  # type: ignore[method-assign]
    http = CrmHttp("test-token", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.RECOVERED
    assert post_calls[0] == 1  # POST was attempted once (got 409)

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "created"
    assert item.crm_deal_id == "7777"


# ---------------------------------------------------------------------------
# 8. 400 validation → FAILED; crm_error = '400:VALIDATION_ERROR'
# ---------------------------------------------------------------------------


def test_400_validation_error() -> None:
    store, fake, hs = _make_store_and_hs()
    fake.inject_fault("POST /crm/v3/objects/deals", VALIDATION_ERROR_400)

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.FAILED

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "failed"
    # crm_error is stored in _ApprovalState (not in SyncItem protocol)
    state = store._approvals[1]
    error = state.crm_error
    assert error is not None
    assert error == "400:VALIDATION_ERROR"
    assert len(error) < 200
    assert "test-token" not in error
    assert "PLANTED" not in error


# ---------------------------------------------------------------------------
# 9. 429 with Retry-After: 2 on the lookup → slept 2, then success
# ---------------------------------------------------------------------------


def test_429_on_lookup_slept_and_recovered() -> None:
    """When the GET lookup after a timeout gets a 429, CrmHttp.get retries with Retry-After."""
    store, fake, hs_ref = _make_store_and_hs()

    slept: list[float] = []

    # Inject a timeout_before_commit so we reach the lookup path
    # Then inject 429 with Retry-After:2 on the GET lookup
    fake.inject_fault("POST /crm/v3/objects/deals", TIMEOUT_BEFORE_COMMIT)
    # The 429 hits the GET /crm/v3/objects/deals/<id>?idProperty=tc_memo_id
    from tests.hubspot_fake import RATE_LIMIT_429

    fake.inject_fault("GET /crm/v3/objects/deals", RATE_LIMIT_429)

    # Create HubSpot client that uses our sleep recorder
    http = CrmHttp("test-token", transport=fake.transport, sleep=slept.append, retries=2)
    hs = HubSpot(http)

    # Also manually put the deal in the fake so the second GET attempt finds it
    fake._memo_id_index["1"] = "5555"
    fake._deals["5555"] = {
        "id": "5555",
        "properties": {"tc_memo_id": "1"},
        "createdAt": "2026-12-13T10:00:00.000Z",
        "updatedAt": "2026-12-13T10:00:00.000Z",
        "archived": False,
    }

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None, _sleep=slept.append)

    # The GET was retried after 429 with Retry-After:2 — 2.0 s sleep recorded
    assert 2.0 in slept
    # Ultimately recovered (second GET attempt found the deal)
    assert outcome in (SyncOutcome.RECOVERED, SyncOutcome.CREATED)


# ---------------------------------------------------------------------------
# 10. Lock held by another holder → BUSY, zero requests
# ---------------------------------------------------------------------------


def test_lock_held_busy() -> None:
    store, fake, hs = _make_store_and_hs()

    result_waiter: list[SyncOutcome] = []
    ready = threading.Event()
    done = threading.Event()

    def holder() -> None:
        with store.lock(1) as got:
            assert got
            ready.set()
            done.wait(timeout=2.0)

    def waiter() -> None:
        ready.wait(timeout=2.0)
        outcome = sync_approval(1, store=store, hubspot=hs, domain=None)
        result_waiter.append(outcome)
        done.set()

    t1 = threading.Thread(target=holder)
    t2 = threading.Thread(target=waiter)
    t1.start()
    t2.start()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert result_waiter == [SyncOutcome.BUSY]
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 0


# ---------------------------------------------------------------------------
# 11. Second memo of same tender → NOT_APPLICABLE, zero POSTs
# ---------------------------------------------------------------------------


def test_second_memo_same_tender_not_applicable() -> None:
    store = MemoryCrmStore()
    tender_id = 42

    # First approval already created a deal
    deal1 = _make_deal(1, tender_id)
    store.add_approval(
        1,
        decision="approved",
        crm_status="created",
        deal=deal1,
        crm_deal_id="deal-aaa",
    )

    # Second approval for the same tender, still pending
    deal2 = _make_deal(2, tender_id)
    store.add_approval(
        2,
        decision="approved",
        crm_status="pending",
        deal=deal2,
    )

    fake = HubSpotFake()
    http = CrmHttp("test-token", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)

    outcome = sync_approval(2, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.NOT_APPLICABLE
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 0

    item = store.load(2)
    assert item is not None
    assert item.crm_status == "not_applicable"
    state = store._approvals[2]
    assert state.crm_error is not None
    assert state.crm_error.startswith("deal_exists_for_tender:deal-aaa")


# ---------------------------------------------------------------------------
# 12. Cancelled tender → NOT_APPLICABLE, zero POSTs
# ---------------------------------------------------------------------------


def test_cancelled_tender_not_applicable() -> None:
    store = MemoryCrmStore()
    deal = _make_deal(1, is_cancelled=True)
    store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

    fake = HubSpotFake()
    http = CrmHttp("test-token", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)

    outcome = sync_approval(1, store=store, hubspot=hs, domain=None)

    assert outcome == SyncOutcome.NOT_APPLICABLE
    assert fake.call_count("POST", "/crm/v3/objects/deals") == 0

    item = store.load(1)
    assert item is not None
    assert item.crm_status == "not_applicable"
    state = store._approvals[1]
    assert state.crm_error == "tender_cancelled"


# ---------------------------------------------------------------------------
# 13. sync_pending: three rows, two synced, one skipped
# ---------------------------------------------------------------------------


def test_sync_pending_counts() -> None:
    store = MemoryCrmStore()
    fake = HubSpotFake()
    http = CrmHttp("test-token", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)

    # Row 1: pending, 0 attempts → will sync → CREATED
    deal1 = _make_deal(1, 1)
    store.add_approval(1, decision="approved", crm_status="pending", deal=deal1, crm_attempts=0)

    # Row 2: failed, 2 attempts (< 3) → will sync → CREATED
    deal2 = _make_deal(2, 2)
    store.add_approval(2, decision="approved", crm_status="failed", deal=deal2, crm_attempts=2)

    # Row 3: failed, 3 attempts (== max) → skipped (pending() won't return it)
    deal3 = _make_deal(3, 3)
    store.add_approval(3, decision="approved", crm_status="failed", deal=deal3, crm_attempts=3)

    counts = sync_pending(store=store, hubspot=hs, domain=None, max_attempts=3)

    # Row 3 is NOT returned by store.pending(3) since attempts == max
    assert counts.get(SyncOutcome.CREATED, 0) == 2
    assert SyncOutcome.NOT_APPLICABLE not in counts or counts[SyncOutcome.NOT_APPLICABLE] == 0

    # Total synced: 2
    total = sum(counts.values())
    assert total == 2


# ---------------------------------------------------------------------------
# 14. POST body: contact_keys == [] and no planted contact value
# ---------------------------------------------------------------------------


def test_post_body_no_contact_keys_no_planted_values() -> None:
    """Every POST body must have contact_keys == [] and no planted contact value."""
    store = MemoryCrmStore()
    deal = _make_deal(
        1,
        title=f"ICT Dienstverlening {_PLANTED_CONTACT_NAME}",
        buyer_name="Gemeente Test",
    )
    store.add_approval(1, decision="approved", crm_status="pending", deal=deal)
    # Plant contact rows
    store.add_contacts(
        1,
        [_PlantedContact(_PLANTED_CONTACT_NAME, _PLANTED_EMAIL)],
    )

    # Capture POST bodies
    posted_bodies: list[dict] = []

    class CapturingFake(HubSpotFake):
        def _create_deal(self, body: dict, fault: Any) -> tuple[int, Any, bytes]:
            posted_bodies.append(body)
            return super()._create_deal(body, fault)

    fake = CapturingFake()
    http = CrmHttp("test-token", transport=fake.transport, sleep=lambda _: None)
    hs = HubSpot(http)

    sync_approval(1, store=store, hubspot=hs, domain=None)

    assert len(posted_bodies) == 1
    body = posted_bodies[0]

    # No contact keys
    assert contact_keys(body) == []

    # No planted contact value
    body_str = str(body)
    assert _PLANTED_CONTACT_NAME not in body_str
    assert _PLANTED_EMAIL not in body_str
    assert _PLANTED_PHONE not in body_str


# ---------------------------------------------------------------------------
# 15. Import-graph rule 1: agent/, pipeline/, llm/ must not import crm
# ---------------------------------------------------------------------------


def _collect_py_files(*dirs: Path) -> list[Path]:
    result = []
    for d in dirs:
        result.extend(d.rglob("*.py"))
    return result


def _get_imports(source: str) -> list[str]:
    """Walk the AST and collect all module names imported."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


_REPO_ROOT = Path(__file__).parent.parent


def test_import_graph_rule_1_no_crm_in_agent_pipeline_llm() -> None:
    """agent/, pipeline/, llm/ must not import crm.  crm/ itself may import from crm/."""
    dirs_to_check = [
        _REPO_ROOT / "agent",
        _REPO_ROOT / "pipeline",
        _REPO_ROOT / "llm",
    ]
    violations: list[str] = []
    for path in _collect_py_files(*dirs_to_check):
        source = path.read_text(encoding="utf-8")
        for module in _get_imports(source):
            if module == "crm" or module.startswith("crm."):
                rel = path.relative_to(_REPO_ROOT)
                violations.append(f"{rel}: imports {module!r}")

    assert violations == [], "\n".join(violations)


def test_import_graph_rule_1_crm_does_not_import_llm_client_or_agent() -> None:
    """crm/ must not import llm.client, llm.providers.* or agent.*."""
    crm_dir = _REPO_ROOT / "crm"
    forbidden_prefixes = ("llm.client", "llm.providers", "agent")
    violations: list[str] = []
    for path in crm_dir.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        for module in _get_imports(source):
            for prefix in forbidden_prefixes:
                if module == prefix or module.startswith(prefix + "."):
                    rel = path.relative_to(_REPO_ROOT)
                    violations.append(f"{rel}: imports {module!r}")
    assert violations == [], "\n".join(violations)
