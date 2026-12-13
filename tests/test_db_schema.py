"""db/migrations/0001_init.sql: schema existence, CHECK constraints, uniques and cascade.

All tests are marked `db` and require TEST_DATABASE_URL. The migration SQL is applied
directly (without db/migrate.py which is built in B2).
"""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.db


# ─── helpers ────────────────────────────────────────────────────────────────


def _new_tender(conn) -> int:
    """Insert a minimal valid tender row and return its id."""
    pid = f"PROC-{uuid.uuid4().hex}"
    return conn.execute(
        sa.text(
            "INSERT INTO tenders (procedure_id, status, attempts) "
            "VALUES (:p, 'new', 0) RETURNING id"
        ),
        {"p": pid},
    ).scalar_one()


def _new_document(conn, tid: int) -> int:
    """Insert a minimal document row for the given tender and return its id."""
    return conn.execute(
        sa.text(
            "INSERT INTO documents (tender_id, sha256, version_group) "
            "VALUES (:t, :h, 'grp') RETURNING id"
        ),
        {"t": tid, "h": uuid.uuid4().hex * 2},
    ).scalar_one()


def _new_memo(conn, tid: int) -> int:
    return conn.execute(
        sa.text("INSERT INTO memos (prompt_version, tender_id) VALUES ('v1', :t) RETURNING id"),
        {"t": tid},
    ).scalar_one()


# ─── table existence ─────────────────────────────────────────────────────────

EXPECTED_TABLES = [
    "tenders",
    "lots",
    "contacts",
    "documents",
    "document_pages",
    "chunks",
    "company_kb",
    "assessments",
    "memos",
    "memo_human_inputs",
    "approvals",
    "llm_calls",
    "eval_runs",
    "tenderned_publications",
]


def test_all_expected_tables_exist(pg_engine):
    with pg_engine.connect() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        rows = (
            conn.execute(
                sa.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :s AND table_type = 'BASE TABLE'"
                ),
                {"s": schema},
            )
            .scalars()
            .all()
        )
    existing = set(rows)
    for table in EXPECTED_TABLES:
        assert table in existing, f"Table {table!r} is missing"


# ─── index existence ─────────────────────────────────────────────────────────


def _get_indexed_columns(pg_engine) -> set[tuple[str, str]]:
    """Return a set of (table_name, column_name) for all indexed columns."""
    with pg_engine.connect() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        rows = conn.execute(
            sa.text(
                "SELECT t.relname AS table_name, "
                "       array_agg(a.attname ORDER BY x.ordinality) AS columns "
                "FROM pg_index ix "
                "JOIN pg_class t ON t.oid = ix.indrelid "
                "JOIN pg_class i ON i.oid = ix.indexrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY "
                "     AS x(attnum, ordinality) ON true "
                "JOIN pg_attribute a "
                "     ON a.attrelid = t.oid AND a.attnum = x.attnum "
                "WHERE n.nspname = :s AND t.relkind = 'r' "
                "GROUP BY t.relname, i.relname"
            ),
            {"s": schema},
        ).fetchall()
    indexed: set[tuple[str, str]] = set()
    for row in rows:
        table = row[0]
        for col in row[1]:
            indexed.add((table, col))
    return indexed


def test_key_indexes_exist(pg_engine):
    """Spot-check that key indexes were created on each table."""
    indexed = _get_indexed_columns(pg_engine)
    expected = [
        ("tenders", "procedure_id"),
        ("tenders", "status"),
        ("tenders", "deadline_at"),
        ("tenders", "published_at"),
        ("tenders", "in_snapshot"),
        ("lots", "tender_id"),
        ("contacts", "tender_id"),
        ("contacts", "purge_after"),
        ("documents", "parent_document_id"),
        ("document_pages", "document_id"),
        ("chunks", "tender_id"),
        ("assessments", "run_id"),
        ("llm_calls", "tender_id"),
        ("llm_calls", "run_id"),
        ("llm_calls", "eval_run_id"),
        ("llm_calls", "created_at"),
        ("tenderned_publications", "publicatie_id"),
    ]
    for table, col in expected:
        assert (table, col) in indexed, (
            f"Expected an index on {table}.{col}; found: {[c for t, c in indexed if t == table]}"
        )


def test_partial_index_assessments_is_current(pg_engine):
    """Partial unique index on assessments (tender_id, stage) WHERE is_current."""
    with pg_engine.connect() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        count = conn.execute(
            sa.text(
                "SELECT count(*) FROM pg_indexes "
                "WHERE schemaname = :s AND tablename = 'assessments' "
                "AND indexdef LIKE '%WHERE%is_current%'"
            ),
            {"s": schema},
        ).scalar_one()
    assert count >= 1, "Missing partial unique index on assessments (is_current)"


def test_partial_index_memos_is_current(pg_engine):
    """Partial unique index on memos (tender_id) WHERE is_current."""
    with pg_engine.connect() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        count = conn.execute(
            sa.text(
                "SELECT count(*) FROM pg_indexes "
                "WHERE schemaname = :s AND tablename = 'memos' "
                "AND indexdef LIKE '%WHERE%is_current%'"
            ),
            {"s": schema},
        ).scalar_one()
    assert count >= 1, "Missing partial unique index on memos (is_current)"


def test_partial_index_documents_version_group_is_current(pg_engine):
    """Partial unique index on documents (tender_id, version_group) WHERE is_current."""
    with pg_engine.connect() as conn:
        schema = conn.execute(sa.text("SELECT current_schema()")).scalar_one()
        count = conn.execute(
            sa.text(
                "SELECT count(*) FROM pg_indexes "
                "WHERE schemaname = :s AND tablename = 'documents' "
                "AND indexdef LIKE '%WHERE%is_current%'"
            ),
            {"s": schema},
        ).scalar_one()
    assert count >= 1, "Missing partial unique index on documents (is_current)"


# ─── CHECK constraints: tenders ──────────────────────────────────────────────

VALID_STATUSES = [
    "new",
    "filtered_out",
    "screened_out",
    "shortlisted",
    "docs_ready",
    "docs_unavailable",
    "extracted",
    "matched",
    "memo_ready",
    "failed",
]


@pytest.mark.parametrize("status", VALID_STATUSES)
def test_tenders_status_valid(pg_engine, clean_db, status):
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO tenders (procedure_id, status, attempts) VALUES (:p, :s, 0)"),
            {"p": f"P-{uuid.uuid4().hex}", "s": status},
        )


def test_tenders_status_cancelled_requires_is_cancelled_true(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders (procedure_id, status, attempts, is_cancelled) "
                "VALUES (:p, 'cancelled', 0, true)"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_status_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders (procedure_id, status, attempts) VALUES (:p, 'published', 0)"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_documents_access_valid(pg_engine, clean_db):
    for access in ("tenderned", "other_platform", "login_required", "none"):
        with pg_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO tenders "
                    "(procedure_id, status, attempts, documents_access) "
                    "VALUES (:p, 'new', 0, :a)"
                ),
                {"p": f"P-{uuid.uuid4().hex}", "a": access},
            )


def test_tenders_documents_access_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders "
                "(procedure_id, status, attempts, documents_access) "
                "VALUES (:p, 'new', 0, 'unknown')"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_failed_step_valid(pg_engine, clean_db):
    for step in (
        "ingest",
        "filter",
        "screen",
        "fetch",
        "index",
        "extract",
        "match",
        "memo",
    ):
        with pg_engine.begin() as conn:
            conn.execute(
                sa.text(
                    "INSERT INTO tenders (procedure_id, status, attempts, failed_step) "
                    "VALUES (:p, 'failed', 0, :s)"
                ),
                {"p": f"P-{uuid.uuid4().hex}", "s": step},
            )


def test_tenders_failed_step_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders (procedure_id, status, attempts, failed_step) "
                "VALUES (:p, 'failed', 0, 'download')"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_attempts_valid(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO tenders (procedure_id, status, attempts) VALUES (:p, 'new', 0)"),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_attempts_invalid_negative(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO tenders (procedure_id, status, attempts) VALUES (:p, 'new', -1)"),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_country_valid(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders (procedure_id, status, attempts, country) "
                "VALUES (:p, 'new', 0, 'NL')"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_country_invalid(pg_engine, clean_db):
    # 'nl' is 2 chars but lowercase — passes char(2) but violates the ^[A-Z]{2}$ CHECK
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders (procedure_id, status, attempts, country) "
                "VALUES (:p, 'new', 0, 'nl')"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


def test_tenders_cancelled_requires_is_cancelled(pg_engine, clean_db):
    """status='cancelled' without is_cancelled=true must fail."""
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO tenders (procedure_id, status, attempts, is_cancelled) "
                "VALUES (:p, 'cancelled', 0, false)"
            ),
            {"p": f"P-{uuid.uuid4().hex}"},
        )


# ─── CHECK constraints: documents ────────────────────────────────────────────


def test_documents_sha256_valid(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents (tender_id, sha256, version_group) VALUES (:t, :h, 'grp')"
            ),
            {"t": tid, "h": "a" * 64},
        )


def test_documents_sha256_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents (tender_id, sha256, version_group) VALUES (:t, :h, 'grp')"
            ),
            {"t": tid, "h": "ZZZZ"},
        )


def test_documents_file_format_valid(pg_engine, clean_db):
    for fmt in ("pdf", "docx", "doc", "pptx", "xlsx", "zip", "other"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO documents "
                    "(tender_id, sha256, version_group, file_format) "
                    "VALUES (:t, :h, 'grp', :f)"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2, "f": fmt},
            )


def test_documents_file_format_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, file_format) "
                "VALUES (:t, :h, 'grp', 'rtf')"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


def test_documents_doc_type_valid(pg_engine, clean_db):
    for dt in (
        "guideline",
        "requirements",
        "qa",
        "notice",
        "contract",
        "pricing",
        "form",
        "annex",
        "other",
    ):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO documents "
                    "(tender_id, sha256, version_group, doc_type) "
                    "VALUES (:t, :h, 'grp', :d)"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2, "d": dt},
            )


def test_documents_doc_type_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, doc_type) "
                "VALUES (:t, :h, 'grp', 'memo')"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


def test_documents_doc_type_source_valid(pg_engine, clean_db):
    for src in ("rule", "model", "default"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO documents "
                    "(tender_id, sha256, version_group, doc_type_source) "
                    "VALUES (:t, :h, 'grp', :s)"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2, "s": src},
            )


def test_documents_doc_type_source_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, doc_type_source) "
                "VALUES (:t, :h, 'grp', 'auto')"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


def test_documents_language_valid(pg_engine, clean_db):
    for lang in ("nl", "en", "other"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO documents "
                    "(tender_id, sha256, version_group, language) "
                    "VALUES (:t, :h, 'grp', :l)"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2, "l": lang},
            )


def test_documents_language_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, language) "
                "VALUES (:t, :h, 'grp', 'de')"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


def test_documents_extraction_status_valid(pg_engine, clean_db):
    for es in ("ok", "scanned", "unsupported", "encrypted", "failed", "archive"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO documents "
                    "(tender_id, sha256, version_group, extraction_status) "
                    "VALUES (:t, :h, 'grp', :e)"
                ),
                {"t": tid, "h": uuid.uuid4().hex * 2, "e": es},
            )


def test_documents_extraction_status_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, extraction_status) "
                "VALUES (:t, :h, 'grp', 'pending')"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


def test_documents_archive_null_doc_type_valid(pg_engine, clean_db):
    """Archive rows with doc_type IS NULL are valid."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, extraction_status, doc_type) "
                "VALUES (:t, :h, 'grp', 'archive', NULL)"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


def test_documents_archive_with_doc_type_invalid(pg_engine, clean_db):
    """Archive rows must not have a doc_type set."""
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents "
                "(tender_id, sha256, version_group, extraction_status, doc_type) "
                "VALUES (:t, :h, 'grp', 'archive', 'annex')"
            ),
            {"t": tid, "h": uuid.uuid4().hex * 2},
        )


# ─── CHECK constraints: document_pages ───────────────────────────────────────


def test_document_pages_page_no_valid(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        did = _new_document(conn, tid)
        conn.execute(
            sa.text("INSERT INTO document_pages (document_id, page_no) VALUES (:d, 1)"),
            {"d": did},
        )


def test_document_pages_page_no_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        did = _new_document(conn, tid)
        conn.execute(
            sa.text("INSERT INTO document_pages (document_id, page_no) VALUES (:d, 0)"),
            {"d": did},
        )


# ─── CHECK constraints: assessments ──────────────────────────────────────────


def test_assessments_stage_valid(pg_engine, clean_db):
    for stage in ("screening", "extraction", "matching"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO assessments (prompt_version, tender_id, stage) "
                    "VALUES ('v1', :t, :s)"
                ),
                {"t": tid, "s": stage},
            )


def test_assessments_stage_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO assessments (prompt_version, tender_id, stage) "
                "VALUES ('v1', :t, 'grading')"
            ),
            {"t": tid},
        )


def test_assessments_decision_only_for_screening(pg_engine, clean_db):
    """decision is allowed for stage='screening'; rejected for other stages."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO assessments (prompt_version, tender_id, stage, decision) "
                "VALUES ('v1', :t, 'screening', 'shortlist')"
            ),
            {"t": tid},
        )
    # extraction + decision must fail
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO assessments (prompt_version, tender_id, stage, decision) "
                "VALUES ('v1', :t, 'extraction', 'shortlist')"
            ),
            {"t": tid},
        )


# ─── CHECK constraints: memos ────────────────────────────────────────────────


def test_memos_recommendation_valid(pg_engine, clean_db):
    for rec in ("bid", "bid_conditional", "no_bid", "needs_review"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            conn.execute(
                sa.text(
                    "INSERT INTO memos (prompt_version, tender_id, recommendation) "
                    "VALUES ('v1', :t, :r)"
                ),
                {"t": tid, "r": rec},
            )


def test_memos_recommendation_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memos (prompt_version, tender_id, recommendation) "
                "VALUES ('v1', :t, 'pass')"
            ),
            {"t": tid},
        )


def test_memos_fit_score_range_valid(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memos "
                "(prompt_version, tender_id, fit_score, fit_score_min, fit_score_max) "
                "VALUES ('v1', :t, 75, 70, 80)"
            ),
            {"t": tid},
        )


def test_memos_fit_score_out_of_range(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memos "
                "(prompt_version, tender_id, fit_score, fit_score_min, fit_score_max) "
                "VALUES ('v1', :t, 150, 0, 150)"
            ),
            {"t": tid},
        )


def test_memos_fit_score_min_greater_than_max(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memos (prompt_version, tender_id, fit_score_min, fit_score_max) "
                "VALUES ('v1', :t, 80, 70)"
            ),
            {"t": tid},
        )


def test_memos_citations_verified_exceeds_total(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memos "
                "(prompt_version, tender_id, citations_total, citations_verified) "
                "VALUES ('v1', :t, 3, 5)"
            ),
            {"t": tid},
        )


# ─── CHECK constraints: approvals ────────────────────────────────────────────


def test_approvals_decision_valid(pg_engine, clean_db):
    for dec in ("approved", "rejected"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            mid = _new_memo(conn, tid)
            conn.execute(
                sa.text("INSERT INTO approvals (memo_id, decision) VALUES (:m, :d)"),
                {"m": mid, "d": dec},
            )


def test_approvals_decision_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        mid = _new_memo(conn, tid)
        conn.execute(
            sa.text("INSERT INTO approvals (memo_id, decision) VALUES (:m, 'pending')"),
            {"m": mid},
        )


def test_approvals_crm_status_valid(pg_engine, clean_db):
    for crm in ("not_applicable", "pending", "created", "failed"):
        with pg_engine.begin() as conn:
            tid = _new_tender(conn)
            mid = _new_memo(conn, tid)
            # 'created' requires a crm_deal_id (CHECK approvals_crm_created_has_deal_id)
            deal_id = "DEAL-TEST-001" if crm == "created" else None
            conn.execute(
                sa.text(
                    "INSERT INTO approvals (memo_id, decision, crm_status, crm_deal_id) "
                    "VALUES (:m, 'approved', :c, :did)"
                ),
                {"m": mid, "c": crm, "did": deal_id},
            )


def test_approvals_crm_status_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        mid = _new_memo(conn, tid)
        conn.execute(
            sa.text(
                "INSERT INTO approvals (memo_id, decision, crm_status) "
                "VALUES (:m, 'approved', 'done')"
            ),
            {"m": mid},
        )


# ─── CHECK constraints: llm_calls ────────────────────────────────────────────


def test_llm_calls_status_valid(pg_engine, clean_db):
    for status in (
        "ok",
        "validation_failed",
        "refused",
        "truncated",
        "provider_error",
    ):
        with pg_engine.begin() as conn:
            conn.execute(
                sa.text("INSERT INTO llm_calls (status) VALUES (:s)"),
                {"s": status},
            )


def test_llm_calls_status_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO llm_calls (status) VALUES ('error')"))


def test_llm_calls_stage_valid(pg_engine, clean_db):
    for stage in (
        "screening",
        "extraction_map",
        "extraction_reduce",
        "matching",
        "memo",
        "chat",
        "judge",
        "doc_classify",
    ):
        with pg_engine.begin() as conn:
            conn.execute(
                sa.text("INSERT INTO llm_calls (stage) VALUES (:s)"),
                {"s": stage},
            )


def test_llm_calls_stage_invalid(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(sa.text("INSERT INTO llm_calls (stage) VALUES ('embedding')"))


# ─── CHECK constraints: memo_human_inputs ────────────────────────────────────


def test_memo_human_inputs_scores_valid(pg_engine, clean_db):
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memo_human_inputs "
                "(tender_id, fit_win_probability, fit_commercial, fit_strategic_value) "
                "VALUES (:t, 3, 5, 1)"
            ),
            {"t": tid},
        )


def test_memo_human_inputs_score_invalid_zero(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memo_human_inputs (tender_id, fit_win_probability) VALUES (:t, 0)"
            ),
            {"t": tid},
        )


def test_memo_human_inputs_score_invalid_six(pg_engine, clean_db):
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text("INSERT INTO memo_human_inputs (tender_id, fit_commercial) VALUES (:t, 6)"),
            {"t": tid},
        )


# ─── unique constraints ───────────────────────────────────────────────────────


def test_tenders_procedure_id_unique(pg_engine, clean_db):
    pid = f"PROC-{uuid.uuid4().hex}"
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO tenders (procedure_id, status, attempts) VALUES (:p, 'new', 0)"),
            {"p": pid},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO tenders (procedure_id, status, attempts) VALUES (:p, 'new', 0)"),
            {"p": pid},
        )


def test_documents_tender_sha256_unique(pg_engine, clean_db):
    sha = uuid.uuid4().hex * 2
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents (tender_id, sha256, version_group) VALUES (:t, :h, 'g1')"
            ),
            {"t": tid, "h": sha},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO documents (tender_id, sha256, version_group) VALUES (:t, :h, 'g2')"
            ),
            {"t": tid, "h": sha},
        )


def test_documents_current_version_group_partial_unique(pg_engine, clean_db):
    """Only one is_current document per (tender_id, version_group)."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO documents (tender_id, sha256, version_group, is_current) "
                "VALUES (:t, :h1, 'grp', true)"
            ),
            {"t": tid, "h1": uuid.uuid4().hex * 2},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO documents (tender_id, sha256, version_group, is_current) "
                "VALUES (:t, :h2, 'grp', true)"
            ),
            {"t": tid, "h2": uuid.uuid4().hex * 2},
        )


def test_assessments_tender_stage_current_unique(pg_engine, clean_db):
    """Only one is_current assessment per (tender_id, stage)."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO assessments (prompt_version, tender_id, stage, is_current) "
                "VALUES ('v1', :t, 'screening', true)"
            ),
            {"t": tid},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO assessments (prompt_version, tender_id, stage, is_current) "
                "VALUES ('v1', :t, 'screening', true)"
            ),
            {"t": tid},
        )


def test_memos_tender_current_unique(pg_engine, clean_db):
    """Only one is_current memo per tender."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(
                "INSERT INTO memos (prompt_version, tender_id, version, is_current) "
                "VALUES ('v1', :t, 1, true)"
            ),
            {"t": tid},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO memos (prompt_version, tender_id, version, is_current) "
                "VALUES ('v1', :t, 2, true)"
            ),
            {"t": tid},
        )


def test_approvals_memo_unique(pg_engine, clean_db):
    """One approval per memo."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        mid = _new_memo(conn, tid)
        conn.execute(
            sa.text("INSERT INTO approvals (memo_id, decision) VALUES (:m, 'approved')"),
            {"m": mid},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(
            sa.text("INSERT INTO approvals (memo_id, decision) VALUES (:m, 'rejected')"),
            {"m": mid},
        )


def test_approvals_crm_deal_id_unique_when_not_null(pg_engine, clean_db):
    """crm_deal_id must be unique when not null."""
    deal_id = f"DEAL-{uuid.uuid4().hex}"
    with pg_engine.begin() as conn:
        tid1 = _new_tender(conn)
        mid1 = _new_memo(conn, tid1)
        conn.execute(
            sa.text(
                "INSERT INTO approvals (memo_id, decision, crm_deal_id) VALUES (:m, 'approved', :d)"
            ),
            {"m": mid1, "d": deal_id},
        )
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        tid2 = _new_tender(conn)
        mid2 = _new_memo(conn, tid2)
        conn.execute(
            sa.text(
                "INSERT INTO approvals (memo_id, decision, crm_deal_id) VALUES (:m, 'approved', :d)"
            ),
            {"m": mid2, "d": deal_id},
        )


# ─── FTS generated columns ───────────────────────────────────────────────────


def test_chunks_fts_dutch(pg_engine, clean_db):
    """A Dutch chunk produces Dutch-stemmed tsvector ('inschrijv' stem)."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        did = _new_document(conn, tid)
        conn.execute(
            sa.text(
                "INSERT INTO chunks "
                "(document_id, tender_id, chunk_index, language, content) "
                "VALUES (:d, :t, 1, 'nl', 'aanbestedingsleidraad inschrijving')"
            ),
            {"d": did, "t": tid},
        )
        fts = conn.execute(
            sa.text("SELECT fts::text FROM chunks WHERE document_id = :d"),
            {"d": did},
        ).scalar_one()
    assert fts is not None and "inschrijv" in fts


def test_chunks_fts_english(pg_engine, clean_db):
    """An English chunk produces English-stemmed tsvector ('run' stem for 'running')."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        did = _new_document(conn, tid)
        conn.execute(
            sa.text(
                "INSERT INTO chunks "
                "(document_id, tender_id, chunk_index, language, content) "
                "VALUES (:d, :t, 1, 'en', 'running requirements analysis')"
            ),
            {"d": did, "t": tid},
        )
        fts = conn.execute(
            sa.text("SELECT fts::text FROM chunks WHERE document_id = :d"),
            {"d": did},
        ).scalar_one()
    assert fts is not None and "run" in fts


def test_chunks_fts_simple_for_other_language(pg_engine, clean_db):
    """A chunk with language='other' uses the simple config (no stemming)."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        did = _new_document(conn, tid)
        conn.execute(
            sa.text(
                "INSERT INTO chunks "
                "(document_id, tender_id, chunk_index, language, content) "
                "VALUES (:d, :t, 1, 'other', 'running requirements')"
            ),
            {"d": did, "t": tid},
        )
        fts = conn.execute(
            sa.text("SELECT fts::text FROM chunks WHERE document_id = :d"),
            {"d": did},
        ).scalar_one()
    # simple config does not stem; 'running' is not reduced to 'run'
    assert fts is not None and "running" in fts


def test_company_kb_fts_dutch(pg_engine, clean_db):
    """company_kb fts column applies Dutch stemmer for language='nl'."""
    with pg_engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO company_kb "
                "(doc_slug, chunk_index, language, content, kb_version) "
                "VALUES ('kb-test', 1, 'nl', 'aanbestedingsleidraad inschrijving', 'v1')"
            )
        )
        fts = conn.execute(
            sa.text(
                "SELECT fts::text FROM company_kb WHERE doc_slug = 'kb-test' AND kb_version = 'v1'"
            )
        ).scalar_one()
    assert fts is not None and "inschrijv" in fts


# ─── cascade delete ───────────────────────────────────────────────────────────


def test_cascade_delete_from_tenders(pg_engine, clean_db):
    """Deleting a tender cascades to all dependent tables."""
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)

        conn.execute(
            sa.text("INSERT INTO lots (tender_id, lot_identifier) VALUES (:t, 'LOT-0001')"),
            {"t": tid},
        )
        conn.execute(
            sa.text("INSERT INTO contacts (tender_id, role) VALUES (:t, 'buyer')"),
            {"t": tid},
        )
        did = _new_document(conn, tid)
        conn.execute(
            sa.text("INSERT INTO document_pages (document_id, page_no) VALUES (:d, 1)"),
            {"d": did},
        )
        conn.execute(
            sa.text("INSERT INTO chunks (document_id, tender_id, chunk_index) VALUES (:d, :t, 1)"),
            {"d": did, "t": tid},
        )
        conn.execute(
            sa.text(
                "INSERT INTO assessments (prompt_version, tender_id, stage) "
                "VALUES ('v1', :t, 'screening')"
            ),
            {"t": tid},
        )
        mid = conn.execute(
            sa.text("INSERT INTO memos (prompt_version, tender_id) VALUES ('v1', :t) RETURNING id"),
            {"t": tid},
        ).scalar_one()
        conn.execute(
            sa.text("INSERT INTO memo_human_inputs (tender_id) VALUES (:t)"),
            {"t": tid},
        )

    with pg_engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM tenders WHERE id = :t"), {"t": tid})

    with pg_engine.connect() as conn:
        for table, col, val in [
            ("lots", "tender_id", tid),
            ("contacts", "tender_id", tid),
            ("documents", "tender_id", tid),
            ("document_pages", "document_id", did),
            ("chunks", "tender_id", tid),
            ("assessments", "tender_id", tid),
            ("memos", "tender_id", tid),
            ("memo_human_inputs", "tender_id", tid),
        ]:
            count = conn.execute(
                sa.text(f"SELECT count(*) FROM {table} WHERE {col} = :v"),  # noqa: S608
                {"v": val},
            ).scalar_one()
            assert count == 0, f"{table} still has rows after tender deleted (via {col})"

    # memos also referenced by approvals; check approvals for the memo we created
    with pg_engine.connect() as conn:
        count = conn.execute(
            sa.text("SELECT count(*) FROM approvals WHERE memo_id = :m"),
            {"m": mid},
        ).scalar_one()
        assert count == 0, "approvals still references the deleted memo"


# ─── prompt_version NOT NULL and non-blank (APD8a) ───────────────────────────

_PV_INSERTS = {
    "assessments": "INSERT INTO assessments (tender_id, stage{col}) VALUES (:t, 'screening'{val})",
    "memos": "INSERT INTO memos (tender_id{col}) VALUES (:t{val})",
}


@pytest.mark.parametrize("table", ["assessments", "memos"])
@pytest.mark.parametrize("version", [None, "", "   "])
def test_prompt_version_missing_or_blank_rejected(pg_engine, clean_db, table, version):
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
    if version is None:
        sql = _PV_INSERTS[table].format(col="", val="")
        params = {"t": tid}
    else:
        sql = _PV_INSERTS[table].format(col=", prompt_version", val=", :pv")
        params = {"t": tid, "pv": version}
    with pytest.raises(IntegrityError), pg_engine.begin() as conn:
        conn.execute(sa.text(sql), params)


@pytest.mark.parametrize(
    ("table", "version"),
    [("assessments", "screen_v1"), ("memos", "memo_v2+memo_reason_v2")],
)
def test_prompt_version_present_accepted(pg_engine, clean_db, table, version):
    with pg_engine.begin() as conn:
        tid = _new_tender(conn)
        conn.execute(
            sa.text(_PV_INSERTS[table].format(col=", prompt_version", val=", :pv")),
            {"t": tid, "pv": version},
        )


@pytest.mark.parametrize("table", ["assessments", "memos"])
def test_prompt_version_column_is_not_nullable(pg_engine, table):
    with pg_engine.connect() as conn:
        nullable = conn.execute(
            sa.text(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = :t "
                "AND column_name = 'prompt_version'"
            ),
            {"t": table},
        ).scalar_one()
    assert nullable == "NO"
