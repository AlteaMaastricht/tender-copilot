"""Chunk source over the frozen snapshot, and the search step the retrieval eval calls (S4).

Without an embedder (v1 on this machine, SD2 amendment) chunks carry no embedding, nothing is
embedded and nothing is cached; the ranker then runs BM25 alone and reports "lexical". With an
embedder, embeddings are cached per text and model so a chunking change re-embeds only changed
chunks.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from evals.snapshot import Snapshot, load_tender
from evals.targets import SearchHit, SearchStep
from rag.chunk import chunk_tender
from rag.embed import EMBEDDING_DIM, Embedder
from rag.kb import FileKb
from rag.lexical import terms
from rag.search import IndexedChunk, IndexedKb, Mode, rank

EMBED_CACHE_DIR = "data/embeddings"  # git-ignored
CHUNK_ID_STRIDE = 10_000


def embedded_text(name: str, section_path: str, content: str) -> str:
    """What is embedded: "<file name> > <section>\\n<content>". The stored content is unchanged."""
    return f"{name} > {section_path}\n{content}" if section_path else f"{name}\n{content}"


class SnapshotChunkSource:
    """Implements `ChunkSource` over the snapshot."""

    def __init__(
        self,
        snapshot: Snapshot,
        embedder: Embedder | None,
        kb: FileKb | None = None,
        cache_dir: Path = Path(EMBED_CACHE_DIR),
    ) -> None:
        self._snapshot = snapshot
        self._embedder = embedder
        self._kb = kb
        self._cache_dir = cache_dir
        self._chunks: dict[int, Sequence[IndexedChunk]] = {}
        self._kb_chunks: Sequence[IndexedKb] | None = None

    @property
    def embedder(self) -> Embedder | None:
        return self._embedder

    def tender_chunks(self, tender_id: int) -> Sequence[IndexedChunk]:
        if tender_id not in self._chunks:
            self._chunks[tender_id] = self._build(tender_id)
        return self._chunks[tender_id]

    def kb_chunks(self) -> Sequence[IndexedKb]:
        """Every KB passage, CVs included; embedded only when there is an embedder (SD8)."""
        if self._kb_chunks is None:
            self._kb_chunks = self._build_kb()
        return self._kb_chunks

    def _build_kb(self) -> list[IndexedKb]:
        if self._kb is None:
            return []
        passages = self._kb.passages()
        vectors = self._embeddings([embedded_text(p.doc_slug, p.title, p.text) for p in passages])
        return [
            IndexedKb(
                kb_id=p.kb_id,
                doc_slug=p.doc_slug,
                doc_type=p.doc_type,
                text=p.text,
                embedding=vectors[i] if vectors is not None else None,
                terms=tuple(terms(f"{p.title}\n{p.text}", p.language)),
            )
            for i, p in enumerate(passages)
        ]

    def _build(self, tender_id: int) -> list[IndexedChunk]:
        docs = load_tender(self._snapshot, tender_id).docs
        by_id = {doc.document_id: doc for doc in docs.documents}
        drafts = chunk_tender(docs)
        texts = [
            embedded_text(by_id[d.document_id].filename, d.section_path, d.content) for d in drafts
        ]
        vectors = self._embeddings(texts)
        return [
            IndexedChunk(
                chunk_id=d.document_id * CHUNK_ID_STRIDE + d.chunk_index,
                document_id=d.document_id,
                doc_type=by_id[d.document_id].doc_type,
                tag=None,
                section_path=d.section_path,
                page_start=d.page_start,
                page_end=d.page_end,
                content=d.content,
                embedding=vectors[i] if vectors is not None else None,
                terms=tuple(terms(f"{d.section_path}\n{d.content}", d.language)),
            )
            for i, d in enumerate(drafts)
        ]

    def _embeddings(self, texts: Sequence[str]) -> np.ndarray | None:
        if self._embedder is None:
            return None
        folder = self._cache_dir / self._embedder.name
        paths = [folder / f"{hashlib.sha256(t.encode()).hexdigest()}.npy" for t in texts]
        missing = [i for i, path in enumerate(paths) if not path.is_file()]
        if missing:
            folder.mkdir(parents=True, exist_ok=True)
            fresh = self._embedder.embed_passages([texts[i] for i in missing])
            for i, vector in zip(missing, fresh, strict=True):
                np.save(paths[i], vector)
        if not texts:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        return np.stack([np.load(path) for path in paths])


def snapshot_search(source: SnapshotChunkSource) -> SearchStep:
    """The search step for `evals/targets.py`, over the source's chunks and embedder."""

    def step(docs: Any, question: str, top_k: int, mode: Mode) -> list[SearchHit]:
        chunks = source.tender_chunks(docs.tender_id)
        hits = rank(question, chunks, source.embedder, mode=mode, top_k=top_k)
        found: list[SearchHit] = []
        for hit in hits:
            chunk = hit.chunk
            assert isinstance(chunk, IndexedChunk)
            found.append(SearchHit(chunk.document_id, chunk.page_start, chunk.page_end))
        return found

    return step
