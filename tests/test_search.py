from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import numpy as np

from agent.fakes import TENDER_ID, FakeBackend
from agent.tools import MAX_RESULT_CHARS, ToolCall, contact_keys, run_tool
from rag.embed import FakeEmbedder
from rag.lexical import terms
from rag.search import (
    IndexedChunk,
    IndexedKb,
    Ranked,
    Searcher,
    effective_mode,
    fit_budget,
    rank,
)

EMB = FakeEmbedder()


def chunk(
    cid: int, text: str, doc_type: str = "guideline", *, embed: bool = True, section: str = ""
) -> IndexedChunk:
    return IndexedChunk(
        chunk_id=cid,
        document_id=cid // 10,
        doc_type=doc_type,
        tag=None,
        section_path=section,
        page_start=1,
        page_end=1,
        content=text,
        embedding=EMB.embed_passages([text])[0] if embed else None,
        terms=tuple(terms(text, "nl")),
    )


CHUNKS = [
    chunk(11, "Algemene inleiding over het dataplatform van de gemeente."),
    chunk(12, "4.2 Geschiktheidseisen. De inschrijver heeft ISO 27001 certificering."),
    chunk(13, "Overige bepalingen over de planning en de oplevering."),
    chunk(14, "Veelgestelde vragen over de inschrijving.", "qa"),
]


class Source:
    def __init__(self, chunks: Sequence[IndexedChunk], kb: Sequence[IndexedKb] = ()) -> None:
        self.chunks, self.kb, self.loads = chunks, kb, 0

    def tender_chunks(self, tender_id: int) -> Sequence[IndexedChunk]:
        self.loads += 1
        return self.chunks

    def kb_chunks(self) -> Sequence[IndexedKb]:
        return self.kb


def ids(hits: Sequence[Ranked]) -> list[int]:
    return [h.chunk.chunk_id for h in hits]  # type: ignore[union-attr]


def test_rare_words_rank_first_in_all_modes() -> None:
    for mode in ("hybrid", "vector_only", "lexical"):
        hits = rank("certificering ISO 27001", CHUNKS, EMB, mode=mode, top_k=3)  # type: ignore[arg-type]
        assert ids(hits)[0] == 12, mode


def test_clause_query_lexical_and_hybrid() -> None:
    assert ids(rank("artikel 4.2", CHUNKS, None, mode="hybrid", top_k=3))[0] == 12
    assert ids(rank("artikel 4.2", CHUNKS, EMB, mode="hybrid", top_k=3))[0] == 12


def test_no_embedder_falls_back_to_lexical() -> None:
    for mode in ("hybrid", "vector_only", "lexical"):
        assert effective_mode(mode, None, CHUNKS) == "lexical"  # type: ignore[arg-type]
    hits = rank("certificering", CHUNKS, None, mode="vector_only", top_k=3)
    assert ids(hits) == [12]
    assert hits[0].vector_rank is None and hits[0].lexical_rank == 1


def test_chunks_without_embedding_fall_back() -> None:
    chunks = [chunk(1, "alpha", embed=False), chunk(2, "beta")]
    assert effective_mode("hybrid", EMB, chunks) == "lexical"
    assert effective_mode("hybrid", EMB, CHUNKS) == "hybrid"


class StubEmbedder:
    """Query vector fixed to the first axis; chunks carry explicit embeddings."""

    name = "stub"

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray:
        raise AssertionError("not used")

    def embed_query(self, text: str) -> np.ndarray:
        return np.array([1.0, 0.0, 0.0], dtype=np.float32)

    def count_tokens(self, text: str) -> int:
        return len(text.split())


def vec(x: float, y: float = 0.0) -> np.ndarray:
    v = np.array([x, y, 0.0], dtype=np.float32)
    return v / np.linalg.norm(v)


def with_vec(cid: int, text: str, embedding: np.ndarray) -> IndexedChunk:
    base = chunk(cid, text, embed=False)
    return IndexedChunk(
        base.chunk_id, base.document_id, base.doc_type, None, "", 1, 1, text, embedding, base.terms
    )


def test_clause_query_found_by_hybrid_when_vector_rank_is_low() -> None:
    chunks = [
        with_vec(12, "4.2 Geschiktheidseisen", vec(0.1, 1.0)),
        with_vec(21, "inleiding", vec(1.0, 0.0)),
        with_vec(22, "planning", vec(1.0, 0.1)),
        with_vec(23, "oplevering", vec(1.0, 0.2)),
    ]
    stub = StubEmbedder()
    vector_only = rank("artikel 4.2", chunks, stub, mode="vector_only", top_k=4)
    assert ids(vector_only)[0] != 12
    hybrid = rank("artikel 4.2", chunks, stub, mode="hybrid", top_k=4)
    assert ids(hybrid)[0] == 12
    assert hybrid[0].vector_rank == 4 and hybrid[0].lexical_rank == 1


def test_rrf_exact_values() -> None:
    chunks = [
        with_vec(1, "alpha pad pad", vec(0.8, 0.6)),
        with_vec(2, "alpha", vec(1.0, 0.0)),
        with_vec(3, "zzz", vec(0.5, 0.9)),
    ]
    hits = rank("alpha", chunks, StubEmbedder(), mode="hybrid", top_k=3)
    assert ids(hits) == [2, 1, 3]
    assert [(h.vector_rank, h.lexical_rank) for h in hits] == [(1, 1), (2, 2), (3, None)]
    expected = [2 / 61, 2 / 62, 1 / 63]
    assert all(abs(h.score - e) < 1e-12 for h, e in zip(hits, expected, strict=True))


def test_hybrid_tie_broken_by_vector_rank_then_id() -> None:
    # X: vector 1 / lexical 3; Y: vector 3 / lexical 1; equal RRF score. Y has the lower id.
    chunks = [
        with_vec(20, "alpha pad pad pad", vec(1.0, 0.0)),  # X
        with_vec(30, "alpha pad", vec(0.8, 0.6)),  # Z: vector 2 / lexical 2
        with_vec(10, "alpha", vec(0.5, 0.9)),  # Y
    ]
    hits = rank("alpha", chunks, StubEmbedder(), mode="hybrid", top_k=3)
    assert ids(hits) == [20, 10, 30]
    assert hits[0].score == hits[1].score
    assert (hits[0].vector_rank, hits[0].lexical_rank) == (1, 3)
    assert (hits[1].vector_rank, hits[1].lexical_rank) == (3, 1)


def test_equal_similarity_ordered_by_chunk_id() -> None:
    chunks = [with_vec(9, "aaa", vec(1.0)), with_vec(5, "bbb", vec(1.0))]
    hits = rank("zzz", chunks, StubEmbedder(), mode="vector_only", top_k=2)
    assert ids(hits) == [5, 9]
    # Equal lexical score, equal rank is impossible: lexical ranks are assigned after chunk_id.
    twins = [chunk(9, "zeta"), chunk(5, "zeta")]
    assert ids(rank("zeta", twins, None, mode="lexical", top_k=2)) == [5, 9]


def test_lexical_top_k_and_empty() -> None:
    assert rank("niets", CHUNKS, None, mode="lexical", top_k=3) == []
    assert rank("dataplatform", [], None, mode="lexical", top_k=3) == []
    matching = [chunk(1, "planning a"), chunk(2, "planning b b"), chunk(3, "planning c c c")]
    assert len(rank("planning", matching, None, mode="lexical", top_k=5)) == 3
    assert ids(rank("planning", matching, None, mode="lexical", top_k=1)) == [1]
    assert len(rank("planning", matching, EMB, mode="hybrid", top_k=2)) == 2


def test_doc_types_filter() -> None:
    for emb in (EMB, None):
        hits = rank("inschrijving vragen", CHUNKS, emb, mode="hybrid", top_k=5, doc_types=["qa"])
        assert ids(hits) == [14]


def test_budget_ten_hits_gives_seven() -> None:
    big = [chunk(100 + i, "x" * 2000) for i in range(10)]
    hits = [Ranked(c, 1.0, None, i + 1) for i, c in enumerate(big)]
    assert len(fit_budget(hits)) == 7
    assert len(fit_budget(hits, 10)) == 1


def test_searcher_shape_matches_fake_backend_and_budget() -> None:
    big = [chunk(100 + i, "tender " + "x" * 1990, section="S") for i in range(10)]
    searcher = Searcher(Source(big), None)
    result = searcher.search_tender(TENDER_ID, "tender", None, 10)
    assert result["mode"] == "lexical"
    assert len(result["passages"]) == 7
    fake = FakeBackend().search_tender_docs(TENDER_ID, "dataplatform", None, 3)
    assert set(result["passages"][0]) == set(fake["passages"][0])
    assert contact_keys(result) == []

    class Backend(FakeBackend):
        def search_tender_docs(self, tender_id, query, doc_types, top_k):  # type: ignore[no-untyped-def]
            return searcher.search_tender(tender_id, query, doc_types, top_k)

    out = run_tool(
        ToolCall(
            "1", "search_tender_docs", {"tender_id": TENDER_ID, "query": "tender", "top_k": 10}
        ),
        ["search_tender_docs"],
        Backend(),
        TENDER_ID,
    )
    assert not out.is_error
    assert len(out.content) <= MAX_RESULT_CHARS
    json.loads(out.content)


def test_search_kb_shape_and_cache() -> None:
    kb = [
        IndexedKb(
            7,
            "iso",
            "certification",
            "ISO 27001 gecertificeerd",
            None,
            tuple(terms("ISO 27001 gecertificeerd", "nl")),
        ),
        IndexedKb(
            8,
            "ref",
            "reference",
            "Dataplatform waterschap",
            None,
            tuple(terms("Dataplatform waterschap", "nl")),
        ),
    ]
    source = Source(CHUNKS, kb)
    searcher = Searcher(source)
    res: dict[str, Any] = searcher.search_kb("ISO 27001", None, 5)
    assert res["mode"] == "lexical"
    fake = FakeBackend().search_company_kb("ISO", None, 1)
    assert set(res["passages"][0]) == set(fake["passages"][0])
    assert res["passages"][0]["kb_id"] == 7
    searcher.search_tender(1, "inleiding", None, 3)
    searcher.search_tender(1, "inleiding", None, 3)
    assert source.loads == 1
    searcher.clear_cache()
    searcher.search_tender(1, "inleiding", None, 3)
    assert source.loads == 2


def test_searcher_hybrid_reports_mode() -> None:
    assert Searcher(Source(CHUNKS), EMB).search_tender(1, "ISO", None, 2)["mode"] == "hybrid"
    assert (
        Searcher(Source(CHUNKS), EMB).search_tender(1, "ISO", None, 2, "vector_only")["mode"]
        == "vector_only"
    )
    assert np.isclose(float(np.linalg.norm(CHUNKS[0].embedding)), 1.0, atol=1e-5)


def test_section_falls_back_to_tag() -> None:
    base = chunk(31, "bijlage tekst")
    tagged = IndexedChunk(31, 3, "annex", "Bijlage A", "", 1, 1, base.content, None, base.terms)
    result = Searcher(Source([tagged]), None).search_tender(1, "bijlage", None, 3)
    assert result["passages"][0]["section"] == "Bijlage A"
