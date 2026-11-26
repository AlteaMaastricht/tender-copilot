"""Snapshot chunk source and the retrieval eval over it (search plan S4). Synthetic snapshot."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from evals.run import main
from evals.snapshot import load_tender, open_snapshot
from evals.targets import LEXICAL_MODES, SEARCH_MODES, default_targets
from rag.embed import Embedder, EmbeddingUnavailable, FakeEmbedder
from rag.search import IndexedChunk, Searcher, effective_mode
from rag.snapshot_index import SnapshotChunkSource, snapshot_search
from tests.evals_stubs import SNAPSHOT, run

SNAP = open_snapshot(SNAPSHOT)
ROOT = Path(__file__).resolve().parents[1]
QUESTION = "Gunningscriteria en wegingen"


class CountingEmbedder(FakeEmbedder):
    def __init__(self) -> None:
        self.passage_calls = 0
        self.embedded: list[str] = []

    def embed_passages(self, texts):  # type: ignore[no-untyped-def]
        self.passage_calls += 1
        self.embedded.extend(texts)
        return super().embed_passages(texts)


def unavailable(key: str) -> Embedder:
    raise EmbeddingUnavailable("install the embed extra")


def test_chunks_of_9001_without_embedder_are_lexical_and_write_nothing(tmp_path) -> None:
    source = SnapshotChunkSource(SNAP, None, cache_dir=tmp_path / "cache")
    chunks = source.tender_chunks(9001)
    assert chunks and all(c.embedding is None for c in chunks)
    assert all(c.chunk_id == c.document_id * 10_000 + (c.chunk_id % 10_000) for c in chunks)
    assert not (tmp_path / "cache").exists()
    assert not source.kb_chunks()  # no KB given: no KB chunks


def test_gunningscriteria_first_in_lexical_mode() -> None:
    step = snapshot_search(SnapshotChunkSource(SNAP, None))
    docs = load_tender(SNAP, 9001).docs
    hits = step(docs, QUESTION, 5, "lexical")
    assert hits[0].document_id == 1 and hits[0].page_start <= 3 <= hits[0].page_end
    assert step(docs, QUESTION, 5, "hybrid")[0] == hits[0]  # falls back to lexical


def test_searcher_over_snapshot_reports_lexical() -> None:
    result = Searcher(SnapshotChunkSource(SNAP, None), None).search_tender(9001, QUESTION, None, 3)
    assert result["mode"] == "lexical"
    assert result["passages"][0]["document_id"] == 1


def test_cache_one_file_per_distinct_text_and_reuse(tmp_path) -> None:
    cache = tmp_path / "cache"
    first = CountingEmbedder()
    chunks = SnapshotChunkSource(SNAP, first, cache_dir=cache).tender_chunks(9001)
    files = list((cache / "fake").glob("*.npy"))
    assert first.passage_calls == 1
    assert chunks
    assert len(files) == len(set(first.embedded)) > 0
    second = CountingEmbedder()
    again = SnapshotChunkSource(SNAP, second, cache_dir=cache).tender_chunks(9001)
    assert second.passage_calls == 0
    assert all(c.embedding is not None for c in again)
    docs = load_tender(SNAP, 9001).docs
    step = snapshot_search(SnapshotChunkSource(SNAP, second, cache_dir=cache))
    for mode in SEARCH_MODES:
        assert step(docs, QUESTION, 5, mode)[0].document_id in (1, 2)
    top = step(docs, QUESTION, 5, "hybrid")[0]
    assert top.document_id == 1 and top.page_start <= 3 <= top.page_end


def test_effective_mode_rejects_an_unknown_mode() -> None:
    with pytest.raises(ValueError):
        effective_mode("fuzzy", None, [])  # type: ignore[arg-type]
    chunk = SnapshotChunkSource(SNAP, None).tender_chunks(9001)[0]
    assert isinstance(chunk, IndexedChunk)
    with pytest.raises(ValueError):
        effective_mode("", FakeEmbedder(), [chunk])  # type: ignore[arg-type]


def test_default_targets_modes() -> None:
    assert default_targets(None, SNAP).search_modes == LEXICAL_MODES
    assert default_targets(FakeEmbedder(), SNAP).search_modes == SEARCH_MODES
    assert default_targets().search is None


def test_runner_without_embedder_is_lexical_only(tmp_path) -> None:
    cache = tmp_path / "cache"
    ran = run(
        tmp_path,
        targets=None,
        embedder_loader=unavailable,
        embed_cache_dir=cache,
        suites=("retrieval",),
    )
    assert ran.code == 0
    suite = ran.suite("retrieval")
    assert suite["status"] == "ok"
    assert set(suite["metrics"]) == {"lexical"}
    assert suite["metrics"]["lexical"]["hit_at_5"]["value"] > 0
    params = ran.last["params"]
    assert params["embedding_model"] == "bge-m3"
    assert params["retrieval_mode"] == "lexical"
    assert "embed" in params["embedding_unavailable"]
    assert not cache.exists()
    rq01 = [row for row in ran.cases() if row["suite"] == "retrieval" and row["case"] == "RQ-01"]
    assert [(row["mode"], row["rank"]) for row in rq01] == [("lexical", 1)]
    assert {row["mode"] for row in ran.cases() if row["suite"] == "retrieval"} == {"lexical"}


def test_runner_with_embedder_reports_both_modes(tmp_path) -> None:
    ran = run(
        tmp_path,
        targets=None,
        embedder_loader=lambda key: FakeEmbedder(),
        embed_cache_dir=tmp_path / "cache",
        suites=("retrieval",),
        embedding_model="bge-m3",
    )
    assert ran.suite("retrieval")["status"] == "ok"
    assert set(ran.suite("retrieval")["metrics"]) == set(SEARCH_MODES)
    assert "retrieval_mode" not in ran.last["params"]
    assert ran.last["params"]["embedding_model"] == "bge-m3"
    assert ran.last["overall"]["retrieval_mode"] == "hybrid"
    assert list((tmp_path / "cache" / "fake").glob("*.npy"))


def test_no_page_text_or_question_in_case_rows(tmp_path) -> None:
    ran = run(tmp_path, targets=None, embedder_loader=unavailable, suites=("retrieval",))
    text = ran.written_text()
    assert "PAGINAKANARIE" not in text
    assert "wegingen" not in text


def test_embedding_model_option_is_parsed() -> None:
    from evals.run import _parser

    assert _parser().parse_args(["--embedding-model", "x"]).embedding_model == "x"
    assert _parser().parse_args([]).embedding_model == "bge-m3"
    assert callable(main)


def test_the_embedding_cache_is_git_ignored() -> None:
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", "data/embeddings/fake/x.npy"],
        cwd=ROOT,
        capture_output=True,
    )
    if result.returncode not in (0, 1):
        pytest.skip("git is not available")
    assert result.returncode == 0
