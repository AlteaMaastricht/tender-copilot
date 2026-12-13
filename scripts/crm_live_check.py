"""Live check for HubSpot CRM integration (C6).

Runs against the HubSpot demo account and the local test database.
No model calls; network to api.hubapi.com only.

Usage:
    TEST_DATABASE_URL=postgresql+psycopg:///tender_copilot_test \\
        python scripts/crm_live_check.py

The script:
1. Applies db/migrate.py on the test database.
2. Inserts one synthetic tender, memo and approved approval.
3. Run 1: sync_approval -> CREATED, deal id D.
4. Run 2: sync_approval -> ALREADY_CREATED, zero requests.
5. Run 3: reset the row to pending with null deal id -> RECOVERED with D, zero POSTs.
6. Run 4: direct POST with same tc_memo_id -> expect 4xx refusal.
7. Read deal D back; verify no planted contact value in any property.
8. Save real API responses over tests/fixtures/hubspot/*.json.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Add repo root to sys.path so imports work when run directly.
_REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO))

import sqlalchemy as sa  # noqa: E402

from crm.deal import MEMO_ID_PROPERTY  # noqa: E402
from crm.http import CrmHttp, hubspot_token  # noqa: E402
from crm.hubspot import HubSpot, SyncOutcome, sync_approval  # noqa: E402
from db.crm_store import PgCrmStore  # noqa: E402
from db.engine import make_engine  # noqa: E402
from db.migrate import apply as migrate_apply  # noqa: E402

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TEST_DB_URL_ENV = "TEST_DATABASE_URL"
FIXTURES_DIR = _REPO / "tests" / "fixtures" / "hubspot"

PLANTED_CONTACT_NAME = "Jan de Vries"
PLANTED_CONTACT_EMAIL = "j.devries@gemeente.nl"
TODAY = datetime.now(tz=UTC).strftime("%Y-%m-%d")
TENDER_TITLE = f"[TEST] Tender Copilot live check {TODAY}"
BUYER_NAME = "Gemeente Voorbeeld"


# ---------------------------------------------------------------------------
# Recording transport
# ---------------------------------------------------------------------------


class RecordingTransport:
    """Wraps the real urllib transport and counts calls by (method, path)."""

    def __init__(self, real_transport: Any) -> None:
        self._real = real_transport
        self.calls: list[tuple[str, str]] = []
        # Captured responses: list of (method, path, status, body_dict)
        self.responses: list[tuple[str, str, int, Any]] = []

    def __call__(self, req: Any, timeout: float, max_bytes: int) -> tuple[int, Any, bytes]:
        import urllib.parse

        method = req.get_method()
        parsed = urllib.parse.urlsplit(req.full_url)
        path = parsed.path
        self.calls.append((method, path))
        result = self._real(req, timeout, max_bytes)
        status, headers, body = result
        try:
            body_obj = json.loads(body) if body else None
        except (ValueError, TypeError):
            body_obj = None
        self.responses.append((method, path, status, body_obj))
        return result

    def post_count(self) -> int:
        return sum(1 for m, _ in self.calls if m == "POST")

    def get_count(self) -> int:
        return sum(1 for m, _ in self.calls if m == "GET")

    def total(self) -> int:
        return len(self.calls)

    def reset(self) -> None:
        self.calls.clear()
        self.responses.clear()


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def get_test_db_url() -> str:
    url = os.environ.get(TEST_DB_URL_ENV)
    if not url:
        # Try the same Unix socket form that works locally
        url = "postgresql+psycopg:///tender_copilot_test"
        print(f"[warn] {TEST_DB_URL_ENV} not set; defaulting to {url}", file=sys.stderr)
    return url


def insert_test_data(engine: sa.engine.Engine) -> tuple[int, int, int]:
    """Insert tender, memo, contacts and approved approval.

    Returns (tender_id, memo_id, approval_id).
    """
    with engine.begin() as conn:
        # Tender
        tender_id = conn.execute(
            sa.text(
                """
                INSERT INTO tenders (
                    procedure_id, notice_id, title, buyer_name, country, status,
                    cpv_main, cpv_codes, deadline_at, deadline_has_time,
                    estimated_value, currency, tenderned_id
                ) VALUES (
                    :proc_id, :notice_id, :title, :buyer_name, 'NL', 'memo_ready',
                    '72000000', ARRAY['72000000'], :deadline, true,
                    125000.00, 'EUR', 'TN-2026-TEST-001'
                ) RETURNING id
                """
            ),
            {
                "proc_id": f"TC-LIVE-CHECK-{TODAY}",
                "notice_id": f"2026/S-TEST-{TODAY}",
                "title": TENDER_TITLE,
                "buyer_name": BUYER_NAME,
                "deadline": "2027-03-01T12:00:00+00:00",
            },
        ).scalar_one()

        # Contact (planted — must not appear in HubSpot properties)
        conn.execute(
            sa.text(
                """
                INSERT INTO contacts (tender_id, org_name, contact_name, email, phone, role)
                VALUES (:tid, :org, :name, :email, :phone, 'buyer')
                """
            ),
            {
                "tid": tender_id,
                "org": BUYER_NAME,
                "name": PLANTED_CONTACT_NAME,
                "email": PLANTED_CONTACT_EMAIL,
                "phone": "0612345678",
            },
        )

        # Memo
        memo_id = conn.execute(
            sa.text(
                """
                INSERT INTO memos (
                    tender_id, version, content, recommendation,
                    fit_score, fit_score_min, fit_score_max,
                    citations_total, citations_verified, prompt_version, is_current
                ) VALUES (
                    :tid, 1, '{}', 'bid',
                    75, 60, 90,
                    0, 0, 'memo_v1', true
                ) RETURNING id
                """
            ),
            {"tid": tender_id},
        ).scalar_one()

        # Approval (approved, crm_status pending)
        approval_id = conn.execute(
            sa.text(
                """
                INSERT INTO approvals (memo_id, decision, decided_by, crm_status)
                VALUES (:mid, 'approved', 'live-check-script', 'pending')
                RETURNING id
                """
            ),
            {"mid": memo_id},
        ).scalar_one()

    return tender_id, memo_id, approval_id


def reset_approval_to_pending(engine: sa.engine.Engine, approval_id: int) -> None:
    """Simulate a lost write: set crm_deal_id = NULL and crm_status = 'pending'."""
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE approvals SET crm_deal_id = NULL, crm_status = 'pending', "
                "crm_attempts = 0 WHERE id = :id"
            ),
            {"id": approval_id},
        )


def cleanup_test_data(engine: sa.engine.Engine, tender_id: int) -> None:
    """Remove test rows inserted by this script, in FK-safe order."""
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "DELETE FROM approvals WHERE memo_id IN "
                "(SELECT id FROM memos WHERE tender_id = :tid)"
            ),
            {"tid": tender_id},
        )
        conn.execute(
            sa.text("DELETE FROM memos WHERE tender_id = :tid"),
            {"tid": tender_id},
        )
        conn.execute(
            sa.text("DELETE FROM contacts WHERE tender_id = :tid"),
            {"tid": tender_id},
        )
        conn.execute(sa.text("DELETE FROM tenders WHERE id = :tid"), {"tid": tender_id})


# ---------------------------------------------------------------------------
# Fixture saving
# ---------------------------------------------------------------------------


def _strip_token(value: Any, token: str) -> None:
    """Check that the token does not appear in a serialized fixture body."""
    text = json.dumps(value)
    if token in text:
        raise RuntimeError("HUBSPOT_TOKEN value found in fixture body — refusing to save.")


def save_fixture(name: str, body: Any, token: str) -> None:
    """Save a fixture JSON file, dropping headers and checking for the token."""
    _strip_token(body, token)
    path = FIXTURES_DIR / name
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    print(f"  saved fixture: {path.relative_to(_REPO)}")


# ---------------------------------------------------------------------------
# Main check
# ---------------------------------------------------------------------------


def run(token: str) -> None:  # noqa: C901
    print("=" * 60)
    print("Tender Copilot CRM Live Check (C6)")
    print("=" * 60)

    # --- Step 1: DB setup ---
    db_url = get_test_db_url()
    print(f"\n[DB] Connecting to: {db_url}")
    engine = make_engine(db_url)

    print("[DB] Applying migrations...")
    # migrate.apply uses DATABASE_URL; pass engine directly
    names = migrate_apply(engine)
    if names:
        for n in names:
            print(f"  applied: {n}")
    else:
        print("  no pending migrations")

    # --- Step 2: Insert test data ---
    print(f"\n[DB] Inserting synthetic test data for {TODAY}...")
    # Clean up any stale test data first
    with engine.connect() as conn:
        stale = conn.execute(
            sa.text("SELECT id FROM tenders WHERE procedure_id = :pid"),
            {"pid": f"TC-LIVE-CHECK-{TODAY}"},
        ).scalar()
    if stale is not None:
        print(f"  cleaning up stale test tender id={stale}")
        cleanup_test_data(engine, stale)

    tender_id, memo_id, approval_id = insert_test_data(engine)
    print(f"  tender_id={tender_id}  memo_id={memo_id}  approval_id={approval_id}")
    print(f"  planted contact: {PLANTED_CONTACT_NAME!r} / {PLANTED_CONTACT_EMAIL!r}")

    # --- Real HTTP client with recording transport ---
    from crm.http import _urllib_transport  # noqa: PLC0415

    recorder = RecordingTransport(_urllib_transport)
    http = CrmHttp(token, transport=recorder)
    hs = HubSpot(http)
    store = PgCrmStore(engine)

    # -------------------------------------------------------------------
    # Run 1: CREATED
    # -------------------------------------------------------------------
    print("\n[Run 1] sync_approval → expect CREATED")
    recorder.reset()
    outcome1 = sync_approval(approval_id, store=store, hubspot=hs, domain=None)
    print(f"  outcome:   {outcome1}")
    assert outcome1 == SyncOutcome.CREATED, f"Expected CREATED, got {outcome1}"

    # Retrieve the deal id from the DB
    with engine.connect() as conn:
        row = conn.execute(
            sa.text("SELECT crm_deal_id, crm_status FROM approvals WHERE id = :id"),
            {"id": approval_id},
        ).one()
    deal_id = row.crm_deal_id
    print(f"  deal_id:   {deal_id}")
    posts, gets = recorder.post_count(), recorder.get_count()
    print(f"  requests:  {recorder.total()} (POST={posts}, GET={gets})")
    assert deal_id is not None, "deal_id should be set after CREATED"
    print("  PASS")

    # Save deal_created fixture
    created_resp_body = None
    for _m, _p, _s, _b in recorder.responses:
        if _m == "POST" and _s == 201:
            created_resp_body = _b
            break

    # -------------------------------------------------------------------
    # Run 2: ALREADY_CREATED, zero requests
    # -------------------------------------------------------------------
    print("\n[Run 2] sync_approval → expect ALREADY_CREATED, zero requests")
    recorder.reset()
    outcome2 = sync_approval(approval_id, store=store, hubspot=hs, domain=None)
    print(f"  outcome:   {outcome2}")
    print(f"  requests:  {recorder.total()}")
    assert outcome2 == SyncOutcome.ALREADY_CREATED, f"Expected ALREADY_CREATED, got {outcome2}"
    assert recorder.total() == 0, f"Expected 0 requests, got {recorder.total()}"
    print("  PASS")

    # -------------------------------------------------------------------
    # Run 3: RECOVERED (simulate lost write)
    # -------------------------------------------------------------------
    print(
        "\n[Run 3] reset row to pending"
        " → sync_approval → expect RECOVERED with same deal_id, zero POSTs"
    )
    reset_approval_to_pending(engine, approval_id)
    recorder.reset()
    outcome3 = sync_approval(approval_id, store=store, hubspot=hs, domain=None)
    print(f"  outcome:   {outcome3}")
    r3_posts, r3_gets = recorder.post_count(), recorder.get_count()
    print(f"  requests:  {recorder.total()} (POST={r3_posts}, GET={r3_gets})")

    with engine.connect() as conn:
        recovered_deal_id = conn.execute(
            sa.text("SELECT crm_deal_id FROM approvals WHERE id = :id"), {"id": approval_id}
        ).scalar()

    print(f"  recovered deal_id: {recovered_deal_id}")
    assert outcome3 == SyncOutcome.RECOVERED, f"Expected RECOVERED, got {outcome3}"
    assert recovered_deal_id == deal_id, (
        f"Expected same deal_id {deal_id!r}, got {recovered_deal_id!r}"
    )
    assert recorder.post_count() == 0, f"Expected 0 POSTs, got {recorder.post_count()}"
    print("  PASS")

    # -------------------------------------------------------------------
    # Run 4: Direct POST with same tc_memo_id → expect 4xx refusal
    # -------------------------------------------------------------------
    print("\n[Run 4] direct POST with same tc_memo_id → expect 4xx refusal")
    recorder.reset()
    dup_body: dict[str, Any] = {
        "properties": {
            "dealname": f"[TEST-DUP] {TENDER_TITLE} | {BUYER_NAME}",
            "pipeline": "default",
            "dealstage": "qualifiedtobuy",
            MEMO_ID_PROPERTY: str(memo_id),
        }
    }
    dup_resp = http.post("/crm/v3/objects/deals", dup_body)
    print(f"  status:    {dup_resp.status}")
    dup_category = None
    if isinstance(dup_resp.body, dict):
        dup_category = dup_resp.body.get("category") or dup_resp.body.get("subCategory")
    print(f"  category:  {dup_category}")
    assert 400 <= dup_resp.status < 500, f"Expected 4xx, got {dup_resp.status}"
    print(f"  PASS (4xx={dup_resp.status})")

    # Save error_409 fixture if 409, else error with actual status
    dup_fixture_name = "error_409_duplicate.json"
    if dup_resp.body is not None:
        save_fixture(dup_fixture_name, dup_resp.body, token)

    # -------------------------------------------------------------------
    # Read deal D back and verify properties
    # -------------------------------------------------------------------
    print(f"\n[Verify] Reading deal {deal_id} from HubSpot...")
    recorder.reset()

    # GET by HubSpot numeric id; request all our custom properties
    get_props = (
        "dealname,pipeline,dealstage,tc_memo_id,tc_tender_ref,"
        "tc_recommendation,tc_fit_score,amount,closedate,description"
    )
    get_resp = http.get(
        f"/crm/v3/objects/deals/{deal_id}",
        {"properties": get_props},
    )
    assert 200 <= get_resp.status < 300, f"GET deal returned {get_resp.status}"
    deal_props = get_resp.body.get("properties", {}) if isinstance(get_resp.body, dict) else {}

    print("  Deal properties:")
    for k, v in sorted(deal_props.items()):
        print(f"    {k}: {v!r}")

    # Check no planted contact value in any property
    all_props_text = json.dumps(deal_props)
    assert PLANTED_CONTACT_NAME not in all_props_text, (
        f"Planted contact name {PLANTED_CONTACT_NAME!r} found in deal properties!"
    )
    assert PLANTED_CONTACT_EMAIL not in all_props_text, (
        f"Planted contact email {PLANTED_CONTACT_EMAIL!r} found in deal properties!"
    )
    print(
        f"  No planted contact value"
        f" ({PLANTED_CONTACT_NAME!r} / {PLANTED_CONTACT_EMAIL!r}) in properties: PASS"
    )

    # Save deal_read fixture
    if get_resp.body is not None:
        save_fixture("deal_read.json", get_resp.body, token)

    # -------------------------------------------------------------------
    # Save all captured responses as fixtures (replace hand-written ones)
    # -------------------------------------------------------------------
    print("\n[Fixtures] Saving real API responses to tests/fixtures/hubspot/...")

    # Re-do account info and pipeline GET to get real responses for fixtures
    recorder.reset()
    acct_resp = http.get("/account-info/v3/details")
    portal_id = ""
    account_type = ""
    if isinstance(acct_resp.body, dict):
        portal_id = str(acct_resp.body.get("portalId", ""))
        account_type = str(acct_resp.body.get("accountType", ""))
        save_fixture("account_info.json", acct_resp.body, token)

    pipeline_resp = http.get("/crm/v3/pipelines/deals/default")
    if pipeline_resp.body is not None:
        save_fixture("pipeline_default.json", pipeline_resp.body, token)

    # Property responses
    for prop_name in ("tc_memo_id", "tc_tender_ref", "tc_recommendation", "tc_fit_score"):
        p_resp = http.get(f"/crm/v3/properties/deals/{prop_name}")
        if p_resp.body is not None:
            save_fixture(f"property_{prop_name}.json", p_resp.body, token)

    # Property group
    recorder.reset()
    # We'll query the group by getting properties and finding group info
    # Actually, there's no GET for a single group by name in the HubSpot API we care about.
    # Keep the existing fixture or save a minimal real one.
    # Let's try GET /crm/v3/properties/deals/groups/tender_copilot
    group_resp = http.get("/crm/v3/properties/deals/groups/tender_copilot")
    if group_resp.status == 200 and group_resp.body is not None:
        save_fixture("property_group_tender_copilot.json", group_resp.body, token)
    else:
        print(f"  skipping group fixture (status={group_resp.status})")

    # Save deal_created if we have it
    if created_resp_body is not None:
        save_fixture("deal_created.json", created_resp_body, token)

    # -------------------------------------------------------------------
    # Summary
    # -------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("SUMMARY")
    print("=" * 60)
    print(f"  portalId:    {portal_id}")
    print(f"  accountType: {account_type}")
    print(f"  deal_id (D): {deal_id}")
    print(f"  Run 1: {outcome1} (CREATED)")
    print(f"  Run 2: {outcome2} (ALREADY_CREATED, 0 requests)")
    print(f"  Run 3: {outcome3} (RECOVERED, 0 POSTs)")
    print(f"  Run 4: status={dup_resp.status} category={dup_category} (4xx refusal)")
    print("  Planted contact check: PASS (no PII in deal properties)")
    print("=" * 60)
    print(f"\nDeal D ({deal_id}) left in HubSpot as evidence.")
    print("All 4 runs PASSED.")

    # Cleanup test data from DB (keep deal in HubSpot)
    print("\n[DB] Cleaning up test data...")
    cleanup_test_data(engine, tender_id)
    print("  Done.")

    engine.dispose()


def main() -> int:
    token = hubspot_token()
    if not token:
        print("HUBSPOT_TOKEN is not set; cannot run live check.", file=sys.stderr)
        return 2

    try:
        run(token)
    except AssertionError as exc:
        print(f"\nFAIL: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"\nERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        import traceback

        traceback.print_exc()
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
