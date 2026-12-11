"""Read-only queries for the UI database mode (ui_db.md UD1).

Explicit column lists only. Never selects `tenderned_detail`, `tenderned_rectification`,
`raw_notice` or `eforms_gt`, and never names the contacts table. No writes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from pipeline.citations import PageText


@dataclass(frozen=True, slots=True)
class TenderView:
    id: int
    title: str | None
    buyer_name: str | None
    status: str
    is_cancelled: bool
    deadline_at: datetime | None
    deadline_has_time: bool
    documents_access: str | None
    documents_url: str | None
    tenderned_id: str | None


@dataclass(frozen=True, slots=True)
class MemoRow:
    id: int
    tender_id: int
    version: int
    is_current: bool
    created_at: datetime
    content: dict[str, Any]
    rendered_md: str | None
    recommendation: str | None
    fit_score: int | None
    fit_score_min: int
    fit_score_max: int
    citations_total: int
    citations_verified: int
    prompt_version: str
    model: str | None


@dataclass(frozen=True, slots=True)
class ApprovalRow:
    id: int
    memo_id: int
    tender_id: int
    memo_version: int
    recommendation: str | None
    decision: str
    decided_by: str | None
    comment: str | None
    decided_at: datetime
    crm_status: str


_TENDER_COLS = (
    "t.id, t.title, t.buyer_name, t.status, t.is_cancelled, t.deadline_at, "
    "t.deadline_has_time, t.documents_access, t.documents_url, t.tenderned_id"
)
_MEMO_COLS = (
    "m.id AS memo_id, m.tender_id, m.version, m.is_current, m.created_at, m.content, "
    "m.rendered_md, m.recommendation, m.fit_score, m.fit_score_min, m.fit_score_max, "
    "m.citations_total, m.citations_verified, m.prompt_version, m.model"
)


def _tender(row: Any) -> TenderView:
    return TenderView(
        id=row.id,
        title=row.title,
        buyer_name=row.buyer_name,
        status=row.status,
        is_cancelled=row.is_cancelled,
        deadline_at=row.deadline_at,
        deadline_has_time=row.deadline_has_time,
        documents_access=row.documents_access,
        documents_url=row.documents_url,
        tenderned_id=row.tenderned_id,
    )


def _memo(row: Any) -> MemoRow:
    return MemoRow(
        id=row.memo_id,
        tender_id=row.tender_id,
        version=row.version,
        is_current=row.is_current,
        created_at=row.created_at,
        content=row.content,
        rendered_md=row.rendered_md,
        recommendation=row.recommendation,
        fit_score=row.fit_score,
        fit_score_min=row.fit_score_min,
        fit_score_max=row.fit_score_max,
        citations_total=row.citations_total,
        citations_verified=row.citations_verified,
        prompt_version=row.prompt_version,
        model=row.model,
    )


class DatabaseUnavailable(Exception):
    """The database refused or dropped the connection. The message holds no URL."""


@contextmanager
def read(engine: sa.engine.Engine) -> Iterator[sa.engine.Connection]:
    """A connection for reads; it is closed (and any transaction rolled back) on exit.

    A connection failure is re-raised as `DatabaseUnavailable` without the driver's text, which
    can name the host and user.
    """
    try:
        with engine.connect() as conn:
            yield conn
    except (sa.exc.OperationalError, sa.exc.InterfaceError):
        raise DatabaseUnavailable("the database is not reachable") from None


def inbox_rows(conn: sa.engine.Connection) -> list[tuple[TenderView, MemoRow]]:
    rows = conn.execute(
        sa.text(
            f"SELECT {_TENDER_COLS}, {_MEMO_COLS} FROM tenders t "
            "JOIN memos m ON m.tender_id = t.id AND m.is_current ORDER BY t.id"
        )
    ).all()
    return [(_tender(r), _memo(r)) for r in rows]


def tender(conn: sa.engine.Connection, tender_id: int) -> TenderView | None:
    row = conn.execute(
        sa.text(f"SELECT {_TENDER_COLS} FROM tenders t WHERE t.id = :t"), {"t": tender_id}
    ).first()
    return _tender(row) if row else None


def memos_for_tender(conn: sa.engine.Connection, tender_id: int) -> list[MemoRow]:
    rows = conn.execute(
        sa.text(f"SELECT {_MEMO_COLS} FROM memos m WHERE m.tender_id = :t ORDER BY m.version DESC"),
        {"t": tender_id},
    ).all()
    return [_memo(r) for r in rows]


def memo(conn: sa.engine.Connection, tender_id: int, version: int | None) -> MemoRow | None:
    """The memo of `version`, or the current memo when `version` is None."""
    if version is None:
        where, params = "m.is_current", {"t": tender_id}
    else:
        where, params = "m.version = :v", {"t": tender_id, "v": version}
    row = conn.execute(
        sa.text(f"SELECT {_MEMO_COLS} FROM memos m WHERE m.tender_id = :t AND {where}"), params
    ).first()
    return _memo(row) if row else None


def approvals_for_tender(conn: sa.engine.Connection, tender_id: int) -> list[ApprovalRow]:
    rows = conn.execute(
        sa.text(
            "SELECT a.id, a.memo_id, m.tender_id, m.version AS memo_version, m.recommendation, "
            "a.decision, a.decided_by, a.comment, a.decided_at, a.crm_status "
            "FROM approvals a JOIN memos m ON m.id = a.memo_id "
            "WHERE m.tender_id = :t ORDER BY a.decided_at, a.id"
        ),
        {"t": tender_id},
    ).all()
    return [
        ApprovalRow(
            id=r.id,
            memo_id=r.memo_id,
            tender_id=r.tender_id,
            memo_version=r.memo_version,
            recommendation=r.recommendation,
            decision=r.decision,
            decided_by=r.decided_by,
            comment=r.comment,
            decided_at=r.decided_at,
            crm_status=r.crm_status,
        )
        for r in rows
    ]


def pages(conn: sa.engine.Connection, tender_id: int, document_id: int) -> list[PageText]:
    rows = conn.execute(
        sa.text(
            "SELECT p.document_id, p.page_no, p.text FROM document_pages p "
            "JOIN documents d ON d.id = p.document_id "
            "WHERE d.id = :d AND d.tender_id = :t ORDER BY p.page_no"
        ),
        {"d": document_id, "t": tender_id},
    ).all()
    return [PageText(document_id=r.document_id, page_no=r.page_no, text=r.text) for r in rows]
