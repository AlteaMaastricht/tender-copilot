"""Extraction, part 1: which documents to read, the windows, and the map calls (P3).

Document text is untrusted: it goes to the gateway as data blocks, never into a prompt
variable. Reduce and post-processing come in a later step (P4).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from llm.client import ModelRefusal, OutputTruncated, SchemaValidationError
from llm.prompts import UntrustedText
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.inputs import KEY_DOC_TYPES, DocsView, DocView, is_readable
from pipeline.schemas import ExtractionPartial

MAP_WINDOW_CHARS = 12_000  # evals.budget.MAP_SECTION_CHARS imports this
EXTRACT_MAX_KEY_CHARS = 400_000  # PD2
MAP_MAX_TOKENS = 16_000
DOC_TYPE_ORDER = {"guideline": 0, "requirements": 1, "qa": 2}
DOC_TYPE_OTHER_RANK = 3  # KEY_DOC_TYPES entries not in DOC_TYPE_ORDER (PD2a)


@dataclass(frozen=True, slots=True)
class Selection:
    read: tuple[DocView, ...]  # in reading order
    skipped: tuple[int, ...]  # key documents not read: unreadable or over budget, priority order
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Window:
    document_id: int
    doc_type: str
    tag: str
    pages: tuple[PageText, ...]  # consecutive pages of one document


@dataclass(frozen=True, slots=True)
class MapResult:
    window: Window
    partial: ExtractionPartial | None  # None when the call failed
    warning: str | None


def _chars(doc: DocView) -> int:
    return sum(len(page.text) for page in doc.pages)


def _rank(doc: DocView) -> int:
    return DOC_TYPE_ORDER.get(doc.doc_type, DOC_TYPE_OTHER_RANK)


def _date_id(doc: DocView) -> tuple[str, int]:
    return (doc.published_at or "", doc.document_id)


def _priority_order(docs: list[DocView]) -> list[DocView]:
    """Budget priority: guideline, requirements, qa newest first, then other key types.

    A missing `published_at` counts as the oldest, so it comes last among the qa files.
    """
    ordered = sorted(docs, key=_reading_key)
    qa = [d for d in ordered if d.doc_type == "qa"]
    first = [d for d in ordered if _rank(d) < DOC_TYPE_ORDER["qa"]]
    rest = [d for d in ordered if _rank(d) > DOC_TYPE_ORDER["qa"]]
    return [*first, *reversed(qa), *rest]


def _reading_key(doc: DocView) -> tuple:
    return (_rank(doc), *_date_id(doc))


def select_documents(docs: DocsView, max_chars: int = EXTRACT_MAX_KEY_CHARS) -> Selection:
    """Pick the key documents to read, within `max_chars` of page text (PD2, PD2a)."""
    key = [
        d
        for d in docs.documents
        if d.doc_type in KEY_DOC_TYPES and (d.is_current or d.doc_type == "qa")
    ]
    skipped: list[int] = []
    unreadable_warnings: list[str] = []
    over_budget: list[int] = []
    read: list[DocView] = []
    total = 0
    cut = False
    for doc in _priority_order(key):
        if not is_readable(doc):
            skipped.append(doc.document_id)
            unreadable_warnings.append(
                f"key_document_unreadable:{doc.document_id}:{doc.extraction_status}"
            )
            continue
        size = _chars(doc)
        if not cut and (not read or total + size <= max_chars):
            read.append(doc)
            total += size
        else:
            cut = True
            skipped.append(doc.document_id)
            over_budget.append(doc.document_id)
    warnings = list(unreadable_warnings)
    if over_budget:
        warnings.append("token_budget_reached:" + ",".join(str(i) for i in over_budget))
    if not any(d.doc_type == "guideline" for d in read):
        warnings.append("no_guideline")
    return Selection(
        read=tuple(sorted(read, key=_reading_key)),
        skipped=tuple(skipped),
        warnings=tuple(warnings),
    )


def key_chars(selection: Selection) -> int:
    return sum(_chars(doc) for doc in selection.read)


def windows(
    selection: Selection, tags: Mapping[int, str], max_chars: int = MAP_WINDOW_CHARS
) -> list[Window]:
    """Consecutive pages of one document up to `max_chars`; an oversized page is alone."""
    result: list[Window] = []
    for doc in selection.read:
        tag = tags.get(doc.document_id, "")
        current: list[PageText] = []
        size = 0

        def flush(doc: DocView = doc, tag: str = tag) -> None:
            nonlocal current, size
            if current:
                result.append(Window(doc.document_id, doc.doc_type, tag, tuple(current)))
            current, size = [], 0

        for page in sorted(doc.pages, key=lambda p: p.page_no):
            if not page.text.strip():
                continue
            length = len(page.text)
            if current and size + length > max_chars:
                flush()
            current.append(page)
            size += length
        flush()
    return result


def map_blocks(window: Window) -> list[UntrustedText]:
    header = json.dumps(
        {"document_id": window.document_id, "doc_type": window.doc_type, "tag": window.tag},
        separators=(",", ":"),
    )
    blocks = [UntrustedText("document", header)]
    blocks.extend(
        UntrustedText(f"doc:{window.document_id} page:{page.page_no}", page.text)
        for page in window.pages
    )
    return blocks


def _failed(window: Window) -> MapResult:
    first, last = window.pages[0].page_no, window.pages[-1].page_no
    return MapResult(window, None, f"map_failed:{window.document_id}:{first}-{last}")


def _call(window: Window, env: StepEnv) -> ExtractionPartial:
    return env.gateway.call(
        task="extraction_map",
        prompt=env.prompts["extract_map"],
        data=map_blocks(window),
        schema=ExtractionPartial,
        model=env.model,
        redactor=env.redactor,
        context=env.context,
        max_tokens=MAP_MAX_TOKENS,
    )


def _once(window: Window, env: StepEnv) -> MapResult:
    try:
        return MapResult(window, _call(window, env), None)
    except (ModelRefusal, SchemaValidationError, OutputTruncated):
        return _failed(window)


def map_window(window: Window, env: StepEnv) -> list[MapResult]:
    """One map call. A truncated multi-page window is split once (PD3).

    `ProviderError` and `UnknownModelError` are not caught.
    """
    try:
        return [MapResult(window, _call(window, env), None)]
    except (ModelRefusal, SchemaValidationError):
        return [_failed(window)]
    except OutputTruncated:
        if len(window.pages) < 2:
            return [_failed(window)]
    middle = (len(window.pages) + 1) // 2
    halves = (window.pages[:middle], window.pages[middle:])
    return [
        _once(Window(window.document_id, window.doc_type, window.tag, pages), env)
        for pages in halves
    ]
