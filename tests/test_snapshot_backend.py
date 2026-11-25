"""SnapshotToolBackend on fixture tender 9001: the tool contract, tender binding, privacy."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from agent.fakes import TENDER_ID, FakeBackend
from agent.snapshot_backend import KB_UNAVAILABLE, SnapshotToolBackend
from agent.tools import MATCHING_TOOLS, MAX_RESULT_CHARS, ToolBackend, contact_keys, run_tool
from evals.snapshot import SnapshotDocument, load_tender, open_snapshot
from llm.providers.base import ToolCall
from llm.redact import Redactor
from rag.search import Searcher
from rag.snapshot_index import SnapshotChunkSource
from tests.evals_stubs import CONTACT_CANARY, EMAIL_CANARY, SNAPSHOT

SNAP = open_snapshot(SNAPSHOT)
PUBLICATION = 9001
KB_SKIP = "company KB tools wait for pipeline.md P5 (FileKb)"


def make_backend(tender=None) -> SnapshotToolBackend:
    tender = tender or load_tender(SNAP, PUBLICATION)
    source = SnapshotChunkSource(SNAP, None)
    return SnapshotToolBackend(tender, Searcher(source, None))


def fake_backend() -> FakeBackend:
    return FakeBackend()


def backend_is_snapshot(backend: Any) -> bool:
    return isinstance(backend, SnapshotToolBackend)


def call(backend: Any, name: str, arguments: dict, tender_id: int) -> Any:
    return run_tool(ToolCall("c1", name, arguments), MATCHING_TOOLS, backend, tender_id)


# The contract tests that FakeBackend passes, over both backends: (backend factory, tender id,
# document id of this tender, document id of another tender).
BACKENDS = [
    pytest.param(fake_backend, TENDER_ID, 1, 9, id="fake"),
    pytest.param(make_backend, PUBLICATION, 1, 3, id="snapshot"),
]


@pytest.mark.parametrize(("factory", "tender_id", "own_doc", "other_doc"), BACKENDS)
def test_each_tool_returns_the_documented_shape(factory, tender_id, own_doc, other_doc):
    backend = factory()
    tender = json.loads(call(backend, "get_tender", {"tender_id": tender_id}, tender_id).content)
    assert {"title", "buyer_name", "procedure_type", "deadline_at", "estimated_value",
            "cpv_codes", "lots"} <= set(tender)  # fmt: skip
    found = call(
        backend,
        "search_tender_docs",
        {"tender_id": tender_id, "query": "Gunningscriteria dataplatform", "top_k": 10},
        tender_id,
    )
    passage = json.loads(found.content)["passages"][0]
    assert {"chunk_id", "document_id", "doc_type", "section", "page_start", "page_end",
            "text"} <= set(passage)  # fmt: skip
    read = call(
        backend,
        "read_document_pages",
        {"document_id": own_doc, "page_from": 1, "page_to": 5},
        tender_id,
    )
    body = json.loads(read.content)
    assert [p["page"] for p in body["pages"]] == [1, 2, 3]
    assert {"document_id", "filename", "pages"} <= set(body)
    if backend_is_snapshot(backend):
        assert set(body) == {"document_id", "filename", "doc_type", "page_kind", "pages"}
        assert set(body["pages"][0]) == {"page", "label", "text"}


@pytest.mark.parametrize(("factory", "tender_id", "own_doc", "other_doc"), BACKENDS)
def test_defaults_and_filters(factory, tender_id, own_doc, other_doc):
    backend = factory()
    default = call(
        backend, "search_tender_docs", {"tender_id": tender_id, "query": "de"}, tender_id
    )
    assert len(json.loads(default.content)["passages"]) <= 5
    none = call(
        backend,
        "search_tender_docs",
        {"tender_id": tender_id, "query": "de", "doc_types": ["qa"]},
        tender_id,
    )
    assert json.loads(none.content)["passages"] == []


@pytest.mark.parametrize(("factory", "tender_id", "own_doc", "other_doc"), BACKENDS)
def test_another_tenders_id_and_document_are_refused(factory, tender_id, own_doc, other_doc):
    backend = factory()
    result = call(backend, "get_tender", {"tender_id": tender_id + 1}, tender_id)
    assert result.is_error and f"only read tender {tender_id}" in result.content
    result = call(
        backend,
        "read_document_pages",
        {"document_id": other_doc, "page_from": 1, "page_to": 1},
        tender_id,
    )
    assert result.is_error and "not part of this tender" in result.content
    missing = call(
        backend,
        "read_document_pages",
        {"document_id": 999, "page_from": 1, "page_to": 1},
        tender_id,
    )
    assert missing.is_error


def test_backend_methods_match_the_protocol() -> None:
    methods = {name for name in vars(ToolBackend) if not name.startswith("_")}
    assert all(callable(getattr(SnapshotToolBackend, m)) for m in methods)


def test_a_notice_document_is_refused() -> None:
    tender = load_tender(SNAP, PUBLICATION)
    notice_doc = dataclasses.replace(tender.docs.documents[0], document_id=77, doc_type="notice")
    assert isinstance(notice_doc, SnapshotDocument)
    docs = dataclasses.replace(tender.docs, documents=(*tender.docs.documents, notice_doc))
    backend = make_backend(dataclasses.replace(tender, docs=docs))
    result = call(
        backend,
        "read_document_pages",
        {"document_id": 77, "page_from": 1, "page_to": 1},
        PUBLICATION,
    )
    assert result.is_error and "not part of this tender" in result.content


def test_pages_outside_the_range_are_left_out() -> None:
    result = call(
        make_backend(),
        "read_document_pages",
        {"document_id": 1, "page_from": 3, "page_to": 4},
        PUBLICATION,
    )
    assert [p["page"] for p in json.loads(result.content)["pages"]] == [3]


def test_get_tender_shape_and_privacy() -> None:
    backend = make_backend()
    result = call(backend, "get_tender", {"tender_id": PUBLICATION}, PUBLICATION)
    assert not result.is_error
    tender = json.loads(result.content)
    assert set(tender) == {
        "tender_id", "title", "buyer_name", "procedure_type", "deadline_at", "deadline_source",
        "deadline_has_time", "estimated_value", "currency", "cpv_codes", "main_nature", "lots",
    }  # fmt: skip
    assert tender["deadline_source"] == "TenderNed API"
    assert tender["deadline_at"] == "2026-04-20T12:00:00+02:00"
    assert tender["deadline_has_time"] is True
    assert contact_keys(tender) == []
    assert CONTACT_CANARY not in result.content and EMAIL_CANARY not in result.content


def test_search_reports_the_mode_and_the_result_fits() -> None:
    result = call(
        make_backend(),
        "search_tender_docs",
        {"tender_id": PUBLICATION, "query": "Gunningscriteria en wegingen", "top_k": 10},
        PUBLICATION,
    )
    body = json.loads(result.content)
    assert body["mode"] == "lexical" and body["passages"][0]["document_id"] == 1
    assert len(result.content) <= MAX_RESULT_CHARS
    assert contact_keys(body) == []


# FakeBackend's test_no_tool_returns_contact_data is not repeated here: page text of tender 9001
# holds the contact canaries by design, and redaction happens in the gateway (ARCHITECTURE.md
# 2.8), not in the backend. The tool layer only guards result keys. This test shows the
# gateway's Redactor removes them from what read_document_pages returns.
def test_page_text_is_clean_after_the_redactor() -> None:
    tender = load_tender(SNAP, PUBLICATION)
    result = call(
        make_backend(tender), "read_document_pages",
        {"document_id": 1, "page_from": 1, "page_to": 1}, PUBLICATION,
    )  # fmt: skip
    assert CONTACT_CANARY in result.content  # the raw page does hold the name
    cleaned = Redactor(tender.contact_names).redact(result.content)
    assert CONTACT_CANARY not in cleaned and EMAIL_CANARY not in cleaned


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("search_company_kb", {"query": "iso", "top_k": 3}),
        ("get_company_facts", {"topics": ["headcount"]}),
    ],
)
def test_kb_tools_return_a_tool_error(name, arguments) -> None:
    # The KB contract cases (shape, facts with kb_id) are skipped for this backend: P5.
    result = call(make_backend(), name, arguments, PUBLICATION)
    assert result.is_error and result.content == KB_UNAVAILABLE


@pytest.mark.skip(reason=KB_SKIP)
def test_kb_contract_cases_are_skipped_until_p5() -> None:
    raise AssertionError("unreachable")
