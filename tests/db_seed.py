"""Insert helpers for database tests of the UI reads (sa.text only; prompt_version always set)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from agent.fakes import PLANTED_CONTACT

MEMOS_DIR = Path(__file__).parent / "fixtures" / "ui_data" / "eval_memos"


def memo_content(fixture_id: int) -> dict[str, Any]:
    return json.loads((MEMOS_DIR / str(fixture_id) / "memo.json").read_text(encoding="utf-8"))


def add_tender(
    conn: sa.engine.Connection, procedure_id: str, *, status: str = "memo_ready", **cols: Any
) -> int:
    values = {"procedure_id": procedure_id, "status": status, "title": f"T {procedure_id}"}
    values.update(cols)
    names = ", ".join(values)
    params = ", ".join(f":{k}" for k in values)
    jsonb = {"raw_notice", "eforms_gt", "tenderned_detail", "tenderned_rectification"}
    stmt = sa.text(f"INSERT INTO tenders ({names}) VALUES ({params}) RETURNING id")  # noqa: S608
    bound = {k: (json.dumps(v) if k in jsonb else v) for k, v in values.items()}
    return conn.execute(stmt, bound).scalar_one()


def add_memo(
    conn: sa.engine.Connection,
    tender_id: int,
    *,
    version: int = 1,
    is_current: bool = True,
    content: dict[str, Any] | None = None,
    recommendation: str | None = "needs_review",
    rendered_md: str | None = None,
) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO memos (tender_id, version, is_current, content, recommendation, "
            "rendered_md, fit_score_min, fit_score_max, citations_total, citations_verified, "
            "prompt_version, model) VALUES (:t, :v, :c, CAST(:content AS jsonb), :r, :md, "
            "20, 50, 2, 2, 'memo_v1', 'test-model') RETURNING id"
        ),
        {
            "t": tender_id,
            "v": version,
            "c": is_current,
            "content": json.dumps(content if content is not None else memo_content(1001)),
            "r": recommendation,
            "md": rendered_md,
        },
    ).scalar_one()


def add_document(conn: sa.engine.Connection, tender_id: int, sha: str) -> int:
    return conn.execute(
        sa.text("INSERT INTO documents (tender_id, sha256) VALUES (:t, :s) RETURNING id"),
        {"t": tender_id, "s": sha * 64},
    ).scalar_one()


def add_page(conn: sa.engine.Connection, document_id: int, page_no: int, text: str) -> None:
    conn.execute(
        sa.text("INSERT INTO document_pages (document_id, page_no, text) VALUES (:d, :p, :x)"),
        {"d": document_id, "p": page_no, "x": text},
    )


def add_approval(
    conn: sa.engine.Connection, memo_id: int, decision: str = "approved", **cols: Any
) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO approvals (memo_id, decision, decided_by, comment) "
            "VALUES (:m, :d, :by, :cm) RETURNING id"
        ),
        {
            "m": memo_id,
            "d": decision,
            "by": cols.get("decided_by", "tester"),
            "cm": cols.get("comment"),
        },
    ).scalar_one()


def add_contact(
    conn: sa.engine.Connection, tender_id: int, org_name: str = "Gemeente Voorbeeldstad"
) -> int:
    return conn.execute(
        sa.text(
            "INSERT INTO contacts (tender_id, org_name, contact_name, email, phone, role) "
            "VALUES (:t, :o, :n, :e, :p, 'inkoper') RETURNING id"
        ),
        {
            "t": tender_id,
            "o": org_name,
            "n": PLANTED_CONTACT["contact_name"],
            "e": PLANTED_CONTACT["email"],
            "p": PLANTED_CONTACT["phone"],
        },
    ).scalar_one()
