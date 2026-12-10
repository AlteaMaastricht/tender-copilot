"""Tests for db.retention (database.md B9).

Marked ``db``; skipped when TEST_DATABASE_URL is not set.
Uses the ``clean_db`` fixture (truncates all tables before each test).
"""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from db.retention import purge_contacts, purge_documents, purge_payloads

# The db marker is applied per-class below; purge_payloads tests need no database.

# ---------------------------------------------------------------------------
# Insert helpers
# ---------------------------------------------------------------------------


def _insert_tender(
    conn: sa.engine.Connection,
    *,
    procedure_id: str,
    deadline_at: str | None = None,
    published_at: str | None = None,
    in_snapshot: bool = False,
) -> int:
    row = conn.execute(
        sa.text(
            """
            INSERT INTO tenders
                (procedure_id, status, in_snapshot, deadline_at, published_at)
            VALUES
                (:procedure_id, 'new', :in_snapshot, :deadline_at, :published_at)
            RETURNING id
            """
        ),
        {
            "procedure_id": procedure_id,
            "in_snapshot": in_snapshot,
            "deadline_at": deadline_at,
            "published_at": published_at,
        },
    )
    return row.scalar_one()


def _insert_document(
    conn: sa.engine.Connection,
    tender_id: int,
    *,
    sha256: str,
    storage_path: str | None = None,
    version_group: str = "",
) -> int:
    row = conn.execute(
        sa.text(
            """
            INSERT INTO documents
                (tender_id, sha256, version_group, storage_path)
            VALUES
                (:tender_id, :sha256, :version_group, :storage_path)
            RETURNING id
            """
        ),
        {
            "tender_id": tender_id,
            "sha256": sha256,
            "version_group": version_group,
            "storage_path": storage_path,
        },
    )
    return row.scalar_one()


def _insert_page(conn: sa.engine.Connection, document_id: int, page_no: int = 1) -> int:
    row = conn.execute(
        sa.text(
            """
            INSERT INTO document_pages (document_id, page_no, text)
            VALUES (:document_id, :page_no, 'some text')
            RETURNING id
            """
        ),
        {"document_id": document_id, "page_no": page_no},
    )
    return row.scalar_one()


def _insert_chunk(conn: sa.engine.Connection, tender_id: int, document_id: int) -> int:
    row = conn.execute(
        sa.text(
            """
            INSERT INTO chunks (tender_id, document_id, chunk_index, content)
            VALUES (:tender_id, :document_id, 1, 'chunk text')
            RETURNING id
            """
        ),
        {"tender_id": tender_id, "document_id": document_id},
    )
    return row.scalar_one()


def _insert_contact(
    conn: sa.engine.Connection,
    tender_id: int,
    *,
    purge_after: str | None = None,
) -> int:
    row = conn.execute(
        sa.text(
            """
            INSERT INTO contacts (tender_id, org_name, purge_after)
            VALUES (:tender_id, 'Org B.V.', :purge_after)
            RETURNING id
            """
        ),
        {"tender_id": tender_id, "purge_after": purge_after},
    )
    return row.scalar_one()


def _insert_approved_memo(conn: sa.engine.Connection, tender_id: int) -> None:
    """Insert a memo + approvals row (approved) for the given tender."""
    # We need a valid assessment row first (not null prompt_version)
    assessment_id = conn.execute(
        sa.text(
            """
            INSERT INTO assessments
                (tender_id, stage, is_current, output, schema_version, prompt_version, model)
            VALUES
                (:tender_id, 'screening', true, '{}', '2026-11-14', 'screen_v1', 'claude-test')
            RETURNING id
            """
        ),
        {"tender_id": tender_id},
    ).scalar_one()

    memo_id = conn.execute(
        sa.text(
            """
            INSERT INTO memos
                (tender_id, version, is_current, content, recommendation,
                 fit_score_min, fit_score_max, citations_total, citations_verified,
                 prompt_version, model)
            VALUES
                (:tender_id, 1, true, '{}', 'bid',
                 60, 80, 2, 2, 'memo_v1', 'claude-test')
            RETURNING id
            """
        ),
        {"tender_id": tender_id},
    ).scalar_one()

    conn.execute(
        sa.text(
            """
            INSERT INTO approvals (memo_id, decision, decided_by, crm_status)
            VALUES (:memo_id, 'approved', 'arthur', 'not_applicable')
            """
        ),
        {"memo_id": memo_id},
    )

    # Silence unused variable warning
    _ = assessment_id


def _count_pages(conn: sa.engine.Connection, document_id: int) -> int:
    return conn.execute(
        sa.text("SELECT COUNT(*) FROM document_pages WHERE document_id = :did"),
        {"did": document_id},
    ).scalar_one()


def _count_chunks(conn: sa.engine.Connection, tender_id: int) -> int:
    return conn.execute(
        sa.text("SELECT COUNT(*) FROM chunks WHERE tender_id = :tid"),
        {"tid": tender_id},
    ).scalar_one()


def _get_storage_path(conn: sa.engine.Connection, document_id: int) -> Any:
    return conn.execute(
        sa.text("SELECT storage_path FROM documents WHERE id = :did"),
        {"did": document_id},
    ).scalar_one()


# Helpers for real 64-hex SHA values
def _sha(char: str) -> str:
    return char * 64


# ---------------------------------------------------------------------------
# Tests: purge_contacts
# ---------------------------------------------------------------------------


@pytest.mark.db
class TestPurgeContacts:
    """purge_contacts deletes rows past purge_after and keeps the rest."""

    TODAY = datetime.date(2026, 12, 10)

    def test_past_purge_after_deleted(self, clean_db: sa.engine.Engine) -> None:
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PC-001")
            cid = _insert_contact(conn, tid, purge_after="2026-12-09")
            count = purge_contacts(conn, self.TODAY)

        assert count == 1
        with clean_db.connect() as conn:
            remaining = conn.execute(
                sa.text("SELECT id FROM contacts WHERE id = :cid"), {"cid": cid}
            ).fetchone()
        assert remaining is None

    def test_equal_purge_after_kept(self, clean_db: sa.engine.Engine) -> None:
        """purge_after == today means strictly-before is not met; row is kept."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PC-002")
            cid = _insert_contact(conn, tid, purge_after="2026-12-10")
            count = purge_contacts(conn, self.TODAY)

        assert count == 0
        with clean_db.connect() as conn:
            remaining = conn.execute(
                sa.text("SELECT id FROM contacts WHERE id = :cid"), {"cid": cid}
            ).fetchone()
        assert remaining is not None

    def test_future_purge_after_kept(self, clean_db: sa.engine.Engine) -> None:
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PC-003")
            cid = _insert_contact(conn, tid, purge_after="2027-01-01")
            count = purge_contacts(conn, self.TODAY)

        assert count == 0
        with clean_db.connect() as conn:
            remaining = conn.execute(
                sa.text("SELECT id FROM contacts WHERE id = :cid"), {"cid": cid}
            ).fetchone()
        assert remaining is not None

    def test_null_purge_after_kept(self, clean_db: sa.engine.Engine) -> None:
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PC-004")
            cid = _insert_contact(conn, tid, purge_after=None)
            count = purge_contacts(conn, self.TODAY)

        assert count == 0
        with clean_db.connect() as conn:
            remaining = conn.execute(
                sa.text("SELECT id FROM contacts WHERE id = :cid"), {"cid": cid}
            ).fetchone()
        assert remaining is not None

    def test_mixed_contacts(self, clean_db: sa.engine.Engine) -> None:
        """Only the past row is deleted; the future row survives."""
        with clean_db.begin() as conn:
            tid = _insert_tender(conn, procedure_id="PC-005")
            cid_old = _insert_contact(conn, tid, purge_after="2026-01-01")
            cid_new = _insert_contact(conn, tid, purge_after="2027-06-01")
            count = purge_contacts(conn, self.TODAY)

        assert count == 1
        with clean_db.connect() as conn:
            gone = conn.execute(
                sa.text("SELECT id FROM contacts WHERE id = :cid"), {"cid": cid_old}
            ).fetchone()
            kept = conn.execute(
                sa.text("SELECT id FROM contacts WHERE id = :cid"), {"cid": cid_new}
            ).fetchone()
        assert gone is None
        assert kept is not None


# ---------------------------------------------------------------------------
# Tests: purge_documents
# ---------------------------------------------------------------------------


@pytest.mark.db
class TestPurgeDocuments:
    """purge_documents implements DB6 retention logic."""

    # today: 2026-12-10
    TODAY = datetime.date(2026, 12, 10)
    # 200 days before today = 2026-05-24
    CLOSED_200_DAYS_AGO = "2026-05-24 10:00:00+00"
    # 100 days ago = 2026-09-01 — still inside the 183-day window (not yet expired)
    CLOSED_100_DAYS_AGO = "2026-09-01 10:00:00+00"

    def test_tender_closed_200_days_purged(
        self, clean_db: sa.engine.Engine, tmp_path: Path
    ) -> None:
        """Files gone, pages and chunks gone; document row kept with storage_path NULL."""
        sha = _sha("a")
        file_name = f"{sha}.pdf"

        # Create the physical file
        tender_dir = tmp_path / "1"  # placeholder; we'll use real id below
        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-001",
                deadline_at=self.CLOSED_200_DAYS_AGO,
            )

        tender_dir = tmp_path / str(tid)
        tender_dir.mkdir()
        file_path = tender_dir / file_name
        file_path.write_text("content")

        with clean_db.begin() as conn:
            doc_id = _insert_document(conn, tid, sha256=sha, storage_path=str(file_path))
            _insert_page(conn, doc_id)
            _insert_chunk(conn, tid, doc_id)
            count = purge_documents(conn, tmp_path, self.TODAY)

        assert count == 1
        assert not file_path.exists(), "physical file should be deleted"

        with clean_db.connect() as conn:
            # Document row still exists
            doc_row = (
                conn.execute(
                    sa.text("SELECT id, storage_path FROM documents WHERE id = :did"),
                    {"did": doc_id},
                )
                .mappings()
                .one_or_none()
            )
            assert doc_row is not None, "document row must be kept for audit"
            assert doc_row["storage_path"] is None, "storage_path must be nulled"

            # Pages gone
            assert _count_pages(conn, doc_id) == 0, "document_pages must be deleted"
            # Chunks gone
            assert _count_chunks(conn, tid) == 0, "chunks must be deleted"

    def test_tender_with_approved_memo_kept(
        self, clean_db: sa.engine.Engine, tmp_path: Path
    ) -> None:
        """A tender with an approved memo is never purged."""
        sha = _sha("b")
        file_name = f"{sha}.pdf"

        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-002",
                deadline_at=self.CLOSED_200_DAYS_AGO,
            )
            tender_dir = tmp_path / str(tid)
            tender_dir.mkdir()
            file_path = tender_dir / file_name
            file_path.write_text("content")

            doc_id = _insert_document(conn, tid, sha256=sha, storage_path=str(file_path))
            _insert_page(conn, doc_id)
            _insert_approved_memo(conn, tid)
            count = purge_documents(conn, tmp_path, self.TODAY)

        assert count == 0
        assert file_path.exists(), "file must not be deleted (approved memo)"

        with clean_db.connect() as conn:
            assert _count_pages(conn, doc_id) == 1
            assert _get_storage_path(conn, doc_id) is not None

    def test_in_snapshot_tender_kept(self, clean_db: sa.engine.Engine, tmp_path: Path) -> None:
        """in_snapshot tenders are never purged."""
        sha = _sha("c")
        file_name = f"{sha}.pdf"

        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-003",
                deadline_at=self.CLOSED_200_DAYS_AGO,
                in_snapshot=True,
            )
            tender_dir = tmp_path / str(tid)
            tender_dir.mkdir()
            file_path = tender_dir / file_name
            file_path.write_text("content")

            doc_id = _insert_document(conn, tid, sha256=sha, storage_path=str(file_path))
            _insert_page(conn, doc_id)
            count = purge_documents(conn, tmp_path, self.TODAY)

        assert count == 0
        assert file_path.exists(), "snapshot file must not be deleted"

        with clean_db.connect() as conn:
            assert _count_pages(conn, doc_id) == 1

    def test_symlink_in_folder_not_followed(
        self, clean_db: sa.engine.Engine, tmp_path: Path
    ) -> None:
        """A symlink inside the tender folder is not deleted; its target survives."""
        sha = _sha("d")
        file_name = f"{sha}.pdf"

        # Create the target file outside tmp_path
        outside_dir = tmp_path / "outside"
        outside_dir.mkdir()
        outside_target = outside_dir / "sensitive.pdf"
        outside_target.write_text("sensitive content")

        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-004",
                deadline_at=self.CLOSED_200_DAYS_AGO,
            )

        tender_dir = tmp_path / str(tid)
        tender_dir.mkdir()
        symlink = tender_dir / file_name
        symlink.symlink_to(outside_target)

        with clean_db.begin() as conn:
            # Record the symlink path in documents.storage_path
            doc_id = _insert_document(conn, tid, sha256=sha, storage_path=str(symlink))
            _insert_page(conn, doc_id)
            purge_documents(conn, tmp_path, self.TODAY)

        # The symlink itself may be gone (or kept), but the target must survive
        assert outside_target.exists(), "target of symlink outside tmp_path must survive"

    def test_file_not_in_storage_path_left_alone(
        self, clean_db: sa.engine.Engine, tmp_path: Path
    ) -> None:
        """A matching filename not recorded in documents.storage_path is left alone."""
        sha_recorded = _sha("e")
        sha_unrecorded = _sha("f")

        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-005",
                deadline_at=self.CLOSED_200_DAYS_AGO,
            )

        tender_dir = tmp_path / str(tid)
        tender_dir.mkdir()

        recorded_file = tender_dir / f"{sha_recorded}.pdf"
        recorded_file.write_text("recorded")

        unrecorded_file = tender_dir / f"{sha_unrecorded}.pdf"
        unrecorded_file.write_text("unrecorded, should survive")

        with clean_db.begin() as conn:
            doc_id = _insert_document(
                conn,
                tid,
                sha256=sha_recorded,
                storage_path=str(recorded_file),
            )
            _insert_page(conn, doc_id)
            purge_documents(conn, tmp_path, self.TODAY)

        assert not recorded_file.exists(), "recorded file must be deleted"
        assert unrecorded_file.exists(), "unrecorded file must be left alone"

    def test_refuses_snapshot_root(self, clean_db: sa.engine.Engine, tmp_path: Path) -> None:
        """purge_documents raises ValueError for a root inside data/snapshot."""
        snapshot_root = tmp_path / "data" / "snapshot" / "documents"
        snapshot_root.mkdir(parents=True)
        with clean_db.begin() as conn, pytest.raises(ValueError, match="data/snapshot"):
            purge_documents(conn, snapshot_root, self.TODAY)

    def test_tender_closed_inside_window_not_purged(
        self, clean_db: sa.engine.Engine, tmp_path: Path
    ) -> None:
        """A tender closed only 100 days ago is within the 183-day window – not purged."""
        sha = _sha("9")
        file_name = f"{sha}.pdf"

        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-006",
                deadline_at=self.CLOSED_100_DAYS_AGO,
            )

        tender_dir = tmp_path / str(tid)
        tender_dir.mkdir()
        file_path = tender_dir / file_name
        file_path.write_text("content")

        with clean_db.begin() as conn:
            doc_id = _insert_document(conn, tid, sha256=sha, storage_path=str(file_path))
            _insert_page(conn, doc_id)
            count = purge_documents(conn, tmp_path, self.TODAY)

        assert count == 0
        assert file_path.exists()
        with clean_db.connect() as conn:
            assert _count_pages(conn, doc_id) == 1

    def test_no_deadline_uses_publication_date(
        self, clean_db: sa.engine.Engine, tmp_path: Path
    ) -> None:
        """Without a closing date, 365 days after published_at triggers the purge."""
        # 370 days before today
        pub_date_370_ago = "2025-12-05"  # 2026-12-10 - 370 days
        sha = _sha("7")
        file_name = f"{sha}.pdf"

        with clean_db.begin() as conn:
            tid = _insert_tender(
                conn,
                procedure_id="PD-007",
                deadline_at=None,
                published_at=pub_date_370_ago,
            )

        tender_dir = tmp_path / str(tid)
        tender_dir.mkdir()
        file_path = tender_dir / file_name
        file_path.write_text("content")

        with clean_db.begin() as conn:
            doc_id = _insert_document(conn, tid, sha256=sha, storage_path=str(file_path))
            _insert_page(conn, doc_id)
            count = purge_documents(conn, tmp_path, self.TODAY)

        assert count == 1
        assert not file_path.exists()
        with clean_db.connect() as conn:
            assert _count_pages(conn, doc_id) == 0


# ---------------------------------------------------------------------------
# Tests: purge_payloads
# ---------------------------------------------------------------------------


class TestPurgePayloads:
    """purge_payloads delegates to PayloadStore.purge."""

    def test_delegates_to_payload_store(self, tmp_path: Path) -> None:
        """purge_payloads returns whatever PayloadStore.purge returns."""
        from llm.log import PayloadStore

        store = PayloadStore(root=tmp_path / "payloads")
        # Write two dated folders: one old, one recent
        today = datetime.date(2026, 12, 10)
        store.write({"req": "old"}, today=datetime.date(2026, 11, 1))
        store.write({"req": "recent"}, today=datetime.date(2026, 12, 9))

        removed = purge_payloads(store, today)
        # The folder older than 30 days (2026-11-01) should be removed
        assert len(removed) == 1
        assert removed[0] == "2026-11-01"

    def test_empty_store_returns_empty(self, tmp_path: Path) -> None:
        from llm.log import PayloadStore

        store = PayloadStore(root=tmp_path / "empty_payloads")
        removed = purge_payloads(store, datetime.date(2026, 12, 10))
        assert removed == []
