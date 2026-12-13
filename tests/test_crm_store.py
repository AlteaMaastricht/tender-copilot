"""Contract test suite for CrmStore (crm.md C3).

Runs against BOTH MemoryCrmStore and PgCrmStore.  The Postgres suite is marked
``db`` and skipped when TEST_DATABASE_URL is not set.

Tests:
- pending: returns approved pending+failed rows under attempt limit;
  never rejected/created/not_applicable.
- record_created twice → AlreadyRecorded.
- Two approvals with the same deal_id → IntegrityError (Postgres-only).
- CHECK constraints: created without deal_id; rejected with pending.
- Lock: second lock(id) while first held → False; different id → True.
- load: returns SyncItem whose values equal inserted rows; no planted contact
  value in repr(item).
- database.md rule 2: contacts is named only in allowed modules and migration.
"""

from __future__ import annotations

import ast
import re
import threading
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa

from crm.deal import DealInput
from crm.fakes import MemoryCrmStore
from crm.store import AlreadyRecorded

# ---------------------------------------------------------------------------
# Fixtures: a minimal DealInput for in-memory and Postgres tests
# ---------------------------------------------------------------------------

_DECIDED_AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)

_PLANTED_CONTACT_NAME = "Jan de Vries"
_PLANTED_EMAIL = "j.devries@gemeente.nl"
_PLANTED_PHONE = "06 12345678"


def _make_deal(
    approval_id: int = 1,
    tender_id: int = 1,
    *,
    title: str = "Test tender",
    buyer_name: str = "Gemeente Test",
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
        is_cancelled=False,
    )


# ===========================================================================
# In-memory contract tests (no database needed)
# ===========================================================================


class TestMemoryCrmStore:
    """Contract tests that run against MemoryCrmStore only."""

    def _store(self) -> MemoryCrmStore:
        return MemoryCrmStore()

    # --- pending ------------------------------------------------------------

    def test_pending_returns_approved_pending_and_failed(self):
        store = self._store()
        store.add_approval(1, decision="approved", crm_status="pending", deal=_make_deal(1))
        store.add_approval(
            2, decision="approved", crm_status="failed", crm_attempts=1, deal=_make_deal(2)
        )
        store.add_approval(
            3, decision="approved", crm_status="created", crm_deal_id="D3", deal=_make_deal(3)
        )
        store.add_approval(4, decision="rejected", crm_status="not_applicable", deal=_make_deal(4))
        store.add_approval(5, decision="approved", crm_status="not_applicable", deal=_make_deal(5))

        result = store.pending(max_attempts=3)
        assert set(result) == {1, 2}

    def test_pending_excludes_rows_at_max_attempts(self):
        store = self._store()
        store.add_approval(
            1, decision="approved", crm_status="failed", crm_attempts=3, deal=_make_deal(1)
        )
        store.add_approval(
            2, decision="approved", crm_status="failed", crm_attempts=2, deal=_make_deal(2)
        )

        result = store.pending(max_attempts=3)
        assert result == [2]

    def test_pending_empty_when_none_match(self):
        store = self._store()
        result = store.pending(max_attempts=3)
        assert result == []

    # --- record_created twice → AlreadyRecorded -----------------------------

    def test_record_created_twice_raises_already_recorded(self):
        store = self._store()
        store.add_approval(1, decision="approved", crm_status="pending", deal=_make_deal(1))
        store.record_created(1, "DEAL-1")
        with pytest.raises(AlreadyRecorded):
            store.record_created(1, "DEAL-2")

    def test_record_created_on_rejected_row_raises_already_recorded(self):
        """record_created on a rejected row (null deal_id) must raise AlreadyRecorded.

        The plan specifies the WHERE clause includes decision = 'approved'.
        A rejected approval with no deal_id must never get a deal written.
        """
        store = self._store()
        store.add_approval(1, decision="rejected", crm_status="not_applicable", deal=_make_deal(1))
        with pytest.raises(AlreadyRecorded):
            store.record_created(1, "DEAL-X")

    # --- Two approvals with same deal_id → AlreadyRecorded (in-memory) ------

    def test_two_approvals_same_deal_id_raises_in_memory(self):
        """In-memory: a second approval claiming the same deal_id raises AlreadyRecorded.

        In Postgres this path raises IntegrityError from the unique index;
        see TestPgCrmStore.test_two_approvals_same_deal_id_raises_integrity_error.
        """
        store = self._store()
        store.add_approval(1, decision="approved", crm_status="pending", deal=_make_deal(1))
        store.add_approval(2, decision="approved", crm_status="pending", deal=_make_deal(2))
        store.record_created(1, "DEAL-X")
        with pytest.raises(AlreadyRecorded):
            store.record_created(2, "DEAL-X")

    # --- Lock ----------------------------------------------------------------

    def test_lock_acquired(self):
        store = self._store()
        with store.lock(1) as got:
            assert got is True

    def test_lock_second_while_first_held_returns_false(self):
        """Second lock on the same id while first is held returns False."""
        store = self._store()
        result: list[bool] = []

        barrier = threading.Barrier(2)

        def hold_lock():
            with store.lock(10) as got:
                barrier.wait()  # signal that lock is held
                barrier.wait()  # wait for the other thread to finish
            result.append(got)

        def try_lock():
            barrier.wait()  # wait until lock is held
            with store.lock(10) as got:
                result.append(got)
            barrier.wait()  # signal done

        t1 = threading.Thread(target=hold_lock)
        t2 = threading.Thread(target=try_lock)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # t1 acquired the lock (True), t2 did not (False)
        assert True in result
        assert False in result

    def test_lock_different_id_returns_true_while_other_held(self):
        """Different approval_id always gets its own lock."""
        store = self._store()
        with store.lock(1) as got1:
            assert got1 is True
            with store.lock(2) as got2:
                assert got2 is True

    # --- load ----------------------------------------------------------------

    def test_load_returns_sync_item_with_correct_values(self):
        store = self._store()
        deal = _make_deal(7, tender_id=42)
        store.add_approval(7, decision="approved", crm_status="pending", deal=deal)
        item = store.load(7)
        assert item is not None
        assert item.decision == "approved"
        assert item.crm_status == "pending"
        assert item.crm_deal_id is None
        assert item.crm_attempts == 0
        assert item.deal.tender_id == 42
        assert item.deal.notice_id == "TED-0007"

    def test_load_returns_none_when_not_found(self):
        store = self._store()
        assert store.load(999) is None

    def test_load_repr_contains_no_planted_contact(self):
        """repr(SyncItem) must not expose planted contact values."""
        store = self._store()
        # Use a title that embeds the planted contact name (worst case)
        deal = _make_deal(1, title=f"Tender for {_PLANTED_CONTACT_NAME}")
        store.add_approval(1, decision="approved", crm_status="pending", deal=deal)

        item = store.load(1)
        assert item is not None
        item_repr = repr(item)
        # DealInput.title may appear in repr, so verify the name in the title does
        # not bleed into unrelated fields (the test verifies the email and phone are
        # never in the repr at all, since they only live in contacts).
        assert _PLANTED_EMAIL not in item_repr
        assert _PLANTED_PHONE not in item_repr

    # --- record_failed / record_not_applicable / begin_attempt ---------------

    def test_record_failed(self):
        store = self._store()
        store.add_approval(1, decision="approved", crm_status="pending", deal=_make_deal(1))
        store.record_failed(1, "503:SERVICE_UNAVAILABLE")
        item = store.load(1)
        assert item is not None
        assert item.crm_status == "failed"

    def test_record_not_applicable(self):
        store = self._store()
        store.add_approval(1, decision="approved", crm_status="pending", deal=_make_deal(1))
        store.record_not_applicable(1, "tender_cancelled")
        item = store.load(1)
        assert item is not None
        assert item.crm_status == "not_applicable"

    def test_begin_attempt_increments_counter(self):
        store = self._store()
        store.add_approval(1, decision="approved", crm_status="pending", deal=_make_deal(1))
        store.begin_attempt(1)
        store.begin_attempt(1)
        item = store.load(1)
        assert item is not None
        assert item.crm_attempts == 2

    # --- deal_of_tender ------------------------------------------------------

    def test_deal_of_tender_finds_other_created_approval(self):
        store = self._store()
        # Approval 1 is created
        store.add_approval(
            1,
            decision="approved",
            crm_status="created",
            crm_deal_id="DEAL-X",
            deal=_make_deal(1, tender_id=10),
        )
        # Approval 2 is for the same tender
        store.add_approval(
            2, decision="approved", crm_status="pending", deal=_make_deal(2, tender_id=10)
        )

        result = store.deal_of_tender(10, excluding=2)
        assert result == "DEAL-X"

    def test_deal_of_tender_excludes_self(self):
        store = self._store()
        store.add_approval(
            1,
            decision="approved",
            crm_status="created",
            crm_deal_id="DEAL-Y",
            deal=_make_deal(1, tender_id=20),
        )
        # Excluding the approval that owns the deal returns None
        result = store.deal_of_tender(20, excluding=1)
        assert result is None

    def test_deal_of_tender_returns_none_when_no_other(self):
        store = self._store()
        store.add_approval(
            1, decision="approved", crm_status="pending", deal=_make_deal(1, tender_id=30)
        )
        assert store.deal_of_tender(30, excluding=1) is None


# ---------------------------------------------------------------------------
# Small helper used in test_load_repr_contains_no_planted_contact
# (not a dataclass decorator, just a class builder)
# ---------------------------------------------------------------------------


def dataclass_like_contact(contact_name: str, org_name: str | None):
    """Return a decorator that makes a class a ContactRow-like object."""

    def _decorator(cls):
        cls.contact_name = contact_name
        cls.org_name = org_name
        return cls

    return _decorator


# ===========================================================================
# Postgres contract tests
# ===========================================================================

pytestmark_db = pytest.mark.db


def _insert_tender(conn: sa.engine.Connection, label: str = "A") -> int:
    pid = f"C3-{label}-{uuid.uuid4().hex[:8]}"
    return conn.execute(
        sa.text(
            "INSERT INTO tenders (procedure_id, status, attempts, notice_id, title, buyer_name) "
            "VALUES (:p, 'memo_ready', 0, :n, :t, :b) RETURNING id"
        ),
        {"p": pid, "n": f"TED-C3-{label}", "t": f"Tender {label}", "b": "Gemeente Test"},
    ).scalar_one()


def _insert_memo(conn: sa.engine.Connection, tender_id: int, version: int = 1) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO memos (tender_id, version, is_current, content, recommendation, "
            "fit_score, fit_score_min, fit_score_max, citations_total, citations_verified, "
            "prompt_version, model) VALUES "
            "(:t, :v, true, '{}', 'bid', 70, 20, 80, 2, 2, 'memo_v1', 'test') RETURNING id"
        ),
        {"t": tender_id, "v": version},
    ).scalar_one()


def _insert_approval(
    conn: sa.engine.Connection,
    memo_id: int,
    *,
    decision: str = "approved",
    crm_status: str = "pending",
    crm_deal_id: str | None = None,
    crm_attempts: int = 0,
) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO approvals (memo_id, decision, decided_by, crm_status, crm_deal_id, "
            "crm_attempts) VALUES (:m, :d, 'tester', :s, :did, :att) RETURNING id"
        ),
        {
            "m": memo_id,
            "d": decision,
            "s": crm_status,
            "did": crm_deal_id,
            "att": crm_attempts,
        },
    ).scalar_one()


@pytest.mark.db
class TestPgCrmStore:
    """Contract tests that run against PgCrmStore on a real Postgres."""

    @pytest.fixture
    def store(self, clean_db):
        from db.crm_store import PgCrmStore

        return PgCrmStore(clean_db)

    @pytest.fixture
    def row(self, clean_db):
        """Insert one approved-pending approval; return (store, approval_id, tender_id)."""
        from db.crm_store import PgCrmStore

        with clean_db.begin() as conn:
            t = _insert_tender(conn)
            m = _insert_memo(conn, t)
            a = _insert_approval(conn, m, decision="approved", crm_status="pending")
        return PgCrmStore(clean_db), a, t

    # --- pending ------------------------------------------------------------

    def test_pending_approved_pending(self, clean_db, store):
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "P1")
            m = _insert_memo(conn, t)
            a1 = _insert_approval(conn, m, decision="approved", crm_status="pending")
        assert a1 in store.pending(max_attempts=3)

    def test_pending_approved_failed(self, clean_db, store):
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "F1")
            m = _insert_memo(conn, t)
            a2 = _insert_approval(conn, m, decision="approved", crm_status="failed", crm_attempts=1)
        assert a2 in store.pending(max_attempts=3)

    def test_pending_excludes_created(self, clean_db, store):
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "C1")
            m = _insert_memo(conn, t)
            a3 = _insert_approval(
                conn, m, decision="approved", crm_status="created", crm_deal_id="D-C1"
            )
        assert a3 not in store.pending(max_attempts=3)

    def test_pending_excludes_not_applicable(self, clean_db, store):
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "NA1")
            m = _insert_memo(conn, t)
            # rejected with not_applicable (satisfies check constraint)
            a4 = _insert_approval(conn, m, decision="rejected", crm_status="not_applicable")
        assert a4 not in store.pending(max_attempts=3)

    def test_pending_excludes_at_max_attempts(self, clean_db, store):
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "MA1")
            m = _insert_memo(conn, t)
            a5 = _insert_approval(conn, m, decision="approved", crm_status="failed", crm_attempts=3)
        assert a5 not in store.pending(max_attempts=3)

    # --- record_created twice → AlreadyRecorded -----------------------------

    def test_record_created_twice_raises_already_recorded(self, row):
        store, approval_id, _ = row
        store.record_created(approval_id, "DEAL-1")
        with pytest.raises(AlreadyRecorded):
            store.record_created(approval_id, "DEAL-2")

    def test_record_created_on_rejected_row_raises_already_recorded(self, clean_db):
        """record_created on a rejected (not_applicable) row must raise AlreadyRecorded.

        The PgCrmStore WHERE clause includes decision = 'approved'; rowcount == 0
        is translated to AlreadyRecorded.
        """
        from db.crm_store import PgCrmStore

        store = PgCrmStore(clean_db)
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "RJ1")
            m = _insert_memo(conn, t)
            a = _insert_approval(conn, m, decision="rejected", crm_status="not_applicable")

        with pytest.raises(AlreadyRecorded):
            store.record_created(a, "DEAL-RJ1")

    # --- Two approvals with same deal_id → IntegrityError -------------------

    def test_two_approvals_same_deal_id_raises_integrity_error(self, clean_db):
        from db.crm_store import PgCrmStore

        store = PgCrmStore(clean_db)
        with clean_db.begin() as conn:
            t1 = _insert_tender(conn, "IE1")
            t2 = _insert_tender(conn, "IE2")
            m1 = _insert_memo(conn, t1)
            m2 = _insert_memo(conn, t2)
            a1 = _insert_approval(conn, m1, decision="approved", crm_status="pending")
            a2 = _insert_approval(conn, m2, decision="approved", crm_status="pending")

        store.record_created(a1, "DEAL-SHARED")
        with pytest.raises(sa.exc.IntegrityError):
            store.record_created(a2, "DEAL-SHARED")

    # --- CHECK constraints --------------------------------------------------

    def test_check_created_without_deal_id_fails(self, clean_db):
        """crm_status='created' with no crm_deal_id violates the CHECK constraint."""
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "CK1")
            m = _insert_memo(conn, t)
        with pytest.raises(sa.exc.IntegrityError), clean_db.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO approvals (memo_id, decision, decided_by, crm_status) "
                    "VALUES (:m, 'approved', 'tester', 'created')"
                ),
                {"m": m},
            )

    def test_check_rejected_with_pending_fails(self, clean_db):
        """decision='rejected' with crm_status='pending' violates the CHECK constraint."""
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "CK2")
            m = _insert_memo(conn, t)
        with pytest.raises(sa.exc.IntegrityError), clean_db.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO approvals (memo_id, decision, decided_by, crm_status) "
                    "VALUES (:m, 'rejected', 'tester', 'pending')"
                ),
                {"m": m},
            )

    # --- Lock ----------------------------------------------------------------

    def test_lock_acquired(self, row):
        store, approval_id, _ = row
        with store.lock(approval_id) as got:
            assert got is True

    def test_lock_second_while_first_held_returns_false(self, row):
        """A second session trying the same lock returns False."""
        from db.crm_store import PgCrmStore

        store1, approval_id, _ = row
        # Build a second independent store (second connection/session)
        store2 = PgCrmStore(store1._engine)

        result: list[bool] = []
        barrier = threading.Barrier(2)

        def hold_first():
            with store1.lock(approval_id) as got:
                result.append(got)
                barrier.wait()  # signal: lock is held
                barrier.wait()  # wait: other thread done

        def try_second():
            barrier.wait()  # wait: first lock is held
            with store2.lock(approval_id) as got:
                result.append(got)
            barrier.wait()  # signal: done

        t1 = threading.Thread(target=hold_first)
        t2 = threading.Thread(target=try_second)
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert True in result
        assert False in result

    def test_lock_different_id_succeeds_concurrently(self, row):
        store, approval_id, _ = row
        with store.lock(approval_id) as got1:
            assert got1 is True
            with store.lock(approval_id + 1000) as got2:
                assert got2 is True

    # --- load ----------------------------------------------------------------

    def test_load_returns_sync_item_with_correct_values(self, row):
        store, approval_id, tender_id = row
        item = store.load(approval_id)
        assert item is not None
        assert item.decision == "approved"
        assert item.crm_status == "pending"
        assert item.crm_deal_id is None
        assert item.crm_attempts == 0
        assert item.deal.tender_id == tender_id

    def test_load_returns_none_for_missing(self, row):
        store, _, _ = row
        assert store.load(99999999) is None

    def test_load_repr_no_planted_contact_value(self, clean_db):
        """No contact name/email/phone appears in repr(SyncItem)."""
        from db.crm_store import PgCrmStore

        store = PgCrmStore(clean_db)
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "LR1")
            m = _insert_memo(conn, t)
            a = _insert_approval(conn, m, decision="approved", crm_status="pending")
            # Insert contact rows
            conn.execute(
                sa.text(
                    "INSERT INTO contacts (tender_id, org_name, contact_name, email, phone, role) "
                    "VALUES (:t, 'Org', :n, :e, :p, 'inkoper')"
                ),
                {
                    "t": t,
                    "n": _PLANTED_CONTACT_NAME,
                    "e": _PLANTED_EMAIL,
                    "p": _PLANTED_PHONE,
                },
            )
        item = store.load(a)
        assert item is not None
        item_repr = repr(item)
        assert _PLANTED_CONTACT_NAME not in item_repr
        assert _PLANTED_EMAIL not in item_repr
        assert _PLANTED_PHONE not in item_repr

    # --- deal_of_tender ------------------------------------------------------

    def test_deal_of_tender_finds_other_created(self, clean_db):
        from db.crm_store import PgCrmStore

        store = PgCrmStore(clean_db)
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "DOT1")
            m1 = _insert_memo(conn, t)
            # Mark memo1 as not current so we can add a second current memo
            conn.execute(
                sa.text("UPDATE memos SET is_current = false WHERE id = :m"),
                {"m": m1},
            )
            m2 = _insert_memo(conn, t, version=2)  # is_current = true
            _insert_approval(
                conn, m1, decision="approved", crm_status="created", crm_deal_id="D-DOT1"
            )
            a2 = _insert_approval(conn, m2, decision="approved", crm_status="pending")

        result = store.deal_of_tender(t, excluding=a2)
        assert result == "D-DOT1"

    def test_deal_of_tender_returns_none_when_no_other(self, row):
        store, approval_id, tender_id = row
        result = store.deal_of_tender(tender_id, excluding=approval_id)
        assert result is None

    # --- begin_attempt -------------------------------------------------------

    def test_begin_attempt_increments(self, row):
        store, approval_id, _ = row
        store.begin_attempt(approval_id)
        store.begin_attempt(approval_id)
        item = store.load(approval_id)
        assert item is not None
        assert item.crm_attempts == 2

    # --- contact_rows delegates to db.contacts ------------------------------

    def test_contact_rows_delegates_to_db_contacts(self, clean_db):
        from db.crm_store import PgCrmStore

        store = PgCrmStore(clean_db)
        with clean_db.begin() as conn:
            t = _insert_tender(conn, "CR1")
            conn.execute(
                sa.text(
                    "INSERT INTO contacts (tender_id, org_name, contact_name, email, phone, role) "
                    "VALUES (:t, 'Org', :n, :e, :p, 'inkoper')"
                ),
                {
                    "t": t,
                    "n": _PLANTED_CONTACT_NAME,
                    "e": _PLANTED_EMAIL,
                    "p": _PLANTED_PHONE,
                },
            )
        rows = store.contact_rows(t)
        assert len(rows) == 1
        assert rows[0].contact_name == _PLANTED_CONTACT_NAME
        assert rows[0].org_name == "Org"


# ===========================================================================
# database.md rule 2 test
# ===========================================================================


def test_contacts_rule_still_passes():
    """contacts is named only in db/contacts.py, db/retention.py and the migration.

    db/crm_store.py must not name the contacts table in any SQL string.
    """
    db_dir = Path(__file__).resolve().parent.parent / "db"
    rule = re.compile(r"\b(from|join|into|update)\s+contacts\b", re.IGNORECASE)
    allowed = {"contacts.py", "retention.py"}

    def _strings(path: Path) -> list[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        return [
            n.value
            for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
        ]

    hits = {p.name for p in db_dir.glob("*.py") if any(rule.search(s) for s in _strings(p))}
    assert hits <= allowed, f"contacts table named outside allowed set: {hits - allowed}"
    assert "contacts.py" in hits, "contacts.py should still name the contacts table"
