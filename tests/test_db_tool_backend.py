"""Tests for db.tool_backend.DbToolBackend (database.md B8).

Marked `db`; skipped when TEST_DATABASE_URL is not set.
Uses the `clean_db` fixture (truncates all tables before each test).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from agent.fakes import PLANTED_CONTACT
from agent.tools import ToolError, contact_keys
from db.tool_backend import DbToolBackend

pytestmark = pytest.mark.db

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FAKE_SHA = "a" * 64  # 64-hex-char placeholder


def _insert_tender(conn: sa.engine.Connection, **kwargs: Any) -> int:
    """Insert a minimal tender row; return its id."""
    defaults: dict[str, Any] = {
        "procedure_id": "PROC-001",
        "title": "Test tender",
        "buyer_name": "Gemeente Test",
        "procedure_type": "open",
        "deadline_at": None,
        "deadline_has_time": False,
        "estimated_value": None,
        "currency": None,
        "cpv_codes": [],
        "main_nature": "services",
        "status": "new",
    }
    defaults.update(kwargs)
    row = conn.execute(
        sa.text(
            """
            INSERT INTO tenders
                (procedure_id, title, buyer_name, procedure_type,
                 deadline_at, deadline_has_time, estimated_value,
                 currency, cpv_codes, main_nature, status)
            VALUES
                (:procedure_id, :title, :buyer_name, :procedure_type,
                 :deadline_at, :deadline_has_time, :estimated_value,
                 :currency, :cpv_codes, :main_nature, :status)
            RETURNING id
            """
        ),
        defaults,
    )
    return row.scalar_one()


def _insert_document(
    conn: sa.engine.Connection,
    tender_id: int,
    *,
    doc_type: str = "guideline",
    filename: str = "doc.pdf",
    page_kind: str = "page",
    sha256: str = FAKE_SHA,
    version_group: str = "",
) -> int:
    row = conn.execute(
        sa.text(
            """
            INSERT INTO documents
                (tender_id, filename, doc_type, page_kind, sha256, version_group)
            VALUES
                (:tender_id, :filename, :doc_type, :page_kind, :sha256, :version_group)
            RETURNING id
            """
        ),
        {
            "tender_id": tender_id,
            "filename": filename,
            "doc_type": doc_type,
            "page_kind": page_kind,
            "sha256": sha256,
            "version_group": version_group,
        },
    )
    return row.scalar_one()


def _insert_pages(conn: sa.engine.Connection, document_id: int, texts: list[str]) -> None:
    for page_no, text in enumerate(texts, 1):
        conn.execute(
            sa.text(
                """
                INSERT INTO document_pages (document_id, page_no, page_label, text)
                VALUES (:document_id, :page_no, :page_label, :text)
                """
            ),
            {
                "document_id": document_id,
                "page_no": page_no,
                "page_label": f"p{page_no}",
                "text": text,
            },
        )


def _insert_lot(
    conn: sa.engine.Connection,
    tender_id: int,
    lot_identifier: str = "LOT-0001",
    title: str = "Hoofdlot",
    estimated_value: str | None = None,
    duration_months: int | None = None,
) -> None:
    conn.execute(
        sa.text(
            """
            INSERT INTO lots (tender_id, lot_identifier, title, estimated_value, duration_months)
            VALUES (:tender_id, :lot_identifier, :title, :estimated_value, :duration_months)
            """
        ),
        {
            "tender_id": tender_id,
            "lot_identifier": lot_identifier,
            "title": title,
            "estimated_value": estimated_value,
            "duration_months": duration_months,
        },
    )


def _make_backend(engine: sa.engine.Engine) -> DbToolBackend:
    """Return a backend wired with no-op fake Searcher and KbSource."""
    searcher = MagicMock()
    searcher.search_tender.return_value = {"mode": "lexical", "passages": []}
    searcher.search_kb.return_value = {"mode": "lexical", "passages": []}
    kb = MagicMock()
    kb.facts.return_value = {}
    return DbToolBackend(engine, searcher=searcher, kb=kb)


# ---------------------------------------------------------------------------
# Fixtures from fakes.py that the brief mentions we must plant
# ---------------------------------------------------------------------------

PLANTED_CONTACT_NAME = PLANTED_CONTACT["contact_name"]
PLANTED_EMAIL = PLANTED_CONTACT["email"]
PLANTED_PHONE = PLANTED_CONTACT["phone"]

# ---------------------------------------------------------------------------
# Tests: get_tender
# ---------------------------------------------------------------------------


class TestGetTender:
    """Tests for DbToolBackend.get_tender."""

    def test_keys_match_fake_backend_plus_extras(self, clean_db: sa.engine.Engine) -> None:
        """get_tender has the fake's keys plus deadline_source, deadline_has_time, main_nature."""
        from agent.fakes import FakeBackend

        fake_result = FakeBackend().get_tender(42)
        # Keys the fake returns (minus tender_id, which the fake returns as a constant)
        fake_keys = set(fake_result.keys())

        # Insert a minimal tender and read it back
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-KT-001")

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)

        db_keys = set(result.keys())
        expected_extras = {"deadline_source", "deadline_has_time", "main_nature"}
        # All fake keys must be present
        for k in fake_keys:
            assert k in db_keys, f"expected key {k!r} in get_tender result"
        # Extra keys must also be present
        for k in expected_extras:
            assert k in db_keys, f"expected extra key {k!r} in get_tender result"

    def test_no_ground_truth_or_contact_key(self, clean_db: sa.engine.Engine) -> None:
        """contact_keys(result) == [] and no value equals the planted contact."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-KT-002", buyer_name=PLANTED_CONTACT_NAME)
            # Insert a contact row with planted data (should never surface in tool result)
            conn.execute(
                sa.text(
                    """
                    INSERT INTO contacts (tender_id, org_name, contact_name, email, phone)
                    VALUES (:tid, 'Org', :cn, :em, :ph)
                    """
                ),
                {
                    "tid": tid,
                    "cn": PLANTED_CONTACT_NAME,
                    "em": PLANTED_EMAIL,
                    "ph": PLANTED_PHONE,
                },
            )

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)

        # contact_keys guard
        found_contact_keys = contact_keys(result)
        assert found_contact_keys == [], f"contact keys found: {found_contact_keys}"

        # No value should equal the planted contact data
        all_values: list[str] = []

        def _collect(v: Any) -> None:
            if isinstance(v, str):
                all_values.append(v)
            elif isinstance(v, dict):
                for x in v.values():
                    _collect(x)
            elif isinstance(v, list):
                for x in v:
                    _collect(x)

        _collect(result)
        assert PLANTED_EMAIL not in all_values, "planted email found in get_tender result"
        assert PLANTED_PHONE not in all_values, "planted phone found in get_tender result"

    def test_no_ground_truth_columns(self, clean_db: sa.engine.Engine) -> None:
        """Result must not contain tenderned_detail, raw_notice, eforms_gt."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-KT-003")

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)

        forbidden = {"tenderned_detail", "raw_notice", "eforms_gt"}
        for k in forbidden:
            assert k not in result, f"forbidden key {k!r} found in get_tender result"

    def test_deadline_source_field(self, clean_db: sa.engine.Engine) -> None:
        """deadline_source is always 'TenderNed API'."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-KT-004")

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)
        assert result["deadline_source"] == "TenderNed API"

    def test_deadline_null_when_not_set(self, clean_db: sa.engine.Engine) -> None:
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-KT-005")

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)
        assert result["deadline_at"] is None

    def test_deadline_iso_amsterdam(self, clean_db: sa.engine.Engine) -> None:
        """deadline_at is returned as an ISO string in Europe/Amsterdam time."""
        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PROC-KT-006",
                deadline_at="2026-04-20 10:00:00+00",
                deadline_has_time=True,
            )

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)
        # 10:00 UTC = 12:00 Amsterdam (+02 in summer)
        assert result["deadline_at"] is not None
        assert "2026-04-20" in result["deadline_at"]

    def test_lots_returned(self, clean_db: sa.engine.Engine) -> None:
        """get_tender includes lot_identifier, title, estimated_value, duration_months."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-KT-007")
            _insert_lot(conn, tid, "LOT-0001", "Main lot", "100000.00", 12)

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)
        assert len(result["lots"]) == 1
        lot = result["lots"][0]
        assert lot["lot_identifier"] == "LOT-0001"
        assert lot["title"] == "Main lot"
        assert lot["estimated_value"] == "100000.00"
        assert lot["duration_months"] == 12

    def test_tender_not_found_raises_tool_error(self, clean_db: sa.engine.Engine) -> None:
        backend = _make_backend(clean_db)
        with pytest.raises(ToolError, match="not found"):
            backend.get_tender(999_999)


# ---------------------------------------------------------------------------
# Tests: read_document_pages
# ---------------------------------------------------------------------------


class TestReadDocumentPages:
    """Tests for DbToolBackend.read_document_pages."""

    def test_another_tenders_document_raises_tool_error(self, clean_db: sa.engine.Engine) -> None:
        """A document that belongs to a different tender raises ToolError."""
        with clean_db.begin() as conn:
            tid1 = _insert_tender(conn, procedure_id="PROC-RDP-001")
            tid2 = _insert_tender(conn, procedure_id="PROC-RDP-002")
            doc_id = _insert_document(conn, tid2, sha256="b" * 64)
            _insert_pages(conn, doc_id, ["page one"])

        backend = _make_backend(clean_db)
        with pytest.raises(ToolError, match=str(doc_id)):
            backend.read_document_pages(tid1, doc_id, 1, 1)

    def test_notice_document_raises_tool_error(self, clean_db: sa.engine.Engine) -> None:
        """A document with doc_type='notice' is refused (ARCHITECTURE.md 2.10)."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-RDP-003")
            doc_id = _insert_document(conn, tid, doc_type="notice", sha256="c" * 64)
            _insert_pages(conn, doc_id, ["notice text"])

        backend = _make_backend(clean_db)
        with pytest.raises(ToolError, match=str(doc_id)):
            backend.read_document_pages(tid, doc_id, 1, 1)

    def test_pages_out_of_range_are_absent(self, clean_db: sa.engine.Engine) -> None:
        """Requesting pages 3-4 from a 3-page document returns only page 3."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-RDP-004")
            doc_id = _insert_document(conn, tid, sha256="d" * 64)
            _insert_pages(conn, doc_id, ["page one", "page two", "page three"])

        backend = _make_backend(clean_db)
        result = backend.read_document_pages(tid, doc_id, 3, 4)
        assert len(result["pages"]) == 1
        assert result["pages"][0]["page"] == 3

    def test_result_shape(self, clean_db: sa.engine.Engine) -> None:
        """Result has document_id, filename, doc_type, page_kind, pages."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-RDP-005")
            doc_id = _insert_document(
                conn,
                tid,
                filename="Leidraad.pdf",
                doc_type="guideline",
                page_kind="page",
                sha256="e" * 64,
            )
            _insert_pages(conn, doc_id, ["intro", "requirements"])

        backend = _make_backend(clean_db)
        result = backend.read_document_pages(tid, doc_id, 1, 2)
        assert result["document_id"] == doc_id
        assert result["filename"] == "Leidraad.pdf"
        assert result["doc_type"] == "guideline"
        assert result["page_kind"] == "page"
        assert len(result["pages"]) == 2
        page = result["pages"][0]
        assert "page" in page
        assert "label" in page
        assert "text" in page

    def test_pages_all_in_range(self, clean_db: sa.engine.Engine) -> None:
        """Requesting all 3 pages of a 3-page document returns all 3."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-RDP-006")
            doc_id = _insert_document(conn, tid, sha256="f" * 64)
            _insert_pages(conn, doc_id, ["A", "B", "C"])

        backend = _make_backend(clean_db)
        result = backend.read_document_pages(tid, doc_id, 1, 3)
        assert [p["page"] for p in result["pages"]] == [1, 2, 3]

    def test_non_existent_document_raises_tool_error(self, clean_db: sa.engine.Engine) -> None:
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-RDP-007")

        backend = _make_backend(clean_db)
        with pytest.raises(ToolError, match="999999"):
            backend.read_document_pages(tid, 999_999, 1, 1)


# ---------------------------------------------------------------------------
# Tests: delegation methods
# ---------------------------------------------------------------------------


class TestDelegation:
    """search_tender_docs, search_company_kb and get_company_facts delegate correctly."""

    def test_search_tender_docs_delegates_to_searcher(self, clean_db: sa.engine.Engine) -> None:
        searcher = MagicMock()
        expected = {"mode": "lexical", "passages": [{"chunk_id": 1}]}
        searcher.search_tender.return_value = expected

        kb = MagicMock()
        kb.facts.return_value = {}

        backend = DbToolBackend(clean_db, searcher=searcher, kb=kb)
        result = backend.search_tender_docs(42, "ISO certificaat", ["guideline"], 5)

        searcher.search_tender.assert_called_once_with(42, "ISO certificaat", ["guideline"], 5)
        assert result == expected

    def test_search_company_kb_delegates_to_searcher(self, clean_db: sa.engine.Engine) -> None:
        searcher = MagicMock()
        expected = {"mode": "lexical", "passages": [{"kb_id": 7}]}
        searcher.search_kb.return_value = expected

        kb = MagicMock()
        kb.facts.return_value = {}

        backend = DbToolBackend(clean_db, searcher=searcher, kb=kb)
        result = backend.search_company_kb("omzet", ["financial"], 3)

        searcher.search_kb.assert_called_once_with("omzet", ["financial"], 3)
        assert result == expected

    def test_get_company_facts_delegates_to_kb(self, clean_db: sa.engine.Engine) -> None:
        searcher = MagicMock()
        searcher.search_tender.return_value = {}
        searcher.search_kb.return_value = {}

        kb = MagicMock()
        expected = {"turnover": {"value": {"2024": 4500000}, "kb_id": 10}}
        kb.facts.return_value = expected

        backend = DbToolBackend(clean_db, searcher=searcher, kb=kb)
        result = backend.get_company_facts(["turnover"])

        kb.facts.assert_called_once_with(["turnover"])
        assert result == expected


# ---------------------------------------------------------------------------
# Tests: privacy – no value equals planted contact data at any depth
# ---------------------------------------------------------------------------


class TestPrivacy:
    """The planted contact's email and phone never appear in any tool result value."""

    def test_planted_contact_not_in_get_tender_values(self, clean_db: sa.engine.Engine) -> None:
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PROC-PRIV-001")
            # Plant contact data in the contacts table
            conn.execute(
                sa.text(
                    """
                    INSERT INTO contacts (tender_id, org_name, contact_name, email, phone)
                    VALUES (:tid, 'Org B.V.', :cn, :em, :ph)
                    """
                ),
                {
                    "tid": tid,
                    "cn": PLANTED_CONTACT_NAME,
                    "em": PLANTED_EMAIL,
                    "ph": PLANTED_PHONE,
                },
            )

        backend = _make_backend(clean_db)
        result = backend.get_tender(tid)

        def _all_str_values(v: Any) -> list[str]:
            if isinstance(v, str):
                return [v]
            if isinstance(v, dict):
                return [s for x in v.values() for s in _all_str_values(x)]
            if isinstance(v, list):
                return [s for x in v for s in _all_str_values(x)]
            return []

        all_values = _all_str_values(result)
        assert PLANTED_EMAIL not in all_values
        assert PLANTED_PHONE not in all_values
