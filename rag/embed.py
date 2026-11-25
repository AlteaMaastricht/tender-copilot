"""Local embedders (search plan S0, SD2, SD3).

Embedding runs on this machine: no tender text leaves it, so embedding is not a gateway call and
is not logged in `llm_calls`. `sentence_transformers` is in the optional `embed` extra and is
imported only inside `load_embedder`. Models are loaded from `MODEL_CACHE_DIR` at a pinned
revision; nothing is downloaded unless `allow_download=True` or the explicit command runs:

    python -m rag.embed --download bge-m3
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

MODEL_CACHE_ENV = "MODEL_CACHE_DIR"
DEFAULT_CACHE_DIR = Path("data/models")  # git-ignored
EMBEDDING_DIM = 1024


@dataclass(frozen=True, slots=True)
class ModelSpec:
    name: str  # Hugging Face repo id
    revision: str  # pinned commit hash; "" means not downloaded and not pinned yet
    query_prefix: str
    passage_prefix: str
    max_seq_length: int


MODELS: dict[str, ModelSpec] = {
    "bge-m3": ModelSpec(
        name="BAAI/bge-m3",
        revision="5617a9f61b028005a4858fdac845db406aefb181",
        query_prefix="",
        passage_prefix="",
        max_seq_length=1024,
    ),
    # SD4: compared later. The revision stays unset until it is downloaded on purpose.
    "multilingual-e5-large": ModelSpec(
        name="intfloat/multilingual-e5-large",
        revision="",
        query_prefix="query: ",
        passage_prefix="passage: ",
        max_seq_length=512,
    ),
}
DEFAULT_MODEL = "bge-m3"

# Only the files sentence-transformers needs (no ONNX copy, images or the colbert/sparse heads).
_DOWNLOAD_PATTERNS = [
    "*.json",
    "1_Pooling/*",
    "pytorch_model.bin",
    "model.safetensors",
    "sentencepiece.bpe.model",
]
_DOWNLOAD_IGNORE = ["onnx/*", "imgs/*"]


class EmbeddingUnavailable(RuntimeError):
    """The embed extra is not installed or the model is not in the local cache."""


class Embedder(Protocol):
    name: str  # stored in chunks.embedding_model, e.g. "bge-m3@5617a9f6"

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...
    def count_tokens(self, text: str) -> int: ...


def cache_dir_from_env() -> Path:
    return Path(os.environ.get(MODEL_CACHE_ENV) or DEFAULT_CACHE_DIR)


def model_dir(spec: ModelSpec, cache_dir: Path) -> Path:
    """Where `huggingface_hub` puts one revision under `cache_dir`."""
    return cache_dir / ("models--" + spec.name.replace("/", "--")) / "snapshots" / spec.revision


def _spec(key: str) -> ModelSpec:
    try:
        return MODELS[key]
    except KeyError:
        raise EmbeddingUnavailable(
            f"unknown embedding model {key!r}; known: {sorted(MODELS)}"
        ) from None


def download_model(key: str, *, cache_dir: Path | None = None) -> Path:
    """Fetch one model at its pinned revision. The only function that touches the network."""
    spec = _spec(key)
    if not spec.revision:
        raise EmbeddingUnavailable(f"{key}: no pinned revision yet; pin it before downloading")
    try:
        from huggingface_hub import snapshot_download
    except ImportError as error:
        raise EmbeddingUnavailable("install the embed extra") from error
    cache = cache_dir or cache_dir_from_env()
    cache.mkdir(parents=True, exist_ok=True)
    path = snapshot_download(
        spec.name,
        revision=spec.revision,
        cache_dir=cache,
        allow_patterns=_DOWNLOAD_PATTERNS,
        ignore_patterns=_DOWNLOAD_IGNORE,
    )
    return Path(path)


class SentenceTransformerEmbedder:
    def __init__(self, spec: ModelSpec, model, batch_size: int) -> None:
        self._spec = spec
        self._model = model
        self._batch_size = batch_size
        self.name = f"{_key_of(spec)}@{spec.revision[:8]}"

    def _encode(self, texts: list[str]) -> np.ndarray:
        vectors = self._model.encode(
            texts,
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return np.asarray(vectors, dtype=np.float32)

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        return self._encode([self._spec.passage_prefix + t for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        return self._encode([self._spec.query_prefix + text])[0]

    def count_tokens(self, text: str) -> int:
        return len(self._model.tokenizer.encode(text, add_special_tokens=False))


def _key_of(spec: ModelSpec) -> str:
    return next(k for k, v in MODELS.items() if v is spec)


def load_embedder(
    key: str = DEFAULT_MODEL,
    *,
    cache_dir: Path | None = None,
    allow_download: bool = False,
    batch_size: int = 16,
) -> Embedder:
    spec = _spec(key)
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as error:
        raise EmbeddingUnavailable("install the embed extra") from error
    if not spec.revision:
        raise EmbeddingUnavailable(f"{key}: no pinned revision yet, so it cannot be loaded")
    cache = cache_dir or cache_dir_from_env()
    path = model_dir(spec, cache)
    if not path.is_dir():
        if not allow_download:
            raise EmbeddingUnavailable(
                f"{key} is not in {cache}; run: python -m rag.embed --download {key}"
            )
        path = download_model(key, cache_dir=cache)
    model = SentenceTransformer(str(path), device="cpu")
    model.max_seq_length = spec.max_seq_length
    return SentenceTransformerEmbedder(spec, model, batch_size)


_WORD = re.compile(r"\w+", re.UNICODE)


class FakeEmbedder:
    """Tests: each lower-cased word maps to a fixed random unit vector; a text is their sum."""

    name = "fake"

    @staticmethod
    def _word_vector(word: str) -> np.ndarray:
        seed = int.from_bytes(hashlib.sha256(word.encode()).digest()[:8], "big")
        vector = np.random.default_rng(seed).standard_normal(EMBEDDING_DIM)
        return vector / np.linalg.norm(vector)

    def _one(self, text: str) -> np.ndarray:
        total = np.zeros(EMBEDDING_DIM)
        for word in _WORD.findall(text.lower()):
            total += self._word_vector(word)
        norm = np.linalg.norm(total)
        if norm == 0:  # no words: a fixed vector, so the norm is still 1
            return self._word_vector("")
        return total / norm

    def embed_passages(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        return np.stack([self._one(t) for t in texts]).astype(np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self._one(text).astype(np.float32)

    def count_tokens(self, text: str) -> int:
        return len(_WORD.findall(text))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m rag.embed")
    parser.add_argument("--download", metavar="MODEL", choices=sorted(MODELS), required=True)
    args = parser.parse_args(argv)
    try:
        path = download_model(args.download)
    except EmbeddingUnavailable as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"{args.download} is in {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
