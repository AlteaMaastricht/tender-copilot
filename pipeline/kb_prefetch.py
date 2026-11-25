"""The company evidence block for the memo (P5). CV passages are never included (2.5)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from llm.prompts import UntrustedText
from rag.kb import FACT_TOPICS, KbPassage, KbSource

MEMO_KB_DOC_TYPES = ("profile", "certification", "reference", "policy")  # no CVs
MEMO_KB_MAX_CHARS = 15_000

__all__ = ["FACT_TOPICS", "MEMO_KB_DOC_TYPES", "MEMO_KB_MAX_CHARS", "Prefetch", "prefetch_kb"]


@dataclass(frozen=True, slots=True)
class Prefetch:
    block: UntrustedText  # label "company_kb"
    passages: tuple[KbPassage, ...]
    dropped: int  # passages left out by the size cap


def prefetch_kb(kb: KbSource, max_chars: int = MEMO_KB_MAX_CHARS) -> Prefetch:
    """Whole passages in type order, then slug, then chunk, as a strict prefix within the cap."""
    order = {name: index for index, name in enumerate(MEMO_KB_DOC_TYPES)}
    candidates = sorted(
        kb.passages(MEMO_KB_DOC_TYPES),
        key=lambda p: (order[p.doc_type], p.doc_slug, p.chunk_index),
    )
    kept: list[KbPassage] = []
    total = 0
    for passage in candidates:
        if total + len(passage.text) > max_chars:
            break
        kept.append(passage)
        total += len(passage.text)
    cv_ids = {p.kb_id for p in kb.passages(["cv"])}
    facts: dict[str, Any] = {}
    for topic, found in kb.facts(FACT_TOPICS).items():
        entries = [found] if isinstance(found, dict) else found
        kept_entries = [e for e in entries if e["kb_id"] not in cv_ids]
        if kept_entries:
            facts[topic] = kept_entries[0] if isinstance(found, dict) else kept_entries
    payload = {
        "passages": [
            {"kb_id": p.kb_id, "doc_slug": p.doc_slug, "doc_type": p.doc_type, "text": p.text}
            for p in kept
        ],
        "facts": facts,
    }
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return Prefetch(UntrustedText("company_kb", text), tuple(kept), len(candidates) - len(kept))
