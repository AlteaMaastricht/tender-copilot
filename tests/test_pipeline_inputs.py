"""Shared pipeline inputs: readability, tags and the page lookup."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from evals.snapshot import load_tender, open_snapshot
from pipeline.citations import PageText
from pipeline.inputs import (
    KEY_DOC_TYPES,
    document_tags,
    documents_missing,
    is_readable,
    page_lookup,
    tagged_documents,
)

SNAPSHOT = Path(__file__).parent / "fixtures" / "evals" / "snapshot"


@dataclass(frozen=True)
class Doc:
    document_id: int
    doc_type: str = "other"
    is_current: bool = True
    published_at: str | None = "2026-01-01"
    extraction_status: str = "ok"
    text: str = "some text"
    filename: str = "f.pdf"
    page_kind: str | None = "page"
    language: str | None = "nl"

    @property
    def pages(self) -> tuple[PageText, ...]:
        return (PageText(self.document_id, 1, self.text),) if self.text is not None else ()


@dataclass(frozen=True)
class Docs:
    documents: tuple[Doc, ...] = field(default_factory=tuple)
    documents_access: str = "tenderned"
    tender_id: int = 1


def test_key_doc_types():
    assert {"guideline", "requirements", "qa"} == KEY_DOC_TYPES


def test_the_snapshot_types_are_accepted():
    snapshot = open_snapshot(SNAPSHOT)
    docs = load_tender(snapshot, 9001).docs
    assert not documents_missing(docs)
    assert all(is_readable(d) for d in docs.documents)
    assert document_tags(docs) == {1: "LEIDRAAD", 2: "PvE"}
    assert [d.document_id for d in tagged_documents(docs)] == [1, 2]
    assert load_tender(snapshot, 9004).docs.documents and documents_missing(
        load_tender(snapshot, 9004).docs
    )


def test_documents_missing_cases():
    assert documents_missing(Docs((Doc(1, extraction_status="scanned", text=""),)))
    assert documents_missing(Docs((Doc(1),), documents_access="other_platform"))
    assert documents_missing(Docs((Doc(1, doc_type="notice"),)))
    assert documents_missing(
        Docs((Doc(1, extraction_status="encrypted"), Doc(2, extraction_status="failed")))
    )
    assert documents_missing(Docs((Doc(1, text="  \n"),)))
    assert not documents_missing(
        Docs((Doc(1, extraction_status="failed"), Doc(2, extraction_status="scanned"), Doc(3)))
    )


def test_page_lookup():
    lookup = page_lookup(load_tender(open_snapshot(SNAPSHOT), 9001).docs)
    page = lookup(1, 2)
    assert page is not None and page.page_no == 2
    assert lookup(1, 99) is None
    assert lookup(999, 1) is None


def test_document_tags():
    docs = Docs(
        (
            Doc(1, "guideline"),
            Doc(2, "requirements"),
            Doc(3, "qa", published_at="2026-03-01"),
            Doc(4, "qa", published_at="2026-01-05"),
            Doc(5, "qa", published_at="2026-02-01"),
            Doc(6, "contract"),
            Doc(7, "annex"),
            Doc(8, "other"),
            Doc(9, "notice"),
            Doc(10, "guideline", is_current=False),
            Doc(11, "other", extraction_status="archive"),
        )
    )
    assert document_tags(docs) == {
        1: "LEIDRAAD",
        2: "PvE",
        4: "NvI-1",
        5: "NvI-2",
        3: "NvI-3",
        6: "OVK",
        7: "BIJL-1",
        8: "BIJL-2",
        9: "AANK",
    }


def test_repeated_base_tags_and_ties():
    docs = Docs((Doc(5, "guideline"), Doc(3, "guideline"), Doc(4, "qa"), Doc(2, "qa")))
    assert document_tags(docs) == {3: "LEIDRAAD", 5: "LEIDRAAD-2", 2: "NvI-1", 4: "NvI-2"}


def test_superseded_qa_stays_tagged():
    docs = Docs((Doc(1, "qa", is_current=False),))
    assert document_tags(docs) == {1: "NvI-1"}
