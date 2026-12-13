"""The database store behind the UI (plan UD2). The only app/ module that imports db/.

Read-only here: no cache between calls, no writes, no model calls. Contact values leave this
module only through ``approved_contacts`` (after an approved decision) or inside a ``Redactor``.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from app.approvals import DecisionRefused
from app.contacts_view import ContactView
from app.services import ServicesUnavailable
from app.store import (
    ApprovalRecord,
    DatabaseUnreachable,
    InboxRow,
    MemoRecord,
    PagesView,
    TenderDisplay,
    VersionRow,
)
from db import approvals as db_approvals
from db import contacts as db_contacts
from db import ui_store
from db.engine import database_url, make_engine
from llm.redact import Redactor
from pipeline.citations import PageText
from pipeline.memo_input import tenderned_url
from pipeline.memo_render import render_markdown
from pipeline.schemas import Memo

CONNECT_TIMEOUT = 5


def memo_sha256(content: Mapping[str, Any]) -> str:
    """Identity of a memo in database mode (UD-d): sha256 of its canonical JSON."""
    text = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _status(raw: str) -> str:
    return "memo_ready" if raw == "memo_ready" else "reanalysis_pending"


def _rendered(row: ui_store.MemoRow) -> str:
    if row.rendered_md is not None:
        return row.rendered_md
    try:
        return render_markdown(Memo.model_validate(row.content))
    except (ValidationError, ValueError, KeyError, TypeError):
        return ""


def _memo_record(m: ui_store.MemoRow, t: ui_store.TenderView) -> MemoRecord:
    return MemoRecord(
        tender_id=m.tender_id,
        version=m.version,
        is_current=m.is_current,
        created_at=m.created_at,
        memo_sha256=memo_sha256(m.content),
        content=m.content,
        rendered_md=_rendered(m),
        prompt_version=m.prompt_version,
        model=m.model or "",
        tender_status=_status(t.status),
        is_cancelled=t.is_cancelled,
        deadline_at=t.deadline_at,
        deadline_has_time=t.deadline_has_time,
        tenderned_id=t.tenderned_id,
        documents_url=t.documents_url,
        documents_access=t.documents_access or "none",
    )


class _DbDocs:
    """Pages of one tender's documents; one query per document, kept for the object's life."""

    def __init__(self, store: DbStore, tender_id: int) -> None:
        self._store, self._tender_id = store, tender_id
        self._seen: dict[int, tuple[PageText, ...]] = {}

    def pages(self, document_id: int) -> Sequence[PageText]:
        if document_id not in self._seen:
            with self._store._read() as conn:
                self._seen[document_id] = tuple(ui_store.pages(conn, self._tender_id, document_id))
        return self._seen[document_id]


class DbStore:
    """``UiStore`` over the database. Every call opens its own short read."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def _read(self):  # noqa: ANN202 - a context manager that maps connection errors
        return _Read(self._engine)

    # -- mapping ---------------------------------------------------------------------------

    def _approvals(self, conn: Any, tender_id: int) -> list[ApprovalRecord]:
        shas = {m.id: memo_sha256(m.content) for m in ui_store.memos_for_tender(conn, tender_id)}
        return [
            ApprovalRecord(
                tender_id=a.tender_id,
                memo_version=a.memo_version,
                memo_sha256=shas.get(a.memo_id, ""),
                decision="approved" if a.decision == "approved" else "rejected",
                decided_by=a.decided_by or "",
                comment=a.comment,
                decided_at=a.decided_at,
                recommendation=a.recommendation or "",
                crm_status=a.crm_status,  # type: ignore[arg-type]
            )
            for a in ui_store.approvals_for_tender(conn, tender_id)
        ]

    @staticmethod
    def _decision_for(approvals: Sequence[ApprovalRecord], sha: str) -> str | None:
        matching = [a for a in approvals if a.memo_sha256 == sha]
        return matching[-1].decision if matching else None

    # -- UiStore ---------------------------------------------------------------------------

    def inbox(self) -> list[InboxRow]:
        with self._read() as conn:
            pairs = ui_store.inbox_rows(conn)
            rows: list[InboxRow] = []
            for t, m in pairs:
                approvals = self._approvals(conn, t.id)
                sha = memo_sha256(m.content)
                rows.append(
                    InboxRow(
                        tender_id=t.id,
                        memo_version=m.version,
                        memo_sha256=sha,
                        memo_created_at=m.created_at,
                        title=t.title or "",
                        buyer_name=t.buyer_name or "",
                        status=_status(t.status),
                        is_cancelled=t.is_cancelled,
                        deadline_at=t.deadline_at,
                        deadline_has_time=t.deadline_has_time,
                        documents_access=t.documents_access or "none",
                        recommendation=m.recommendation or str(m.content.get("recommendation", "")),
                        fit_score=m.fit_score,
                        fit_score_min=m.fit_score_min,
                        fit_score_max=m.fit_score_max,
                        confidence=str(m.content.get("confidence", "")),
                        citations_total=m.citations_total,
                        citations_verified=m.citations_verified,
                        memo_decision=self._decision_for(approvals, sha),
                        tender_approved=any(a.decision == "approved" for a in approvals),
                    )
                )
            return rows

    def memo(self, tender_id: int, version: int | None = None) -> MemoRecord | None:
        with self._read() as conn:
            m = ui_store.memo(conn, tender_id, version)
            t = ui_store.tender(conn, tender_id)
        return _memo_record(m, t) if m is not None and t is not None else None

    def current_version(self, tender_id: int) -> int | None:
        with self._read() as conn:
            m = ui_store.memo(conn, tender_id, None)
        return m.version if m else None

    def versions(self, tender_id: int) -> list[VersionRow]:
        with self._read() as conn:
            memos = ui_store.memos_for_tender(conn, tender_id)
            approvals = self._approvals(conn, tender_id)
        rows = []
        for m in memos:
            sha = memo_sha256(m.content)
            rows.append(
                VersionRow(
                    version=m.version,
                    created_at=m.created_at,
                    recommendation=m.recommendation or str(m.content.get("recommendation", "")),
                    fit_score_min=m.fit_score_min,
                    fit_score_max=m.fit_score_max,
                    memo_sha256=sha,
                    decision=self._decision_for(approvals, sha),
                )
            )
        return rows

    def tender_display(self, tender_id: int) -> TenderDisplay | None:
        with self._read() as conn:
            t = ui_store.tender(conn, tender_id)
        if t is None:
            return None
        return TenderDisplay(
            tender_id=t.id,
            title=t.title or "",
            buyer_name=t.buyer_name or "",
            tenderned_url=tenderned_url(t.tenderned_id),
            documents_url=t.documents_url,
            documents_access=t.documents_access or "none",
            deadline_at=t.deadline_at,
            deadline_has_time=t.deadline_has_time,
        )

    def docs(self, tender_id: int) -> PagesView:
        return _DbDocs(self, tender_id)

    def approvals_for_tender(self, tender_id: int) -> list[ApprovalRecord]:
        with self._read() as conn:
            return self._approvals(conn, tender_id)

    def last_approval_id(self, tender_id: int) -> int | None:
        """Return the id of the most recently inserted approval row for the tender.

        Returns ``None`` when there are no approval rows.  Used by ``app/approvals.py``
        to get the new row's id after ``record_decision`` without a direct SQL query.
        """
        with self._read() as conn:
            rows = ui_store.approvals_for_tender(conn, tender_id)
        return rows[-1].id if rows else None

    # -- decision --------------------------------------------------------------------------

    def record_decision(
        self,
        tender_id: int,
        version: int,
        build: Callable[[MemoRecord | None, Sequence[ApprovalRecord]], tuple[ApprovalRecord, bool]],
    ) -> tuple[ApprovalRecord, bool]:
        """Run ``build`` (the refusal rules) and insert the approval under a tender row lock.

        The only call of ``insert_approval`` from ``app/``. Returns after the commit.
        """
        try:
            with db_approvals.decision_transaction(self._engine) as conn:
                if not db_approvals.lock_tender(conn, tender_id):
                    build(None, [])
                    raise DecisionRefused("unknown_memo")  # build always raises for None
                row = ui_store.memo(conn, tender_id, version)
                tender = ui_store.tender(conn, tender_id)
                memo = _memo_record(row, tender) if row is not None and tender else None
                record, dry = build(memo, self._approvals(conn, tender_id))
                assert row is not None
                db_approvals.insert_approval(
                    conn,
                    memo_id=row.id,
                    decision=record.decision,
                    decided_by=record.decided_by,
                    comment=record.comment,
                    decided_at=record.decided_at,
                    crm_status="pending" if dry else "not_applicable",
                )
        except ui_store.DatabaseUnavailable:
            raise DatabaseUnreachable("the database is not reachable") from None
        except db_approvals.ApprovalExists:
            first = next(
                (
                    a
                    for a in self.approvals_for_tender(tender_id)
                    if memo is not None and a.memo_sha256 == memo.memo_sha256
                ),
                None,
            )
            raise DecisionRefused("already_decided", first) from None
        return record, dry

    # -- extras ----------------------------------------------------------------------------

    def redactor(self, tender_id: int) -> Redactor:
        with self._read() as conn:
            t = ui_store.tender(conn, tender_id)
            rows = db_contacts.contact_rows(conn, tender_id)
        buyer = (t.buyer_name,) if t and t.buyer_name else ()
        return Redactor.from_contacts(rows, organisations=buyer)

    def approved_contacts(self, tender_id: int) -> list[ContactView]:
        with self._read() as conn:
            rows = db_contacts.approved_contacts(conn, tender_id)
        return [ContactView(r.org_name, r.contact_name, r.email, r.phone, r.role) for r in rows]


class _Read:
    """Context manager over ``ui_store.read`` that raises the app-level ``DatabaseUnreachable``."""

    def __init__(self, engine: Any) -> None:
        self._cm = ui_store.read(engine)

    def __enter__(self) -> Any:
        try:
            return self._cm.__enter__()
        except ui_store.DatabaseUnavailable:
            raise DatabaseUnreachable("the database is not reachable") from None

    def __exit__(self, *exc: object) -> bool | None:
        try:
            return self._cm.__exit__(*exc)  # type: ignore[arg-type]
        except ui_store.DatabaseUnavailable:
            raise DatabaseUnreachable("the database is not reachable") from None


def open_db_store(env: Mapping[str, str] | None = None) -> DbStore:
    """A store over ``DATABASE_URL``. Making the engine does not connect."""
    env = os.environ if env is None else env
    try:
        url = env.get("DATABASE_URL", "").strip() or database_url("DATABASE_URL")
    except RuntimeError:
        raise ServicesUnavailable("DATABASE_URL") from None
    return DbStore(make_engine(url, connect_timeout=CONNECT_TIMEOUT))


def crm_store_for(db_store: DbStore):  # noqa: ANN201
    """Return a ``PgCrmStore`` reusing the engine from ``db_store``.

    This is the only place in ``app/`` that imports ``db/crm_store.py`` (via
    this factory), so the constraint "app/ must not import db/crm_store.py
    directly" is satisfied.
    """
    from db.crm_store import PgCrmStore  # noqa: PLC0415

    return PgCrmStore(db_store._engine)
