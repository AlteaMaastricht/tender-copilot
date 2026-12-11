"""The approval insert for the UI database mode (ui_db.md UD3).

A decision runs in one transaction that first locks the tender row (`FOR UPDATE`), so two tabs
deciding one tender are serialised. The unique `memo_id` on `approvals` is the backstop.
`insert_approval` is the only INSERT reachable from `app/`. No contact data is read here.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import sqlalchemy as sa

from db.ui_store import DatabaseUnavailable


class ApprovalExists(Exception):
    """An approvals row already exists for this memo_id (unique violation)."""


@contextmanager
def decision_transaction(engine: sa.engine.Engine) -> Iterator[sa.engine.Connection]:
    """One transaction (commit on success, rollback on error) for a decision.

    A connection failure is re-raised as `DatabaseUnavailable` without the driver's text.
    """
    try:
        with engine.begin() as conn:
            yield conn
    except (sa.exc.OperationalError, sa.exc.InterfaceError):
        raise DatabaseUnavailable("the database is not reachable") from None


def lock_tender(conn: sa.engine.Connection, tender_id: int) -> bool:
    """Lock the tenders row until the transaction ends; False when there is no such tender."""
    row = conn.execute(
        sa.text("SELECT id FROM tenders WHERE id = :t FOR UPDATE"), {"t": tender_id}
    ).first()
    return row is not None


def insert_approval(
    conn: sa.engine.Connection,
    *,
    memo_id: int,
    decision: str,
    decided_by: str,
    comment: str | None,
    decided_at: datetime,
    crm_status: str,
) -> int:
    try:
        with conn.begin_nested():
            return conn.execute(
                sa.text(
                    "INSERT INTO approvals (memo_id, decision, decided_by, comment, decided_at, "
                    "crm_status) VALUES (:m, :d, :by, :c, :at, :s) RETURNING id"
                ),
                {
                    "m": memo_id,
                    "d": decision,
                    "by": decided_by,
                    "c": comment,
                    "at": decided_at,
                    "s": crm_status,
                },
            ).scalar_one()
    except sa.exc.IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505" or "approvals_memo_unique" in str(exc):
            raise ApprovalExists(str(memo_id)) from None
        raise
