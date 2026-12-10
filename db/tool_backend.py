"""Database-backed tool backend for the agent loop (database.md B8).

Implements `agent.tools.ToolBackend` by reading from Postgres.  Search and KB
calls are delegated to the caller-supplied `Searcher` and `KbSource`; the backend
only handles the structured queries that need direct SQL access.

Privacy rules enforced here:
- `get_tender` selects explicit columns; never `tenderned_detail`, `raw_notice`,
  `eforms_gt`, or anything from `contacts`.
- `read_document_pages` refuses `notice` documents (ARCHITECTURE.md 2.10) and
  enforces tender ownership.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from agent.tools import ToolError
from rag.kb import KbSource
from rag.search import Searcher

# Europe/Amsterdam UTC offsets (database.md B8: deadline_at in Amsterdam ISO).
# We use zoneinfo if available (Python 3.9+); fall back gracefully.
try:
    from zoneinfo import ZoneInfo

    _AMS = ZoneInfo("Europe/Amsterdam")
except Exception:  # pragma: no cover – only on platforms without tzdata
    _AMS = None  # type: ignore[assignment]


def _iso_amsterdam(ts: Any) -> str | None:
    """Convert a UTC-aware datetime to an ISO-8601 string in Europe/Amsterdam.

    Returns None when `ts` is None.
    """
    if ts is None:
        return None
    if _AMS is not None:
        return ts.astimezone(_AMS).isoformat()
    return ts.isoformat()  # pragma: no cover


class DbToolBackend:
    """Read-only tool backend over the Postgres schema.

    Parameters
    ----------
    engine:
        A pooled SQLAlchemy engine (from `db.engine.make_engine`).
    searcher:
        A `rag.search.Searcher` for `search_tender_docs` and `search_company_kb`.
    kb:
        A `kb.kb.KbSource` for `get_company_facts`.
    """

    def __init__(self, engine: sa.engine.Engine, *, searcher: Searcher, kb: KbSource) -> None:
        self._engine = engine
        self._searcher = searcher
        self._kb = kb

    # ------------------------------------------------------------------
    # get_tender
    # ------------------------------------------------------------------

    def get_tender(self, tender_id: int) -> dict[str, Any]:
        """Return structured notice data for one tender.

        Shape mirrors `agent.fakes.FakeBackend.get_tender` plus the extra fields
        `deadline_source`, `deadline_has_time` and `main_nature`.

        Never selects `tenderned_detail`, `raw_notice`, `eforms_gt` or any column
        from `contacts`.
        """
        with self._engine.connect() as conn:
            row = (
                conn.execute(
                    sa.text(
                        """
                    SELECT
                        id              AS tender_id,
                        title,
                        buyer_name,
                        procedure_type,
                        deadline_at,
                        deadline_has_time,
                        estimated_value,
                        currency,
                        cpv_codes,
                        main_nature
                    FROM tenders
                    WHERE id = :tender_id
                    """
                    ),
                    {"tender_id": tender_id},
                )
                .mappings()
                .one_or_none()
            )

        if row is None:
            raise ToolError(f"Tender {tender_id} not found.")

        lots = self._lots(tender_id)

        return {
            "tender_id": row["tender_id"],
            "title": row["title"],
            "buyer_name": row["buyer_name"],
            "procedure_type": row["procedure_type"],
            "deadline_at": _iso_amsterdam(row["deadline_at"]),
            "deadline_source": "TenderNed API",
            "deadline_has_time": row["deadline_has_time"],
            "estimated_value": (
                str(row["estimated_value"]) if row["estimated_value"] is not None else None
            ),
            "currency": row["currency"],
            "cpv_codes": list(row["cpv_codes"] or []),
            "main_nature": row["main_nature"],
            "lots": lots,
        }

    def _lots(self, tender_id: int) -> list[dict[str, Any]]:
        with self._engine.connect() as conn:
            rows = (
                conn.execute(
                    sa.text(
                        """
                    SELECT
                        lot_identifier,
                        title,
                        estimated_value,
                        duration_months
                    FROM lots
                    WHERE tender_id = :tender_id
                    ORDER BY lot_identifier
                    """
                    ),
                    {"tender_id": tender_id},
                )
                .mappings()
                .all()
            )
        return [
            {
                "lot_identifier": r["lot_identifier"],
                "title": r["title"],
                "estimated_value": (
                    str(r["estimated_value"]) if r["estimated_value"] is not None else None
                ),
                "duration_months": r["duration_months"],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # read_document_pages
    # ------------------------------------------------------------------

    def read_document_pages(
        self,
        tender_id: int,
        document_id: int,
        page_from: int,
        page_to: int,
    ) -> dict[str, Any]:
        """Return consecutive pages of a tender document.

        Raises `ToolError` when:
        - the document does not belong to `tender_id`, or
        - the document has `doc_type = 'notice'` (never read, ARCHITECTURE.md 2.10).

        Pages outside the requested range are simply absent from the result.
        """
        with self._engine.connect() as conn:
            doc_row = (
                conn.execute(
                    sa.text(
                        """
                    SELECT id, tender_id, filename, doc_type, page_kind
                    FROM documents
                    WHERE id = :document_id
                    """
                    ),
                    {"document_id": document_id},
                )
                .mappings()
                .one_or_none()
            )

        if doc_row is None or doc_row["tender_id"] != tender_id:
            raise ToolError(f"Document {document_id} is not part of this tender.")

        if doc_row["doc_type"] == "notice":
            raise ToolError(f"Document {document_id} is not part of this tender.")

        with self._engine.connect() as conn:
            page_rows = (
                conn.execute(
                    sa.text(
                        """
                    SELECT page_no, page_label, text
                    FROM document_pages
                    WHERE document_id = :document_id
                      AND page_no >= :page_from
                      AND page_no <= :page_to
                    ORDER BY page_no
                    """
                    ),
                    {
                        "document_id": document_id,
                        "page_from": page_from,
                        "page_to": page_to,
                    },
                )
                .mappings()
                .all()
            )

        return {
            "document_id": document_id,
            "filename": doc_row["filename"],
            "doc_type": doc_row["doc_type"],
            "page_kind": doc_row["page_kind"],
            "pages": [
                {"page": r["page_no"], "label": r["page_label"], "text": r["text"]}
                for r in page_rows
            ],
        }

    # ------------------------------------------------------------------
    # search_tender_docs  (delegated)
    # ------------------------------------------------------------------

    def search_tender_docs(
        self,
        tender_id: int,
        query: str,
        doc_types: list[str] | None,
        top_k: int,
    ) -> dict[str, Any]:
        """Hybrid search over the chunks of one tender; delegated to `Searcher`."""
        return self._searcher.search_tender(tender_id, query, doc_types, top_k)

    # ------------------------------------------------------------------
    # search_company_kb  (delegated)
    # ------------------------------------------------------------------

    def search_company_kb(
        self,
        query: str,
        doc_types: list[str] | None,
        top_k: int,
    ) -> dict[str, Any]:
        """Hybrid search over the company KB; delegated to `Searcher`."""
        return self._searcher.search_kb(query, doc_types, top_k)

    # ------------------------------------------------------------------
    # get_company_facts  (delegated)
    # ------------------------------------------------------------------

    def get_company_facts(self, topics: list[str]) -> dict[str, Any]:
        """Return structured KB facts for the requested topics; delegated to `KbSource`."""
        return self._kb.facts(topics)
