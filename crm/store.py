"""CrmStore protocol and shared types (crm.md C3).

SQL lives only in db/crm_store.py (database.md rule 1). This module defines
the shared protocol so crm/ can depend on a store without importing SQLAlchemy.

Privacy: contact_rows delegates to db.contacts.contact_rows so that the
contacts table is never named here (database.md rule 2).
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Protocol

from crm.deal import DealInput
from llm.redact import ContactRow

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AlreadyRecorded(Exception):
    """Raised by record_created when the row already has a crm_deal_id.

    This means a concurrent writer committed the deal id first.  The caller
    should treat the row as ALREADY_CREATED.
    """


# ---------------------------------------------------------------------------
# SyncItem
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SyncItem:
    """Everything a single sync attempt needs; returned by CrmStore.load."""

    decision: str
    crm_status: str
    crm_deal_id: str | None
    crm_attempts: int
    deal: DealInput


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


class CrmStore(Protocol):
    """Read/write interface over the approvals table for the CRM sync.

    SQL implementations live in db/crm_store.py; the in-memory test double
    lives in crm/fakes.py.  One contract test suite (tests/test_crm_store.py)
    runs against both.
    """

    def lock(self, approval_id: int) -> AbstractContextManager[bool]:
        """Context manager that yields True when the advisory lock is obtained.

        The lock is per-approval and held for the duration of the ``with``
        block.  A second lock(id) while the first is held yields False.  A
        lock on a different id always succeeds.

        Implementation uses pg_try_advisory_lock(hashtext('crm'), approval_id)
        in Postgres; uses a threading.Lock in the in-memory fake.
        """
        ...

    def load(self, approval_id: int) -> SyncItem | None:
        """Return the SyncItem for one approval row, or None when not found.

        One SELECT over approvals JOIN memos JOIN tenders.  Named columns
        only; never reads contacts, tenderned_detail, raw_notice, eforms_gt
        or memos.content (database.md rule 2, crm.md fixed rule 7).
        """
        ...

    def contact_rows(self, tender_id: int) -> Sequence[ContactRow]:
        """Return the name rows for a tender, for Redactor construction.

        Delegates to db.contacts.contact_rows so that the contacts table is
        named only in the allowed modules (database.md rule 2).
        """
        ...

    def deal_of_tender(self, tender_id: int, *, excluding: int) -> str | None:
        """Return the crm_deal_id of another 'created' approval for this tender.

        Returns None when no such row exists.  CR2: one deal per tender.
        """
        ...

    def begin_attempt(self, approval_id: int) -> None:
        """Increment crm_attempts and set crm_updated_at = now()."""
        ...

    def record_created(self, approval_id: int, deal_id: str) -> None:
        """Set crm_status = 'created', crm_deal_id = deal_id, crm_updated_at = now().

        Only when decision = 'approved' AND crm_deal_id IS NULL (conditional
        update).  Raises AlreadyRecorded when the row already has a deal id.
        """
        ...

    def record_failed(self, approval_id: int, error: str) -> None:
        """Set crm_status = 'failed', crm_error = error, crm_updated_at = now()."""
        ...

    def record_not_applicable(self, approval_id: int, reason: str) -> None:
        """Set crm_status = 'not_applicable', crm_error = reason, crm_updated_at = now()."""
        ...

    def pending(self, max_attempts: int) -> list[int]:
        """Return approval_ids eligible for a sync attempt.

        Criteria: decision = 'approved', crm_status IN ('pending', 'failed'),
        crm_attempts < max_attempts.
        """
        ...


# Re-export so callers can import everything from crm.store.
__all__ = [
    "AlreadyRecorded",
    "CrmStore",
    "SyncItem",
]
