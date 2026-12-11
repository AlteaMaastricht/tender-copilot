"""The only module besides db/retention.py that names the contacts table (ui_db.md UD1).

`contact_rows` returns names and organisations for the Redactor. `approved_contacts` returns
the full rows for the contacts page, and only once an approved decision exists for the tender.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa

from llm.redact import ContactRow


@dataclass(frozen=True, slots=True)
class NameRow:
    org_name: str | None
    contact_name: str | None


@dataclass(frozen=True, slots=True)
class ApprovedContact:
    org_name: str | None
    contact_name: str | None
    email: str | None
    phone: str | None
    role: str | None


def contact_rows(conn: sa.engine.Connection, tender_id: int) -> list[ContactRow]:
    rows = conn.execute(
        sa.text("SELECT org_name, contact_name FROM contacts WHERE tender_id = :t ORDER BY id"),
        {"t": tender_id},
    ).all()
    return [NameRow(org_name=r.org_name, contact_name=r.contact_name) for r in rows]


def approved_contacts(conn: sa.engine.Connection, tender_id: int) -> list[ApprovedContact]:
    rows = conn.execute(
        sa.text(
            "SELECT c.org_name, c.contact_name, c.email, c.phone, c.role FROM contacts c "
            "WHERE c.tender_id = :t AND EXISTS ("
            "SELECT 1 FROM approvals a JOIN memos m ON m.id = a.memo_id "
            "WHERE m.tender_id = :t AND a.decision = 'approved') ORDER BY c.id"
        ),
        {"t": tender_id},
    ).all()
    return [ApprovedContact(r.org_name, r.contact_name, r.email, r.phone, r.role) for r in rows]
