"""A neutral description of "a tender's documents".

Both the frozen snapshot (evals) and the database (daily job) satisfy these protocols, so no
pipeline module imports from `evals/`. The protocols use read-only properties so that frozen
dataclasses satisfy them without inheriting.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from pipeline.citations import PageLookup, PageText

KEY_DOC_TYPES: frozenset[str] = frozenset({"guideline", "requirements", "qa"})  # read in full (2.5)
READABLE = "ok"

_BASE_TAGS = {
    "notice": "AANK",
    "guideline": "LEIDRAAD",
    "requirements": "PvE",
    "contract": "OVK",
}


class DocView(Protocol):
    @property
    def document_id(self) -> int: ...
    @property
    def filename(self) -> str: ...
    @property
    def doc_type(self) -> str: ...
    @property
    def is_current(self) -> bool: ...
    @property
    def published_at(self) -> str | None: ...  # ISO date from datumPublicatie
    @property
    def extraction_status(self) -> str: ...
    @property
    def page_kind(self) -> str | None: ...
    @property
    def language(self) -> str | None: ...
    @property
    def pages(self) -> Sequence[PageText]: ...


class DocsView(Protocol):
    @property
    def tender_id(self) -> int: ...
    @property
    def documents_access(self) -> str: ...  # tenderned, other_platform, login_required, none
    @property
    def documents(self) -> Sequence[DocView]: ...


def is_readable(doc: DocView) -> bool:
    """Extracted fine, not a notice copy, and at least one page with text."""
    return (
        doc.extraction_status == READABLE
        and doc.doc_type != "notice"
        and any(page.text.strip() for page in doc.pages)
    )


def documents_missing(docs: DocsView) -> bool:
    """True when the documents are elsewhere or none can be read (decision B12)."""
    return docs.documents_access != "tenderned" or not any(is_readable(d) for d in docs.documents)


def page_lookup(docs: DocsView) -> PageLookup:
    """A lookup keyed `(document_id, page_no)`; `None` for a missing key."""
    pages = {(p.document_id, p.page_no): p for d in docs.documents for p in d.pages}

    def lookup(document_id: int, page_no: int) -> PageText | None:
        return pages.get((document_id, page_no))

    return lookup


def tagged_documents(docs: DocsView) -> list[DocView]:
    """Current documents and Q&A files, not archives, oldest first (ties by document_id)."""
    kept = [
        d
        for d in docs.documents
        if (d.is_current or d.doc_type == "qa") and d.extraction_status != "archive"
    ]
    return sorted(kept, key=lambda d: (d.published_at or "", d.document_id))


def document_tags(docs: DocsView) -> dict[int, str]:
    """document_id -> the tag the model sees (AANK, LEIDRAAD, PvE, OVK, NvI-n, BIJL-n)."""
    tags: dict[int, str] = {}
    seen: dict[str, int] = {}
    qa = other = 0
    for doc in tagged_documents(docs):
        if doc.doc_type == "qa":
            qa += 1
            tags[doc.document_id] = f"NvI-{qa}"
        elif doc.doc_type in _BASE_TAGS:
            base = _BASE_TAGS[doc.doc_type]
            seen[base] = seen.get(base, 0) + 1
            tags[doc.document_id] = base if seen[base] == 1 else f"{base}-{seen[base]}"
        else:
            other += 1
            tags[doc.document_id] = f"BIJL-{other}"
    return tags
