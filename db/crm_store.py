"""PgCrmStore: Postgres implementation of CrmStore (crm.md C3).

SQL lives here, not in crm/ (database.md rule 1).
contacts is named only via db.contacts.contact_rows (database.md rule 2).

Advisory lock: pg_try_advisory_lock(hashtext('crm'), approval_id).
  - hashtext produces an int4; the two-argument form takes (int4, int4).
  - approval_id is cast to int4 (bigint → int4 is safe for the range of ids
    we expect; wrap-around would only affect the lock bucket, not correctness).
"""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from decimal import Decimal

import sqlalchemy as sa

from crm.deal import DealInput
from crm.store import AlreadyRecorded, SyncItem
from db.contacts import contact_rows as _contact_rows
from llm.redact import ContactRow

# ---------------------------------------------------------------------------
# Column lists (never contacts, tenderned_detail, raw_notice, eforms_gt,
# memos.content — database.md rule 2 and crm.md fixed rule 7)
# ---------------------------------------------------------------------------

_LOAD_SQL = """\
SELECT
    a.id                AS approval_id,
    a.decision,
    a.crm_status,
    a.crm_deal_id,
    a.crm_attempts,
    a.decided_at,
    m.id                AS memo_id,
    m.version           AS memo_version,
    m.recommendation,
    m.fit_score,
    m.fit_score_min,
    m.fit_score_max,
    t.id                AS tender_id,
    t.notice_id,
    t.title,
    t.buyer_name,
    t.deadline_at,
    t.deadline_has_time,
    t.estimated_value,
    t.currency,
    t.tenderned_id,
    t.is_cancelled
FROM approvals a
JOIN memos    m ON m.id      = a.memo_id
JOIN tenders  t ON t.id      = m.tender_id
WHERE a.id = :approval_id
"""


class PgCrmStore:
    """CrmStore backed by Postgres.

    Pass a SQLAlchemy engine created with db.engine.make_engine.
    """

    def __init__(self, engine: sa.engine.Engine) -> None:
        self._engine = engine

    # ------------------------------------------------------------------
    # lock
    # ------------------------------------------------------------------

    @contextmanager
    def lock(self, approval_id: int) -> Generator[bool, None, None]:
        """Advisory lock on (hashtext('crm'), approval_id::int4).

        Yields True when the lock is obtained; yields False when it is already
        held by another session.  The lock is released when the context exits.
        """
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text("SELECT pg_try_advisory_lock(hashtext('crm'), CAST(:id AS int4)) AS got"),
                {"id": approval_id},
            ).one()
            got: bool = row.got
            try:
                yield got
            finally:
                if got:
                    conn.execute(
                        sa.text("SELECT pg_advisory_unlock(hashtext('crm'), CAST(:id AS int4))"),
                        {"id": approval_id},
                    )

    # ------------------------------------------------------------------
    # load
    # ------------------------------------------------------------------

    def load(self, approval_id: int) -> SyncItem | None:
        """One SELECT over approvals JOIN memos JOIN tenders."""
        with self._engine.connect() as conn:
            row = conn.execute(sa.text(_LOAD_SQL), {"approval_id": approval_id}).first()
        if row is None:
            return None

        deal = DealInput(
            approval_id=row.approval_id,
            memo_id=row.memo_id,
            memo_version=row.memo_version,
            tender_id=row.tender_id,
            notice_id=row.notice_id,
            title=row.title or "",
            buyer_name=row.buyer_name or "",
            deadline_at=row.deadline_at,
            deadline_has_time=bool(row.deadline_has_time),
            estimated_value=(
                Decimal(str(row.estimated_value)) if row.estimated_value is not None else None
            ),
            currency=row.currency,
            tenderned_id=row.tenderned_id,
            recommendation=row.recommendation or "needs_review",
            fit_score=row.fit_score,
            fit_score_min=row.fit_score_min,
            fit_score_max=row.fit_score_max,
            decided_at=row.decided_at,
            is_cancelled=bool(row.is_cancelled),
        )
        return SyncItem(
            decision=row.decision,
            crm_status=row.crm_status,
            crm_deal_id=row.crm_deal_id,
            crm_attempts=row.crm_attempts,
            deal=deal,
        )

    # ------------------------------------------------------------------
    # contact_rows — delegates to db.contacts (database.md rule 2)
    # ------------------------------------------------------------------

    def contact_rows(self, tender_id: int) -> Sequence[ContactRow]:
        with self._engine.connect() as conn:
            return _contact_rows(conn, tender_id)

    # ------------------------------------------------------------------
    # deal_of_tender
    # ------------------------------------------------------------------

    def deal_of_tender(self, tender_id: int, *, excluding: int) -> str | None:
        """Return another 'created' approval's deal id for this tender, or None."""
        with self._engine.connect() as conn:
            row = conn.execute(
                sa.text(
                    "SELECT a.crm_deal_id FROM approvals a "
                    "JOIN memos m ON m.id = a.memo_id "
                    "WHERE m.tender_id = :t AND a.crm_status = 'created' "
                    "AND a.id <> :excl "
                    "LIMIT 1"
                ),
                {"t": tender_id, "excl": excluding},
            ).first()
        return row.crm_deal_id if row is not None else None

    # ------------------------------------------------------------------
    # begin_attempt
    # ------------------------------------------------------------------

    def begin_attempt(self, approval_id: int) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE approvals SET crm_attempts = crm_attempts + 1, "
                    "crm_updated_at = now() WHERE id = :id"
                ),
                {"id": approval_id},
            )

    # ------------------------------------------------------------------
    # record_created
    # ------------------------------------------------------------------

    def record_created(self, approval_id: int, deal_id: str) -> None:
        """Conditional update: only when crm_deal_id IS NULL.

        Raises AlreadyRecorded when another writer already set it.
        """
        with self._engine.begin() as conn:
            result = conn.execute(
                sa.text(
                    "UPDATE approvals SET crm_status = 'created', "
                    "crm_deal_id = :deal, crm_updated_at = now() "
                    "WHERE id = :id AND decision = 'approved' AND crm_deal_id IS NULL"
                ),
                {"id": approval_id, "deal": deal_id},
            )
            if result.rowcount == 0:
                raise AlreadyRecorded(
                    f"approval {approval_id} already has a deal id or is not approved"
                )

    # ------------------------------------------------------------------
    # record_failed
    # ------------------------------------------------------------------

    def record_failed(self, approval_id: int, error: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE approvals SET crm_status = 'failed', "
                    "crm_error = :err, crm_updated_at = now() WHERE id = :id"
                ),
                {"id": approval_id, "err": error},
            )

    # ------------------------------------------------------------------
    # record_not_applicable
    # ------------------------------------------------------------------

    def record_not_applicable(self, approval_id: int, reason: str) -> None:
        with self._engine.begin() as conn:
            conn.execute(
                sa.text(
                    "UPDATE approvals SET crm_status = 'not_applicable', "
                    "crm_error = :reason, crm_updated_at = now() WHERE id = :id"
                ),
                {"id": approval_id, "reason": reason},
            )

    # ------------------------------------------------------------------
    # pending
    # ------------------------------------------------------------------

    def pending(self, max_attempts: int) -> list[int]:
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    sa.text(
                        "SELECT a.id FROM approvals a "
                        "WHERE a.decision = 'approved' "
                        "AND a.crm_status IN ('pending', 'failed') "
                        "AND a.crm_attempts < :max_attempts "
                        "ORDER BY a.id"
                    ),
                    {"max_attempts": max_attempts},
                )
                .scalars()
                .all()
            )
        return list(rows)


__all__ = ["PgCrmStore"]
