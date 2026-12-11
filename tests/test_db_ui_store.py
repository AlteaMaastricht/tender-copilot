"""db/ui_store.py over a real Postgres (ui_db.md UD1)."""

from __future__ import annotations

import ast
import dataclasses
import re
from pathlib import Path

import pytest

from db import ui_store
from tests import db_seed as seed

pytestmark = pytest.mark.db


def _two_versions(conn, proc="P1"):
    t = seed.add_tender(conn, proc)
    seed.add_memo(conn, t, version=1, is_current=False)
    m2 = seed.add_memo(conn, t, version=2, is_current=True)
    return t, m2


def test_inbox_rows_only_current(clean_db):
    with clean_db.begin() as conn:
        t, m2 = _two_versions(conn)
        seed.add_tender(conn, "NOMEMO", status="shortlisted")
        t3 = seed.add_tender(conn, "OLDONLY")
        seed.add_memo(conn, t3, version=1, is_current=False)
    with ui_store.read(clean_db) as conn:
        rows = ui_store.inbox_rows(conn)
    assert [(tv.id, m.version, m.id) for tv, m in rows] == [(t, 2, m2)]


def test_memo_versions(clean_db):
    with clean_db.begin() as conn:
        t, _ = _two_versions(conn)
    with ui_store.read(clean_db) as conn:
        assert ui_store.memo(conn, t, None).version == 2
        assert ui_store.memo(conn, t, 1).version == 1
        assert ui_store.memo(conn, t, 9) is None
        assert [m.version for m in ui_store.memos_for_tender(conn, t)] == [2, 1]
        assert ui_store.tender(conn, t).id == t
        assert ui_store.tender(conn, t + 99) is None


def test_approvals_carry_memo_fields(clean_db):
    with clean_db.begin() as conn:
        t, m2 = _two_versions(conn)
        seed.add_approval(conn, m2, "approved")
    with ui_store.read(clean_db) as conn:
        (a,) = ui_store.approvals_for_tender(conn, t)
    assert (a.memo_version, a.recommendation, a.tender_id, a.decision) == (
        2,
        "needs_review",
        t,
        "approved",
    )


def test_pages_scoped_and_ordered(clean_db):
    with clean_db.begin() as conn:
        t1 = seed.add_tender(conn, "A")
        t2 = seed.add_tender(conn, "B")
        d1 = seed.add_document(conn, t1, "a")
        d2 = seed.add_document(conn, t2, "b")
        seed.add_page(conn, d1, 2, "second")
        seed.add_page(conn, d1, 1, "first")
        seed.add_page(conn, d2, 1, "other")
    with ui_store.read(clean_db) as conn:
        assert [p.text for p in ui_store.pages(conn, t1, d1)] == ["first", "second"]
        assert ui_store.pages(conn, t1, d2) == []


def test_excluded_columns_never_returned(clean_db):
    secret = "PLANTED-SECRET-VALUE"
    with clean_db.begin() as conn:
        t = seed.add_tender(
            conn,
            "S",
            raw_notice={"x": secret},
            eforms_gt={"x": secret},
            tenderned_detail={"x": secret},
            tenderned_rectification={"x": secret},
        )
        seed.add_memo(conn, t)
    with ui_store.read(clean_db) as conn:
        tv = ui_store.tender(conn, t)
        rows = ui_store.inbox_rows(conn)
    assert secret not in repr(tv)
    assert secret not in repr(rows)
    fields = {f.name for f in dataclasses.fields(ui_store.TenderView)}
    assert not fields & {"raw_notice", "eforms_gt", "tenderned_detail", "tenderned_rectification"}


def test_ui_store_has_no_writes_or_excluded_columns():
    tree = ast.parse(Path(ui_store.__file__).read_text(encoding="utf-8"))
    tree.body.pop(0)  # the module docstring names the excluded columns on purpose
    text = " ".join(
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    )
    assert not re.search(r"\b(insert|update|delete)\b", text, re.IGNORECASE)
    assert not re.search(r"raw_notice|eforms_gt|tenderned_detail|tenderned_rectification", text)
