"""Embedders (search plan S0). No test downloads anything; `model` tests need the cached model."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from rag import embed
from rag.embed import (
    EMBEDDING_DIM,
    MODELS,
    EmbeddingUnavailable,
    FakeEmbedder,
    cache_dir_from_env,
    load_embedder,
    model_dir,
)

ROOT = Path(__file__).resolve().parent.parent


def test_fake_vectors_are_unit_length_with_the_schema_dimension():
    vectors = FakeEmbedder().embed_passages(["Gunningscriteria en wegingen", "Inleiding", ""])
    assert vectors.shape == (3, EMBEDDING_DIM)
    assert vectors.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1.0, rtol=1e-5)
    assert FakeEmbedder().embed_query("x").shape == (EMBEDDING_DIM,)


def test_fake_texts_sharing_words_are_closer_than_unrelated_ones():
    fake = FakeEmbedder()
    query = fake.embed_query("gunningscriteria")
    related, unrelated = fake.embed_passages(["Gunningscriteria en wegingen", "Inleiding"])
    assert query @ related > query @ unrelated


def test_fake_is_deterministic_and_case_insensitive():
    fake = FakeEmbedder()
    np.testing.assert_array_equal(
        fake.embed_query("Prijs Kwaliteit"), fake.embed_query("prijs kwaliteit")
    )
    assert fake.embed_passages([]).shape == (0, EMBEDDING_DIM)
    assert fake.count_tokens("een twee drie") == 3


def test_without_the_extra_loading_raises_embedding_unavailable(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(EmbeddingUnavailable, match="embed extra"):
        load_embedder(cache_dir=tmp_path)


def test_a_missing_model_is_not_downloaded(monkeypatch, tmp_path):
    class Stub:  # stands in for the package, so the test also runs without the extra
        SentenceTransformer = object

    monkeypatch.setitem(sys.modules, "sentence_transformers", Stub)

    def no_network(*args, **kwargs):
        raise AssertionError("download attempted")

    monkeypatch.setattr(embed, "download_model", no_network)
    with pytest.raises(EmbeddingUnavailable, match="--download bge-m3"):
        load_embedder("bge-m3", cache_dir=tmp_path)


def test_the_e5_model_is_unpinned_and_loading_it_does_not_download(monkeypatch, tmp_path):
    class Stub:
        SentenceTransformer = object

    monkeypatch.setitem(sys.modules, "sentence_transformers", Stub)
    real_download = embed.download_model
    monkeypatch.setattr(embed, "download_model", lambda *a, **k: pytest.fail("download"))
    assert MODELS["multilingual-e5-large"].revision == ""
    with pytest.raises(EmbeddingUnavailable, match="no pinned revision"):
        load_embedder("multilingual-e5-large", cache_dir=tmp_path, allow_download=True)
    with pytest.raises(EmbeddingUnavailable, match="no pinned revision"):
        real_download("multilingual-e5-large", cache_dir=tmp_path)


def test_unknown_model_key_raises():
    with pytest.raises(EmbeddingUnavailable, match="unknown"):
        load_embedder("nope")


def test_bge_m3_is_pinned_to_a_full_commit_hash():
    spec = MODELS["bge-m3"]
    assert spec.name == "BAAI/bge-m3"
    assert len(spec.revision) == 40 and set(spec.revision) <= set("0123456789abcdef")
    assert (spec.query_prefix, spec.passage_prefix) == ("", "")
    assert MODELS["multilingual-e5-large"].passage_prefix == "passage: "


def test_cache_dir_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("MODEL_CACHE_DIR", raising=False)
    assert cache_dir_from_env() == Path("data/models")
    monkeypatch.setenv("MODEL_CACHE_DIR", "/somewhere")
    assert cache_dir_from_env() == Path("/somewhere")
    assert model_dir(MODELS["bge-m3"], Path("/c")).parts[-3:-1] == (
        "models--BAAI--bge-m3",
        "snapshots",
    )


def test_the_model_cache_is_git_ignored():
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", "data/models/models--BAAI--bge-m3/x.bin"],
        cwd=ROOT,
        capture_output=True,
    )
    if result.returncode not in (0, 1):
        pytest.skip("git is not available")
    assert result.returncode == 0


@pytest.fixture(scope="module")
def real_embedder():
    try:
        return load_embedder("bge-m3")
    except EmbeddingUnavailable as error:
        pytest.skip(f"real model not available: {error}")


@pytest.mark.model
def test_real_bge_m3_ranks_the_matching_dutch_heading_first(real_embedder):
    vectors = real_embedder.embed_passages(["Gunningscriteria en wegingen", "Inleiding"])
    query = real_embedder.embed_query("gunningscriteria")
    assert vectors.shape == (2, EMBEDDING_DIM)
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1.0, rtol=1e-4)
    assert query @ vectors[0] > query @ vectors[1]
    assert real_embedder.name.startswith("bge-m3@")
    assert real_embedder.count_tokens("Gunningscriteria en wegingen") > 1
