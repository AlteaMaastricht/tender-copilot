"""DbStore over the seeded test schema (ui_db.md UD2). No network, no model calls."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest
import sqlalchemy as sa

from agent.fakes import PLANTED_CONTACT
from app.paths import Paths
from app.store import DatabaseUnreachable, FileStore, UiStore
from app.store_db import DbStore, memo_sha256
from tests import db_seed as seed
from tests.db_ui_seed import FIXTURE, seed_fixture_tenders

pytestmark = pytest.mark.db

SKIP = {"memo_created_at", "memo_sha256", "tender_id"}


def _fields(row) -> dict:
    return {k: v for k, v in dataclasses.asdict(row).items() if k not in SKIP}


def test_db_store_is_a_ui_store(clean_db) -> None:
    assert isinstance(DbStore(clean_db), UiStore)


def test_inbox_matches_file_store(clean_db, tmp_path: Path) -> None:
    seed_fixture_tenders(clean_db)
    root = tmp_path / "data"
    shutil.copytree(FIXTURE, root)
    file_rows = FileStore(Paths(DATA_ROOT=root)).inbox()
    db_rows = DbStore(clean_db).inbox()
    assert [_fields(r) for r in db_rows] == [_fields(r) for r in file_rows]
    assert len(db_rows) == 3


def test_db7_status_when_not_memo_ready(clean_db) -> None:
    ids = seed_fixture_tenders(clean_db)
    store = DbStore(clean_db)
    assert store.memo(ids[1003]).tender_status == "reanalysis_pending"
    assert store.memo(ids[1001]).tender_status == "memo_ready"
    assert {r.tender_id: r.status for r in store.inbox()}[ids[1003]] == "reanalysis_pending"


def test_memo_sha_is_stable_and_follows_content(clean_db) -> None:
    ids = seed_fixture_tenders(clean_db)
    store = DbStore(clean_db)
    first, second = store.memo(ids[1001]), store.memo(ids[1001])
    assert first.memo_sha256 == second.memo_sha256 == memo_sha256(first.content)
    changed = {**first.content, "confidence": "other"}
    assert memo_sha256(changed) != first.memo_sha256
    assert memo_sha256({"b": 1, "a": 2}) == memo_sha256({"a": 2, "b": 1})
    with clean_db.begin() as conn:
        conn.execute(
            sa.text("UPDATE memos SET content = CAST(:c AS jsonb) WHERE tender_id = :t"),
            {"c": '{"recommendation": "bid"}', "t": ids[1001]},
        )
    assert store.memo(ids[1001]).memo_sha256 != first.memo_sha256


def test_one_query_per_document(clean_db) -> None:
    with clean_db.begin() as conn:
        t = seed.add_tender(conn, "DOCS")
        d1, d2 = seed.add_document(conn, t, "a"), seed.add_document(conn, t, "b")
        seed.add_page(conn, d1, 1, "one")
        seed.add_page(conn, d1, 2, "two")
        seed.add_page(conn, d2, 1, "three")
    seen: list[str] = []

    def count(conn, cursor, statement, *a):
        if "document_pages" in statement:
            seen.append(statement)

    sa.event.listen(clean_db, "before_cursor_execute", count)
    try:
        docs = DbStore(clean_db).docs(t)
        assert [p.text for p in docs.pages(d1)] == ["one", "two"]
        docs.pages(d1)
        docs.pages(d1)
        assert [p.text for p in docs.pages(d2)] == ["three"]
        assert len(seen) == 2
    finally:
        sa.event.remove(clean_db, "before_cursor_execute", count)


def test_redactor_and_contacts_gate(clean_db) -> None:
    with clean_db.begin() as conn:
        t = seed.add_tender(conn, "RC", buyer_name="Gemeente Voorbeeldstad")
        m = seed.add_memo(conn, t)
        seed.add_contact(conn, t)
    store = DbStore(clean_db)
    name = PLANTED_CONTACT["contact_name"]
    redacted = store.redactor(t).redact(f"Contact: {name} van Gemeente Voorbeeldstad.")
    assert name not in redacted and "Gemeente Voorbeeldstad" in redacted
    assert store.approved_contacts(t) == []
    with clean_db.begin() as conn:
        seed.add_approval(conn, m, "approved")
    rows = store.approved_contacts(t)
    assert [(r.contact_name, r.email) for r in rows] == [(name, PLANTED_CONTACT["email"])]


def test_approvals_map_to_records(clean_db) -> None:
    with clean_db.begin() as conn:
        t = seed.add_tender(conn, "AP")
        m = seed.add_memo(conn, t, recommendation="bid")
        seed.add_approval(conn, m, "rejected", comment="no")
    store = DbStore(clean_db)
    (record,) = store.approvals_for_tender(t)
    assert (record.decision, record.memo_version, record.comment) == ("rejected", 1, "no")
    assert record.memo_sha256 == store.memo(t).memo_sha256
    assert store.inbox()[0].memo_decision == "rejected"
    assert store.versions(t)[0].decision == "rejected"


def test_an_unreachable_database_raises_without_the_url() -> None:
    from db.engine import make_engine

    url = "postgresql+psycopg://secretuser:secretpass@127.0.0.1:1/nodb"
    store = DbStore(make_engine(url, connect_timeout=1))
    with pytest.raises(DatabaseUnreachable) as caught:
        store.inbox()
    assert "secret" not in str(caught.value) and "127.0.0.1" not in str(caught.value)
