"""Inbox view logic: membership, order, badges, fit text (plan U1, DB9). No Streamlit here."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from app.store import InboxRow
from ingest.parsing import AMSTERDAM
from pipeline.filter import _working_days_after

View = Literal["to_decide", "decided", "closed_or_cancelled", "all"]
Order = Literal["deadline", "fit_best", "fit_worst", "newest"]


def _closed(row: InboxRow, now: datetime) -> bool:
    return row.deadline_at is not None and row.deadline_at <= now


def visible(rows: list[InboxRow], view: View, now: datetime) -> list[InboxRow]:
    if view == "all":
        return list(rows)
    if view == "to_decide":
        return [
            r
            for r in rows
            if not r.is_cancelled
            and not _closed(r, now)
            and not r.tender_approved
            and r.memo_decision is None
        ]
    if view == "decided":
        return [r for r in rows if r.memo_decision is not None or r.tender_approved]
    return [r for r in rows if r.is_cancelled or _closed(r, now)]


def ordered(rows: list[InboxRow], order: Order) -> list[InboxRow]:
    if order == "fit_best":
        return sorted(rows, key=lambda r: (-r.fit_score_max, -r.fit_score_min, r.tender_id))
    if order == "fit_worst":
        return sorted(rows, key=lambda r: (-r.fit_score_min, -r.fit_score_max, r.tender_id))
    if order == "newest":
        return sorted(rows, key=lambda r: (-r.memo_created_at.timestamp(), r.tender_id))
    far = datetime.max.replace(tzinfo=AMSTERDAM)
    return sorted(
        rows,
        key=lambda r: (
            r.deadline_at is None,
            r.deadline_at or far,
            -r.fit_score_max,
            -r.fit_score_min,
            r.tender_id,
        ),
    )


def working_days_left(deadline_at: datetime | None, now: datetime) -> int | None:
    """Mon-Fri days from today to the deadline date (Amsterdam); negative means closed."""
    if deadline_at is None:
        return None
    today = now.astimezone(AMSTERDAM).date()
    day = deadline_at.astimezone(AMSTERDAM).date()
    if day >= today:
        return _working_days_after(today, day)
    return -max(1, _working_days_after(day, today))


def badges(row: InboxRow, now: datetime) -> list[str]:
    out: list[str] = []
    if row.status == "reanalysis_pending":
        out.append("re-analysis pending")
    if row.documents_access != "tenderned":
        out.append("documents not accessible")
    if row.fit_score is None:
        out.append("awaiting human scores")
    if row.is_cancelled:
        out.append("cancelled")
    if _closed(row, now):
        out.append("closed")
    return out


def fit_text(row: InboxRow) -> str:
    if row.fit_score is not None:
        return str(row.fit_score)
    if row.fit_score_min == 0 and row.fit_score_max == 0:
        return "unscored"
    return f"{row.fit_score_min}-{row.fit_score_max}"
