"""SnapshotToolBackend on fixture tender 9001: the tool contract, tender binding, privacy."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest

from agent.fakes import PLANTED_CONTACT, TENDER_ID, FakeBackend
from agent.snapshot_backend import SnapshotToolBackend
from agent.tools import MATCHING_TOOLS, MAX_RESULT_CHARS, ToolBackend, contact_keys, run_tool
from evals.snapshot import SnapshotDocument, SnapshotError, load_tender, open_snapshot
from evals.targets import WAITING_FOR, default_targets
from llm.providers.base import ToolCall
from llm.redact import Redactor
from rag.embed import FakeEmbedder
from rag.kb import load_kb
from rag.search import Searcher
from rag.snapshot_index import SnapshotChunkSource
from tests.evals_stubs import (
    CONTACT_CANARY,
    EMAIL_CANARY,
    KB_FIXTURE,
    SNAPSHOT,
    copy_snapshot_with_kb,
)

SNAP = open_snapshot(SNAPSHOT)
PUBLICATION = 9001
KB = load_kb(KB_FIXTURE)


def make_backend(tender=None, embedder=None) -> SnapshotToolBackend:
    tender = tender or load_tender(SNAP, PUBLICATION)
    source = SnapshotChunkSource(SNAP, embedder, KB)
    return SnapshotToolBackend(tender, Searcher(source, embedder), KB)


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


# --- the KB tools (SD8): the contract FakeBackend passes, over both backends ---------------------

ALL_TOPICS = [
    "turnover", "insurance", "certifications", "headcount", "references", "legal_status",
    "languages",
]  # fmt: skip
KB_BACKENDS = [
    pytest.param(fake_backend, TENDER_ID, "ISO 27001 certificaat", ["turnover"], id="fake"),
    pytest.param(make_backend, PUBLICATION, "ISO 27001 certificaten", ["turnover"], id="snapshot"),
]


@pytest.mark.parametrize(("factory", "tender_id", "query", "topics"), KB_BACKENDS)
def test_kb_tools_return_the_documented_shape(factory, tender_id, query, topics):
    backend = factory()
    found = call(backend, "search_company_kb", {"query": query, "top_k": 10}, tender_id)
    assert not found.is_error
    passage = json.loads(found.content)["passages"][0]
    assert {"kb_id", "doc_slug", "doc_type", "text"} <= set(passage)
    facts = call(backend, "get_company_facts", {"topics": topics}, tender_id)
    assert not facts.is_error
    body = json.loads(facts.content)
    assert set(body["turnover"]) == {"value", "kb_id", "doc_slug", "text"}


@pytest.mark.parametrize(("factory", "tender_id", "query", "topics"), KB_BACKENDS)
def test_kb_defaults_and_filters(factory, tender_id, query, topics):
    backend = factory()
    default = call(backend, "search_company_kb", {"query": "de een het van"}, tender_id)
    assert len(json.loads(default.content)["passages"]) <= 5
    only = call(backend, "search_company_kb", {"query": query, "doc_types": ["profile"]}, tender_id)
    assert all(p["doc_type"] == "profile" for p in json.loads(only.content)["passages"])


@pytest.mark.parametrize(("factory", "tender_id", "query", "topics"), KB_BACKENDS)
def test_no_kb_tool_returns_contact_data(factory, tender_id, query, topics):
    backend = factory()
    results = [
        call(backend, "search_company_kb", {"query": query, "top_k": 10}, tender_id),
        call(backend, "get_company_facts", {"topics": ["turnover", "certifications"]}, tender_id),
    ]
    for result in results:
        assert not result.is_error
        assert contact_keys(json.loads(result.content)) == []
        for planted in (CONTACT_CANARY, EMAIL_CANARY, *PLANTED_CONTACT.values()):
            assert planted not in result.content


def test_kb_search_without_an_embedder_is_lexical_and_names_its_passages() -> None:
    result = call(
        make_backend(),
        "search_company_kb",
        {"query": "ISO 27001 certificaten", "top_k": 5},
        PUBLICATION,
    )
    body = json.loads(result.content)
    assert body["mode"] == "lexical"
    top = body["passages"][0]
    assert (top["doc_slug"], top["doc_type"]) == ("kb-certificering", "certification")
    assert "ISO 27001" in top["text"] and top["kb_id"] == 1
    assert len(result.content) <= MAX_RESULT_CHARS


def test_cv_passages_are_searchable_by_matching_and_chat() -> None:
    result = call(
        make_backend(),
        "search_company_kb",
        {"query": "dataplatformarchitect ervaring", "doc_types": ["cv"]},
        PUBLICATION,
    )
    assert [p["doc_slug"] for p in json.loads(result.content)["passages"]] == ["kb-cv-testpersoon"]


def test_every_fact_names_the_kb_passage_it_was_taken_from() -> None:
    result = call(
        make_backend(), "get_company_facts", {"topics": ["turnover", "certifications"]}, PUBLICATION
    )
    body = json.loads(result.content)
    passages = {p.kb_id: p for p in KB.passages()}
    for fact in [body["turnover"], *body["certifications"]]:
        source = passages[fact["kb_id"]]
        assert (fact["doc_slug"], fact["text"]) == (source.doc_slug, source.text)
    assert (
        "headcount"
        not in call(
            make_backend(), "get_company_facts", {"topics": ALL_TOPICS}, PUBLICATION
        ).content
    )


def test_kb_chunks_hold_every_passage_with_and_without_an_embedder() -> None:
    plain = SnapshotChunkSource(SNAP, None, KB).kb_chunks()
    assert [k.kb_id for k in plain] == [p.kb_id for p in KB.passages()]
    assert "cv" in {k.doc_type for k in plain}  # CVs included
    assert all(k.embedding is None for k in plain)


def test_kb_chunks_are_embedded_when_an_embedder_is_given(tmp_path) -> None:
    source = SnapshotChunkSource(SNAP, FakeEmbedder(), KB, tmp_path / "cache")
    chunks = source.kb_chunks()
    assert len(chunks) == len(KB.passages()) and all(k.embedding is not None for k in chunks)
    assert source.kb_chunks() is chunks  # built once
    result = Searcher(source, FakeEmbedder()).search_kb("ISO 27001", None, 3)
    assert result["mode"] == "hybrid"


def test_a_source_without_a_kb_has_no_kb_chunks() -> None:
    assert SnapshotChunkSource(SNAP, None).kb_chunks() == []


# --- default_targets and the snapshot KB (SD8) ---------------------------------------------------


def test_without_a_snapshot_kb_match_chat_and_memo_wait_for_it() -> None:
    targets = default_targets(None, SNAP)
    assert targets.screen is not None and targets.extract is not None
    assert targets.search is not None
    assert (targets.match, targets.chat, targets.memo) == (None, None, None)
    expected = (
        "a company KB in the frozen snapshot (data/snapshot/kb/, manifest kb_version is null): "
        "a new snapshot version after Arthur reviews kb/"
    )
    assert WAITING_FOR["match"] == WAITING_FOR["chat"] == WAITING_FOR["memo"] == expected


def test_with_a_snapshot_kb_and_no_embedder_all_steps_are_wired_and_lexical(tmp_path) -> None:
    folder = copy_snapshot_with_kb(tmp_path)
    snapshot = open_snapshot(folder)
    assert snapshot.kb_version == KB.kb_version
    targets = default_targets(None, snapshot, tmp_path / "cache")
    assert None not in (targets.match, targets.chat, targets.memo, targets.screen, targets.extract)
    assert targets.search_modes == ("lexical",)
    assert not (tmp_path / "cache").exists()  # nothing embedded
    source = SnapshotChunkSource(snapshot, None, load_kb(folder / "kb"))
    backend = SnapshotToolBackend(
        load_tender(snapshot, PUBLICATION), Searcher(source, None), load_kb(folder / "kb")
    )
    result = call(backend, "search_company_kb", {"query": "ISO 27001"}, PUBLICATION)
    assert json.loads(result.content)["mode"] == "lexical"


def test_a_kb_version_that_differs_from_the_manifest_raises(tmp_path) -> None:
    folder = copy_snapshot_with_kb(tmp_path, kb_version="0" * 64)
    with pytest.raises(SnapshotError, match="manifest"):
        default_targets(None, open_snapshot(folder), tmp_path / "cache")


def test_the_fixture_snapshot_is_copied_not_changed(tmp_path) -> None:
    folder = copy_snapshot_with_kb(tmp_path)
    assert (folder / "kb").is_dir() and not (SNAPSHOT / "kb").exists()
    assert open_snapshot(SNAPSHOT).kb_version is None  # the repo kb/ plays no part
