"""Ranking, fusion and result shaping for tender and KB search (search plan S3).

BM25 (`rag/lexical.py`) and exact cosine are fused with reciprocal rank fusion. With no embedder
(v1 on this machine, SD2 amendment) ranking is BM25 alone and the mode used is "lexical". A
request for "hybrid" or "vector_only" without an embedder (or over chunks without embeddings)
falls back to "lexical" and the result reports the mode actually used.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import numpy as np

from rag.embed import Embedder
from rag.lexical import Bm25, query_terms

RRF_K = 60
CANDIDATES = 50
RESULT_TEXT_BUDGET = 15_000
Mode = Literal["hybrid", "vector_only", "lexical"]
MODES: tuple[Mode, ...] = ("hybrid", "vector_only", "lexical")


@dataclass(frozen=True, slots=True)
class IndexedChunk:
    chunk_id: int
    document_id: int
    doc_type: str
    tag: str | None
    section_path: str
    page_start: int
    page_end: int
    content: str
    embedding: np.ndarray | None  # normalised; None for a lexical-only index
    terms: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class IndexedKb:
    kb_id: int
    doc_slug: str
    doc_type: str
    text: str
    embedding: np.ndarray | None
    terms: tuple[str, ...]

    @property
    def content(self) -> str:
        return self.text


@dataclass(frozen=True, slots=True)
class Ranked:
    chunk: IndexedChunk | IndexedKb
    score: float
    vector_rank: int | None
    lexical_rank: int | None


class ChunkSource(Protocol):
    def tender_chunks(self, tender_id: int) -> Sequence[IndexedChunk]: ...

    def kb_chunks(self) -> Sequence[IndexedKb]: ...


def _id(item: IndexedChunk | IndexedKb) -> int:
    return item.chunk_id if isinstance(item, IndexedChunk) else item.kb_id


def effective_mode(
    mode: Mode, embedder: Embedder | None, items: Sequence[IndexedChunk | IndexedKb]
) -> Mode:
    """The mode that will really run: lexical when vectors are not available."""
    if mode not in MODES:
        raise ValueError(f"unknown search mode: {mode!r}")
    if embedder is None or any(item.embedding is None for item in items):
        return "lexical"
    return mode


def rank(
    query: str,
    chunks: Sequence[IndexedChunk] | Sequence[IndexedKb],
    embedder: Embedder | None,
    *,
    mode: Mode,
    top_k: int,
    doc_types: Sequence[str] | None = None,
) -> list[Ranked]:
    items: list[IndexedChunk | IndexedKb] = [
        c for c in chunks if not doc_types or c.doc_type in doc_types
    ]
    used = effective_mode(mode, embedder, items)
    if not items or top_k <= 0:
        return []

    lexical_rank: dict[int, int] = {}
    lexical_score: dict[int, float] = {}
    if used != "vector_only":
        scores = Bm25([item.terms for item in items]).scores(query_terms(query))
        order = sorted(
            (i for i, s in enumerate(scores) if s > 0), key=lambda i: (-scores[i], _id(items[i]))
        )[:CANDIDATES]
        for rank_no, i in enumerate(order, 1):
            lexical_rank[i] = rank_no
            lexical_score[i] = scores[i]

    vector_rank: dict[int, int] = {}
    if used in ("hybrid", "vector_only"):
        assert embedder is not None
        matrix = np.stack([item.embedding for item in items if item.embedding is not None])
        sims = matrix @ embedder.embed_query(query)
        order = sorted(range(len(items)), key=lambda i: (-float(sims[i]), _id(items[i])))
        for rank_no, i in enumerate(order[:CANDIDATES], 1):
            vector_rank[i] = rank_no

    far = CANDIDATES + 1
    ranked: list[tuple[tuple[float, int, int], int]] = []
    for i in set(lexical_rank) | set(vector_rank):
        if used == "lexical":
            key = (-lexical_score[i], lexical_rank[i], _id(items[i]))
        else:
            score = 0.0
            if used == "hybrid" and i in lexical_rank:
                score += 1 / (RRF_K + lexical_rank[i])
            if i in vector_rank:
                score += 1 / (RRF_K + vector_rank[i])
            key = (-score, vector_rank.get(i, far), _id(items[i]))
        ranked.append((key, i))
    ranked.sort()
    return [
        Ranked(items[i], -key[0], vector_rank.get(i), lexical_rank.get(i))
        for key, i in ranked[:top_k]
    ]


def fit_budget(hits: Sequence[Ranked], budget: int = RESULT_TEXT_BUDGET) -> list[Ranked]:
    """Keep hits in order while the passage text fits; the first hit is always kept."""
    kept: list[Ranked] = []
    used = 0
    for hit in hits:
        size = len(hit.chunk.content)
        if kept and used + size > budget:
            break
        kept.append(hit)
        used += size
    return kept


class Searcher:
    def __init__(self, source: ChunkSource, embedder: Embedder | None = None) -> None:
        self._source = source
        self._embedder = embedder
        self._cache: dict[int, Sequence[IndexedChunk]] = {}

    def clear_cache(self) -> None:
        self._cache.clear()

    def _tender(self, tender_id: int) -> Sequence[IndexedChunk]:
        if tender_id not in self._cache:
            self._cache[tender_id] = self._source.tender_chunks(tender_id)
        return self._cache[tender_id]

    def search_tender(
        self,
        tender_id: int,
        query: str,
        doc_types: Sequence[str] | None,
        top_k: int,
        mode: Mode = "hybrid",
    ) -> dict[str, Any]:
        chunks = self._tender(tender_id)
        used = effective_mode(mode, self._embedder, chunks)
        hits = fit_budget(
            rank(query, chunks, self._embedder, mode=used, top_k=top_k, doc_types=doc_types)
        )
        passages = []
        for hit in hits:
            c = hit.chunk
            assert isinstance(c, IndexedChunk)
            passages.append(
                {
                    "chunk_id": c.chunk_id,
                    "document_id": c.document_id,
                    "doc_type": c.doc_type,
                    "section": c.section_path or c.tag or "",
                    "page_start": c.page_start,
                    "page_end": c.page_end,
                    "text": c.content,
                }
            )
        return {"mode": used, "passages": passages}

    def search_kb(
        self,
        query: str,
        doc_types: Sequence[str] | None,
        top_k: int,
        mode: Mode = "hybrid",
    ) -> dict[str, Any]:
        chunks = self._source.kb_chunks()
        used = effective_mode(mode, self._embedder, chunks)
        hits = fit_budget(
            rank(query, chunks, self._embedder, mode=used, top_k=top_k, doc_types=doc_types)
        )
        passages = []
        for hit in hits:
            k = hit.chunk
            assert isinstance(k, IndexedKb)
            passages.append(
                {"kb_id": k.kb_id, "doc_slug": k.doc_slug, "doc_type": k.doc_type, "text": k.text}
            )
        return {"mode": used, "passages": passages}
