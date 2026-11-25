"""Read-only tool backend over one tender of the frozen snapshot (search plan S5).

Answers the tools like the production backend: `get_tender` from the notice and the TenderNed
detail (never the eForms-only fields, never contacts), `search_tender_docs` through the Searcher
(lexical when there is no embedder), `read_document_pages` from the stored page text. The
company-knowledge-base tools wait for pipeline.md P5 and return a tool error until then.
"""

from __future__ import annotations

from typing import Any

from agent.tools import ToolError
from evals.snapshot import SnapshotTender, deadline_truth
from rag.search import Searcher

KB_UNAVAILABLE = "The company knowledge base is not available yet."  # TODO(P5): FileKb


def _text(value: object) -> str | None:
    return None if value is None else str(value)


class SnapshotToolBackend:
    def __init__(
        self,
        tender: SnapshotTender,
        searcher: Searcher,
        kb: Any | None = None,  # TODO(P5): a FileKb once rag/kb.py exists
    ) -> None:
        self._tender = tender
        self._searcher = searcher
        self._kb = kb

    def _check(self, tender_id: int) -> None:
        if tender_id != self._tender.publication_id:
            raise ToolError(f"This run can only read tender {self._tender.publication_id}.")

    def get_tender(self, tender_id: int) -> dict[str, Any]:
        self._check(tender_id)
        notice = self._tender.notice
        published = notice.publication_date or notice.issue_date
        deadline, has_time = deadline_truth(self._tender.sluitingsdatum, published)
        return {
            "tender_id": self._tender.publication_id,
            "title": notice.title,
            "buyer_name": notice.buyer_name,
            "procedure_type": notice.procedure_type,
            "deadline_at": deadline.isoformat() if deadline else None,
            "deadline_source": "TenderNed API",
            "deadline_has_time": has_time,
            "estimated_value": _text(notice.estimated_value),
            "currency": notice.currency,
            "cpv_codes": list(notice.cpv_codes),
            "main_nature": notice.main_nature,
            "lots": [
                {
                    "lot_identifier": lot.lot_id,
                    "title": lot.title,
                    "estimated_value": _text(lot.estimated_value),
                    "duration_months": lot.duration_months,
                }
                for lot in notice.lots
            ],
        }

    def search_tender_docs(
        self, tender_id: int, query: str, doc_types: list[str] | None, top_k: int
    ) -> dict[str, Any]:
        self._check(tender_id)
        return self._searcher.search_tender(tender_id, query, doc_types, top_k)

    def read_document_pages(
        self, tender_id: int, document_id: int, page_from: int, page_to: int
    ) -> dict[str, Any]:
        self._check(tender_id)
        doc = next((d for d in self._tender.docs.documents if d.document_id == document_id), None)
        if doc is None or doc.doc_type == "notice":
            raise ToolError(f"Document {document_id} is not part of this tender.")
        pages = [
            {"page": page.page_no, "label": None, "text": page.text}  # no page label stored
            for page in sorted(doc.pages, key=lambda p: p.page_no)
            if page_from <= page.page_no <= page_to
        ]
        return {
            "document_id": document_id,
            "filename": doc.filename,
            "doc_type": doc.doc_type,
            "page_kind": doc.page_kind,
            "pages": pages,
        }

    def search_company_kb(
        self, query: str, doc_types: list[str] | None, top_k: int
    ) -> dict[str, Any]:
        raise ToolError(KB_UNAVAILABLE)

    def get_company_facts(self, topics: list[str]) -> dict[str, Any]:
        raise ToolError(KB_UNAVAILABLE)
