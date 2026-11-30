"""The company knowledge base as files (pipeline plan P5, PD6).

One Markdown file per KB document in `kb/`, with TOML front matter between two `+++` lines.
Facts are declared in the front matter; each fact's `quote` must occur verbatim in exactly one
passage of its file, so a fact always has a citable passage. A file marked `draft = true`
has not been reviewed yet (by Arthur or his proxy, APD2); the flag travels on every passage of
that file.
"""

from __future__ import annotations

import hashlib
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, get_args

from agent.tools import FactTopic, KbDocType

DOC_TYPES: tuple[str, ...] = get_args(KbDocType)
FACT_TOPICS: tuple[str, ...] = get_args(FactTopic)
LIST_TOPICS = frozenset({"certifications", "references"})  # one fact per entry
_FENCE = "+++"


class KbError(ValueError):
    """A KB file is malformed. The message names the file."""


@dataclass(frozen=True, slots=True)
class KbPassage:
    kb_id: int
    doc_slug: str
    doc_type: str
    title: str
    language: str
    chunk_index: int
    text: str
    draft: bool = False  # the file is an unreviewed draft


@dataclass(frozen=True, slots=True)
class KbFact:
    topic: str
    value: Any
    kb_id: int
    doc_slug: str
    text: str  # the passage the quote was found in


class KbSource(Protocol):
    kb_version: str

    def passages(self, doc_types: Sequence[str] | None = None) -> list[KbPassage]: ...

    def facts(self, topics: Sequence[str]) -> dict[str, Any]: ...


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.md"), key=lambda p: p.name)


def kb_version(folder: Path) -> str:
    """SHA-256 over the sorted (relative path, file sha256) pairs."""
    digest = hashlib.sha256()
    for path in _files(folder):
        digest.update(f"{path.relative_to(folder).as_posix()}\t{_sha256(path)}\n".encode())
    return digest.hexdigest()


def _split(text: str, name: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    fences = [i for i, line in enumerate(lines) if line.strip() == _FENCE]
    if len(fences) < 2 or fences[0] != 0:
        raise KbError(f"{name}: front matter between two '{_FENCE}' lines is missing")
    try:
        meta = tomllib.loads("\n".join(lines[fences[0] + 1 : fences[1]]))
    except tomllib.TOMLDecodeError as exc:
        raise KbError(f"{name}: front matter is not valid TOML: {exc}") from None
    return meta, "\n".join(lines[fences[1] + 1 :])


def _passage_texts(body: str) -> list[str]:
    """Split on lines starting with `## `. Text before the first heading is passage 0."""
    chunks: list[list[str]] = [[]]
    for line in body.splitlines():
        if line.startswith("## "):
            chunks.append([])
        chunks[-1].append(line)
    return [text for chunk in chunks if (text := "\n".join(chunk).strip())]


def _string(meta: dict[str, Any], key: str, name: str) -> str:
    value = meta.get(key)
    if not isinstance(value, str) or not value.strip():
        raise KbError(f"{name}: front matter needs a text value for '{key}'")
    return value


class FileKb:
    """The KB read from a folder. Implements `KbSource`."""

    def __init__(self, version: str, passages: list[KbPassage], facts: list[KbFact]) -> None:
        self.kb_version = version
        self._passages = passages
        self._facts = facts

    def passages(self, doc_types: Sequence[str] | None = None) -> list[KbPassage]:
        if doc_types is None:
            return list(self._passages)
        return [p for p in self._passages if p.doc_type in doc_types]

    def facts(self, topics: Sequence[str]) -> dict[str, Any]:
        """The `get_company_facts` shape. A topic with no fact is absent."""
        result: dict[str, Any] = {}
        for topic in topics:
            found = [
                {"value": f.value, "kb_id": f.kb_id, "doc_slug": f.doc_slug, "text": f.text}
                for f in self._facts
                if f.topic == topic
            ]
            if not found:
                continue
            result[topic] = found if topic in LIST_TOPICS else found[0]
        return result


def load_kb(folder: Path) -> FileKb:
    if not folder.is_dir():
        raise KbError(f"{folder}: KB folder not found")
    passages: list[KbPassage] = []
    facts: list[KbFact] = []
    for path in _files(folder):
        name = path.name
        meta, body = _split(path.read_text(encoding="utf-8"), name)
        slug = _string(meta, "doc_slug", name)
        if slug != path.stem:
            raise KbError(f"{name}: doc_slug '{slug}' must equal the file name '{path.stem}'")
        doc_type = _string(meta, "doc_type", name)
        if doc_type not in DOC_TYPES:
            raise KbError(f"{name}: doc_type '{doc_type}' is not one of {', '.join(DOC_TYPES)}")
        title = _string(meta, "title", name)
        language = _string(meta, "language", name)
        draft = meta.get("draft", False)
        if not isinstance(draft, bool):
            raise KbError(f"{name}: 'draft' must be true or false")
        own = [
            KbPassage(
                kb_id=len(passages) + index + 1,
                doc_slug=slug,
                doc_type=doc_type,
                title=title,
                language=language,
                chunk_index=index,
                text=text,
                draft=draft,
            )
            for index, text in enumerate(_passage_texts(body))
        ]
        raw_facts = meta.get("facts", [])
        if not isinstance(raw_facts, list):
            raise KbError(f"{name}: 'facts' must be a list of [[facts]] tables")
        for raw in raw_facts:
            if not isinstance(raw, dict):
                raise KbError(f"{name}: each fact must be a [[facts]] table")
            topic, quote = raw.get("topic"), raw.get("quote")
            if topic not in FACT_TOPICS:
                raise KbError(
                    f"{name}: fact topic {topic!r} is not one of {', '.join(FACT_TOPICS)}"
                )
            if not isinstance(quote, str) or not quote or "value" not in raw:
                raise KbError(f"{name}: fact '{topic}' needs a value and a quote")
            holders = [p for p in own if quote in p.text]
            if len(holders) != 1:
                raise KbError(
                    f"{name}: quote of fact '{topic}' occurs in {len(holders)} passages, not 1"
                )
            if topic not in LIST_TOPICS and any(f.topic == topic for f in facts):
                raise KbError(f"{name}: topic '{topic}' is declared more than once")
            facts.append(KbFact(topic, raw["value"], holders[0].kb_id, slug, holders[0].text))
        passages.extend(own)
    return FileKb(kb_version(folder), passages, facts)
