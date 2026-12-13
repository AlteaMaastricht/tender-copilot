"""In-memory CrmStore implementation for tests (crm.md C3).

MemoryCrmStore holds its state in plain Python dicts and uses a threading.Lock
per approval id.  It is not thread-safe beyond the per-id lock semantics that
the contract tests require.

No SQL, no SQLAlchemy.  Contact rows are injected at construction time so tests
can plant values without a database.
"""

from __future__ import annotations

import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from crm.deal import DealInput
from crm.store import AlreadyRecorded, SyncItem
from llm.redact import ContactRow

# ---------------------------------------------------------------------------
# _ApprovalState: internal storage for one approvals row
# ---------------------------------------------------------------------------


@dataclass
class _ApprovalState:
    decision: str
    crm_status: str
    crm_deal_id: str | None
    crm_error: str | None
    crm_attempts: int
    deal: DealInput


# ---------------------------------------------------------------------------
# MemoryCrmStore
# ---------------------------------------------------------------------------


class MemoryCrmStore:
    """In-memory implementation of CrmStore for tests.

    Usage::

        store = MemoryCrmStore()
        store.add_approval(1, decision="approved", crm_status="pending", deal=di)
        store.add_contacts(tender_id=1, rows=[...])
    """

    def __init__(self) -> None:
        # approval_id -> _ApprovalState
        self._approvals: dict[int, _ApprovalState] = {}
        # tender_id -> list[ContactRow]
        self._contacts: dict[int, list[ContactRow]] = {}
        # deal_id -> approval_id  (for unique constraint simulation)
        self._deal_ids: dict[str, int] = {}
        # per-approval locks
        self._locks: dict[int, threading.Lock] = {}
        # tracks which approval ids currently hold a lock (by thread)
        self._held: dict[int, threading.Lock] = {}
        self._global_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Test-setup helpers (not part of the protocol)
    # ------------------------------------------------------------------

    def add_approval(
        self,
        approval_id: int,
        *,
        decision: str,
        crm_status: str,
        deal: DealInput,
        crm_deal_id: str | None = None,
        crm_error: str | None = None,
        crm_attempts: int = 0,
    ) -> None:
        """Register an approval row for use in tests."""
        with self._global_lock:
            self._approvals[approval_id] = _ApprovalState(
                decision=decision,
                crm_status=crm_status,
                crm_deal_id=crm_deal_id,
                crm_error=crm_error,
                crm_attempts=crm_attempts,
                deal=deal,
            )
            if crm_deal_id is not None:
                self._deal_ids[crm_deal_id] = approval_id

    def add_contacts(self, tender_id: int, rows: Sequence[ContactRow]) -> None:
        """Register contact rows for a tender."""
        self._contacts[tender_id] = list(rows)

    # ------------------------------------------------------------------
    # lock
    # ------------------------------------------------------------------

    @contextmanager
    def lock(self, approval_id: int) -> Generator[bool, None, None]:
        """Per-approval non-reentrant lock.

        A second lock(id) in the same thread while the first is held will
        deadlock.  In tests, the second lock is taken in a different thread.
        Yields True when acquired, False when already held.
        """
        with self._global_lock:
            if approval_id not in self._locks:
                self._locks[approval_id] = threading.Lock()
            lock = self._locks[approval_id]

        got = lock.acquire(blocking=False)
        try:
            yield got
        finally:
            if got:
                lock.release()

    # ------------------------------------------------------------------
    # load
    # ------------------------------------------------------------------

    def load(self, approval_id: int) -> SyncItem | None:
        with self._global_lock:
            state = self._approvals.get(approval_id)
        if state is None:
            return None
        return SyncItem(
            decision=state.decision,
            crm_status=state.crm_status,
            crm_deal_id=state.crm_deal_id,
            crm_attempts=state.crm_attempts,
            deal=state.deal,
        )

    # ------------------------------------------------------------------
    # contact_rows
    # ------------------------------------------------------------------

    def contact_rows(self, tender_id: int) -> Sequence[ContactRow]:
        return list(self._contacts.get(tender_id, []))

    # ------------------------------------------------------------------
    # deal_of_tender
    # ------------------------------------------------------------------

    def deal_of_tender(self, tender_id: int, *, excluding: int) -> str | None:
        with self._global_lock:
            for appr_id, state in self._approvals.items():
                if (
                    appr_id != excluding
                    and state.crm_status == "created"
                    and state.crm_deal_id is not None
                    and state.deal.tender_id == tender_id
                ):
                    return state.crm_deal_id
        return None

    # ------------------------------------------------------------------
    # begin_attempt
    # ------------------------------------------------------------------

    def begin_attempt(self, approval_id: int) -> None:
        with self._global_lock:
            state = self._approvals[approval_id]
            state.crm_attempts += 1

    # ------------------------------------------------------------------
    # record_created
    # ------------------------------------------------------------------

    def record_created(self, approval_id: int, deal_id: str) -> None:
        """Raises AlreadyRecorded if crm_deal_id is already set or decision != 'approved'.

        Mirrors the PgCrmStore WHERE clause:
        ``decision = 'approved' AND crm_deal_id IS NULL``.

        Note: the unique-index IntegrityError path (two different approvals
        racing to set the same deal_id) is Postgres-only; the in-memory store
        raises AlreadyRecorded instead, which the caller in C4 handles equally.
        """
        with self._global_lock:
            state = self._approvals[approval_id]
            if state.decision != "approved":
                raise AlreadyRecorded(
                    f"approval {approval_id} has decision {state.decision!r}, not 'approved'"
                )
            if state.crm_deal_id is not None:
                raise AlreadyRecorded(
                    f"approval {approval_id} already has deal id {state.crm_deal_id!r}"
                )
            # If another approval already has this deal_id, raise AlreadyRecorded.
            # (In Postgres this would be an IntegrityError from the unique index.)
            if deal_id in self._deal_ids and self._deal_ids[deal_id] != approval_id:
                raise AlreadyRecorded(
                    f"deal id {deal_id!r} already claimed by approval {self._deal_ids[deal_id]}"
                )
            state.crm_status = "created"
            state.crm_deal_id = deal_id
            self._deal_ids[deal_id] = approval_id

    # ------------------------------------------------------------------
    # record_failed
    # ------------------------------------------------------------------

    def record_failed(self, approval_id: int, error: str) -> None:
        with self._global_lock:
            state = self._approvals[approval_id]
            state.crm_status = "failed"
            state.crm_error = error

    # ------------------------------------------------------------------
    # record_not_applicable
    # ------------------------------------------------------------------

    def record_not_applicable(self, approval_id: int, reason: str) -> None:
        with self._global_lock:
            state = self._approvals[approval_id]
            state.crm_status = "not_applicable"
            state.crm_error = reason

    # ------------------------------------------------------------------
    # pending
    # ------------------------------------------------------------------

    def pending(self, max_attempts: int) -> list[int]:
        with self._global_lock:
            return sorted(
                appr_id
                for appr_id, state in self._approvals.items()
                if (
                    state.decision == "approved"
                    and state.crm_status in ("pending", "failed")
                    and state.crm_attempts < max_attempts
                )
            )


__all__ = ["MemoryCrmStore"]
