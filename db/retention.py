"""Retention jobs for Tender Copilot (database.md B9).

Three functions that are called at the end of the daily job:

- `purge_contacts`  – Q14 / documents.md DD9: delete contact rows whose
  ``purge_after`` date is in the past.
- `purge_documents` – DB6 / APD7: delete raw files, pages and chunks for
  tenders that are past their retention date and have no approved memo.
- `purge_payloads`  – delegate to `PayloadStore.purge` (existing 30-day rule).

Privacy note: this module is one of exactly two places in `db/` that may name
the ``contacts`` table (the other is `db/tender_store.TenderStore.contact_rows`).
The nightly rule-2 test checks that no other module contains such SQL.
"""

from __future__ import annotations

import contextlib
import os
import re
from datetime import date
from pathlib import Path

import sqlalchemy as sa

from llm.log import PayloadStore

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DOCUMENTS_DIR_ENV = "DOCUMENTS_DIR"
_DOCUMENTS_DIR_DEFAULT = "data/raw/documents"

# A file stored by the document sink is named <sha256>.<ext>:
# 64 lower-hex chars, a dot, then 1-10 word chars.
_STORED_FILE = re.compile(r"^[0-9a-f]{64}\.[a-z0-9]{1,10}$")

# Retention periods (days).
_CLOSING_DATE_RETENTION = 183
_PUBLICATION_DATE_RETENTION = 365

# Sentinel path fragment that must never appear in a retention root.
_SNAPSHOT_FRAGMENT = "data/snapshot"


def _documents_dir() -> Path:
    """Return the base directory for downloaded documents.

    Reads ``DOCUMENTS_DIR`` from the process environment; falls back to
    ``data/raw/documents`` relative to the repository root (two levels up from
    this file).  The variable is optional, so no error is raised when absent.
    """
    raw = os.environ.get(DOCUMENTS_DIR_ENV, "")
    if raw:
        return Path(raw)
    repo_root = Path(__file__).resolve().parent.parent
    return repo_root / _DOCUMENTS_DIR_DEFAULT


# ---------------------------------------------------------------------------
# purge_contacts
# ---------------------------------------------------------------------------


def purge_contacts(conn: sa.engine.Connection, today: date) -> int:
    """Delete contact rows whose ``purge_after`` date is strictly before *today*.

    Returns the number of rows deleted.
    """
    result = conn.execute(
        sa.text("DELETE FROM contacts WHERE purge_after < :today"),
        {"today": today},
    )
    return result.rowcount


# ---------------------------------------------------------------------------
# purge_documents
# ---------------------------------------------------------------------------


def purge_documents(conn: sa.engine.Connection, root: Path, today: date) -> int:
    """Delete raw files, pages and chunks for tenders past their retention date.

    Retention rules (DB6, APD7):
    - If the tender has a ``deadline_at``: delete 183 days after the closing date.
    - Otherwise: delete 365 days after ``published_at``; tenders with neither
      date are skipped.

    A tender is **not** purged when any of these conditions holds:
    - ``in_snapshot`` is true.
    - There is an ``approvals`` row with ``decision = 'approved'`` for a memo
      belonging to this tender.
    - Its retention date has not yet passed.

    For each eligible tender the function:
    1. Deletes physical files under ``DOCUMENTS_DIR/<tender_id>/`` whose names
       match ``<sha256>.<ext>`` **and** whose path is recorded in
       ``documents.storage_path``.  Symlinks are never followed.
    2. Deletes ``document_pages`` rows (via CASCADE from ``chunks``/``documents``
       only where storage_path is non-null, but we target the join directly).
    3. Deletes ``chunks`` rows for the tender.
    4. Sets ``documents.storage_path = NULL`` for the purged rows; the document
       row itself is kept for audit.

    Parameters
    ----------
    conn:
        An open SQLAlchemy connection (within a transaction managed by the
        caller).
    root:
        The base directory under which per-tender folders live.  Must **not**
        be (or live inside) ``data/snapshot``.
    today:
        The reference date.  Pass ``datetime.date.today()`` from the daily job.

    Returns
    -------
    int
        Number of tenders whose documents were purged.
    """
    # Safety: refuse to delete files inside the snapshot directory.
    root_resolved = root.resolve()
    root_str = str(root_resolved)
    if _SNAPSHOT_FRAGMENT in root_str.replace("\\", "/"):
        raise ValueError(f"purge_documents refuses a root inside data/snapshot: {root!r}")

    # Find tenders that are past their retention date and have no approved memo.
    rows = (
        conn.execute(
            sa.text(
                """
            SELECT
                t.id                    AS tender_id,
                t.deadline_at,
                t.published_at
            FROM tenders t
            WHERE t.in_snapshot = FALSE
              AND NOT EXISTS (
                  SELECT 1
                  FROM   memos m
                  JOIN   approvals a ON a.memo_id = m.id
                  WHERE  m.tender_id = t.id
                    AND  a.decision  = 'approved'
              )
              AND (
                  -- closing date + 183 days
                  (t.deadline_at IS NOT NULL
                   AND t.deadline_at::date + :closing_days < :today)
                  OR
                  -- publication date + 365 days (no closing date)
                  (t.deadline_at IS NULL
                   AND t.published_at IS NOT NULL
                   AND t.published_at::date + :pub_days < :today)
              )
            """
            ),
            {
                "closing_days": _CLOSING_DATE_RETENTION,
                "pub_days": _PUBLICATION_DATE_RETENTION,
                "today": today,
            },
        )
        .mappings()
        .all()
    )

    purged_count = 0

    for row in rows:
        tender_id: int = row["tender_id"]

        # --- 1. Collect storage_path values recorded in documents ---
        doc_rows = (
            conn.execute(
                sa.text(
                    """
                SELECT id, storage_path
                FROM   documents
                WHERE  tender_id = :tender_id
                  AND  storage_path IS NOT NULL
                """
                ),
                {"tender_id": tender_id},
            )
            .mappings()
            .all()
        )

        recorded_paths: set[str] = {r["storage_path"] for r in doc_rows}

        # --- 2. Delete physical files ---
        tender_dir = root / str(tender_id)
        if tender_dir.exists() and not tender_dir.is_symlink():
            for child in list(tender_dir.iterdir()):
                # Never follow symlinks.
                if child.is_symlink():
                    continue
                # Only files whose name matches <sha256>.<ext>
                if not _STORED_FILE.match(child.name):
                    continue
                # Only files recorded in documents.storage_path
                if str(child) not in recorded_paths and str(child.resolve()) not in recorded_paths:
                    continue
                with contextlib.suppress(OSError):
                    child.unlink()

        # --- 3. Delete chunks ---
        conn.execute(
            sa.text("DELETE FROM chunks WHERE tender_id = :tender_id"),
            {"tender_id": tender_id},
        )

        # --- 4. Delete document_pages for this tender's documents ---
        conn.execute(
            sa.text(
                """
                DELETE FROM document_pages
                WHERE document_id IN (
                    SELECT id FROM documents WHERE tender_id = :tender_id
                )
                """
            ),
            {"tender_id": tender_id},
        )

        # --- 5. Null out storage_path; keep the document row for audit ---
        conn.execute(
            sa.text(
                """
                UPDATE documents
                SET    storage_path = NULL
                WHERE  tender_id = :tender_id
                  AND  storage_path IS NOT NULL
                """
            ),
            {"tender_id": tender_id},
        )

        purged_count += 1

    return purged_count


# ---------------------------------------------------------------------------
# purge_payloads
# ---------------------------------------------------------------------------


def purge_payloads(store: PayloadStore, today: date) -> list[str]:
    """Remove dated payload folders older than ``PAYLOAD_RETENTION_DAYS``.

    Delegates entirely to ``PayloadStore.purge``; the 30-day rule lives there.

    Returns
    -------
    list[str]
        The folder names (``YYYY-MM-DD``) that were removed.
    """
    return store.purge(today=today)
