"""Extraction: which documents to read, the map calls, the reduce call and what code owns.

Part 1 (P3): select the key documents within the character budget, cut them into windows and
run one map call per window. Part 2 (P4): merge the partial results in one reduce call, then
`finish` sets what code owns (documents read, KO numbers, time zones, warnings, citation checks).

Document text is untrusted: it goes to the gateway as data blocks, never into a prompt
variable.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import time
from typing import Any, Protocol

from ingest.parsing import AMSTERDAM
from llm.client import ModelRefusal, OutputTruncated, SchemaValidationError
from llm.prompts import UntrustedText
from llm.redact import Redactor
from llm.verified import VERIFIED_FIELD, map_models, set_verified
from pipeline.citations import PageLookup, PageText, verify_citations
from pipeline.env import StepEnv
from pipeline.inputs import (
    KEY_DOC_TYPES,
    DocsView,
    DocView,
    document_tags,
    is_readable,
    page_lookup,
)
from pipeline.schemas import Citation, ExtractionOutput, ExtractionPartial, KeyDates, KeyDateTime

MAP_WINDOW_CHARS = 12_000  # evals.budget.MAP_SECTION_CHARS imports this
EXTRACT_MAX_KEY_CHARS = 400_000  # PD2
MAP_MAX_TOKENS = 16_000
DOC_TYPE_ORDER = {"guideline": 0, "requirements": 1, "qa": 2}
DOC_TYPE_OTHER_RANK = 3  # KEY_DOC_TYPES entries not in DOC_TYPE_ORDER (PD2a)
REDUCE_MAX_TOKENS = 32_000
WARN_TOKEN_BUDGET = "token_budget_reached"
WARN_NO_FINDINGS = "no_findings"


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


class MapCache(Protocol):
    """Optional store of successful map answers (scripts/run_tender.py). `has` counts nothing;
    `get` counts a hit or a miss. Only answers of a real model call are ever `put`."""

    def has(self, window: Window, env: StepEnv) -> bool: ...

    def get(self, window: Window, env: StepEnv) -> ExtractionPartial | None: ...

    def put(self, window: Window, env: StepEnv, partial: ExtractionPartial) -> None: ...


def window_sha256(window: Window, env: StepEnv) -> str:
    """SHA-256 of the map blocks as the model sees them: label and text of every block, text
    after redaction. It changes whenever the document, the pages or the redacted text change."""
    blocks = [[b.label, env.redactor.redact(b.text)] for b in map_blocks(window)]
    payload = json.dumps(blocks, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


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


def _called(window: Window, env: StepEnv, cache: MapCache | None) -> MapResult:
    """The map answer of `window`: from the cache, or from a model call that is then cached."""
    if cache is not None and (hit := cache.get(window, env)) is not None:
        return MapResult(window, hit, None)
    result = MapResult(window, _call(window, env), None)
    if cache is not None and result.partial is not None:
        cache.put(window, env, result.partial)
    return result


def _once(window: Window, env: StepEnv, cache: MapCache | None = None) -> MapResult:
    try:
        return _called(window, env, cache)
    except (ModelRefusal, SchemaValidationError, OutputTruncated):
        return _failed(window)


def map_window(window: Window, env: StepEnv, cache: MapCache | None = None) -> list[MapResult]:
    """One map call. A truncated multi-page window is split once (PD3).

    With a `cache`, an answer found there makes no call, and each successful half of a split
    window is cached on its own. When the whole is not cached but a half is, the whole is known
    to truncate: it is not sent again. `ProviderError` and `UnknownModelError` are not caught.
    """
    middle = (len(window.pages) + 1) // 2
    halves = [
        Window(window.document_id, window.doc_type, window.tag, pages)
        for pages in (window.pages[:middle], window.pages[middle:])
        if pages
    ]
    if (
        cache is not None
        and len(halves) == 2
        and not cache.has(window, env)
        and any(cache.has(half, env) for half in halves)
    ):
        return [_once(half, env, cache) for half in halves]
    try:
        return [_called(window, env, cache)]
    except (ModelRefusal, SchemaValidationError):
        return [_failed(window)]
    except OutputTruncated:
        if len(halves) < 2:
            return [_failed(window)]
    return [_once(half, env, cache) for half in halves]


# --- part 2: reduce and post-processing (P4) -----------------------------------


def is_empty(partial: ExtractionPartial) -> bool:
    """True when a map call found nothing at all."""
    dates = partial.key_dates
    return (
        not partial.lots
        and not partial.knockout_criteria
        and not partial.award_criteria
        and not partial.contract_risks
        and partial.framework is None
        and partial.award_basis is None
        and not dates.qa_publications
        and all(
            getattr(dates, name) is None
            for name in KeyDates.model_fields
            if name != "qa_publications"
        )
    )


def _without_verified(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_verified(v) for k, v in value.items() if k != VERIFIED_FIELD}
    if isinstance(value, list):
        return [_without_verified(v) for v in value]
    return value


def _kept(results: Sequence[MapResult]) -> list[MapResult]:
    return [r for r in results if r.partial is not None and not is_empty(r.partial)]


def reduce_blocks(
    selection: Selection, tags: Mapping[int, str], results: Sequence[MapResult]
) -> list[UntrustedText]:
    """The documents list, then one block per non-empty partial, with no `verified` flags."""
    documents = [
        {
            "document_id": d.document_id,
            "doc_type": d.doc_type,
            "published": d.published_at,
            "tag": tags.get(d.document_id, ""),
        }
        for d in selection.read
    ]
    blocks = [UntrustedText("documents", json.dumps(documents, separators=(",", ":")))]
    for result in _kept(results):
        assert result.partial is not None
        pages = result.window.pages
        label = (
            f"partial doc:{result.window.document_id} pages:{pages[0].page_no}-{pages[-1].page_no}"
        )
        dumped = _without_verified(json.loads(result.partial.model_dump_json(exclude_none=False)))
        blocks.append(UntrustedText(label, json.dumps(dumped, ensure_ascii=False)))
    return blocks


def empty_output(selection: Selection, warnings: Sequence[str]) -> ExtractionOutput:
    return ExtractionOutput(
        key_dates=KeyDates(submission_deadline=None, questions_deadline=None),
        lots=[],
        framework=None,
        knockout_criteria=[],
        award_basis=None,
        award_criteria=[],
        contract_risks=[],
        documents_read=[d.document_id for d in selection.read],
        documents_skipped=list(selection.skipped),
        warnings=list(dict.fromkeys(warnings)),
    )


def _citation_triples(results: Sequence[MapResult]) -> set[tuple[int, int, str]]:
    found: set[tuple[int, int, str]] = set()

    def note(model: Any) -> Any:
        if isinstance(model, Citation):
            found.add((model.document_id, model.page, model.quote))
        return model

    for result in _kept(results):
        map_models(result.partial, note)
    return found


def _local(key_dates: KeyDates) -> tuple[KeyDates, list[str]]:
    """Naive times are Amsterdam local time; aware ones are converted. Midnight is flagged."""
    updates: dict[str, KeyDateTime] = {}
    warnings: list[str] = []
    for name in KeyDates.model_fields:
        item = getattr(key_dates, name)
        if not isinstance(item, KeyDateTime):
            continue
        value = item.value
        value = (
            value.replace(tzinfo=AMSTERDAM) if value.tzinfo is None else value.astimezone(AMSTERDAM)
        )
        updates[name] = item.model_copy(update={"value": value})
        if value.timetz().replace(tzinfo=None) == time(0):
            warnings.append(f"no_time:{name}")
    return key_dates.model_copy(update=updates), warnings


def finish(
    output: ExtractionOutput,
    *,
    selection: Selection,
    results: Sequence[MapResult],
    pages: PageLookup,
    redactor: Redactor,
) -> ExtractionOutput:
    """Set the fields that code owns: documents, KO numbers, time zones, warnings, citations."""
    key_dates, no_time = _local(output.key_dates)
    criteria = [
        criterion.model_copy(update={"requirement_id": f"KO-{number:02d}"})
        for number, criterion in enumerate(output.knockout_criteria, 1)
    ]
    warnings = [
        *output.warnings,
        *selection.warnings,
        *(r.warning for r in results if r.warning),
        *no_time,
    ]
    done = output.model_copy(
        update={
            "key_dates": key_dates,
            "knockout_criteria": criteria,
            "documents_read": [d.document_id for d in selection.read],
            "documents_skipped": list(selection.skipped),
            "warnings": list(dict.fromkeys(warnings)),
        }
    )
    done = verify_citations(done, pages, redactor)
    copied = _citation_triples(results)

    def only_copies(model: Any) -> Any:
        if (
            isinstance(model, Citation)
            and (model.document_id, model.page, model.quote) not in copied
        ):
            return set_verified(model, False)
        return model

    return map_models(done, only_copies)


class ExtractionReuse(Protocol):
    """Optional lookup of a saved reduce output (scripts/run_tender.py, decision G6). Called once
    per run, after the map step and before the reduce call, with everything the reduce input is
    built from. It returns the saved output (without trusted `verified` flags) or None."""

    def lookup(
        self,
        selection: Selection,
        results: Sequence[MapResult],
        blocks: Sequence[UntrustedText],
        env: StepEnv,
    ) -> ExtractionOutput | None: ...


def extract(
    docs: DocsView,
    env: StepEnv,
    map_cache: MapCache | None = None,
    reuse: ExtractionReuse | None = None,
) -> ExtractionOutput:
    """Map every window, then reduce. Errors from the reduce call propagate.

    `map_cache` and `reuse` are for scripts/run_tender.py; the default None changes nothing.
    A reused output goes through `finish` like a fresh one, so citations are checked again."""
    selection = select_documents(docs, max_chars=EXTRACT_MAX_KEY_CHARS)
    tags = document_tags(docs)
    if not selection.read:
        return empty_output(selection, selection.warnings)
    results: list[MapResult] = []
    for window in windows(selection, tags):
        results.extend(map_window(window, env, map_cache))
    if not _kept(results):
        map_warnings = [r.warning for r in results if r.warning]
        return empty_output(selection, [*selection.warnings, *map_warnings, WARN_NO_FINDINGS])
    blocks = reduce_blocks(selection, tags, results)
    output = reuse.lookup(selection, results, blocks, env) if reuse is not None else None
    if output is None:
        output = env.gateway.call(
            task="extraction_reduce",
            prompt=env.prompts["extract_reduce"],
            data=blocks,
            schema=ExtractionOutput,
            model=env.model,
            redactor=env.redactor,
            context=env.context,
            max_tokens=REDUCE_MAX_TOKENS,
        )
    return finish(
        output,
        selection=selection,
        results=results,
        pages=page_lookup(docs),
        redactor=env.redactor,
    )


def needs_review(output: ExtractionOutput) -> bool:
    return any(
        w == WARN_TOKEN_BUDGET or w.startswith(WARN_TOKEN_BUDGET + ":") for w in output.warnings
    )
