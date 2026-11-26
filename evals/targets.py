"""The pipeline steps the evals call, as one explicit table.

The evals test the real pipeline code, never a copy of it. A step that is not built yet is
`None` here, and every eval that needs it reports `not_built` and names what it waits for.
Wiring a step in is one line in `default_targets`.

The company KB comes only from the frozen snapshot (`<snapshot>/kb/`, checked against the
manifest `kb_version`), never from the repo `kb/` (decision SD8). While the manifest has no
`kb_version`, the match, chat and memo steps stay `None`.

No step ever receives the ground truth or the contact names: a document-reading step gets
`TenderDocs` only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, Literal

from agent.snapshot_backend import SnapshotToolBackend
from evals.labels import Rubric
from evals.snapshot import (
    Snapshot,
    SnapshotError,
    TenderDocs,
    as_of_date,
    deadline_truth,
    load_tender,
)
from ingest.parsing import Closing, start_of_day
from ingest.ted import TedNotice
from pipeline.chat import answer_question
from pipeline.env import StepEnv
from pipeline.extract import extract
from pipeline.filter import FilterResult, apply_hard_filter
from pipeline.inputs import page_lookup
from pipeline.match import match_all
from pipeline.memo_build import build_memo
from pipeline.memo_input import MemoInputs, tender_facts_from_notice
from pipeline.schemas import (
    ChatAnswer,
    ExtractionOutput,
    MatchingOutput,
    Memo,
    ScreeningOutput,
)
from pipeline.screen import screen
from rag.embed import Embedder
from rag.kb import FileKb, KbError, load_kb
from rag.search import Searcher

SearchMode = Literal["hybrid", "vector_only", "lexical"]
SEARCH_MODES: tuple[SearchMode, ...] = ("hybrid", "vector_only")  # with an embedder
LEXICAL_MODES: tuple[SearchMode, ...] = ("lexical",)  # BM25 alone, no embedder (SD2 amendment)


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One retrieved chunk, in rank order."""

    document_id: int
    page_start: int
    page_end: int


SearchStep = Callable[[TenderDocs, str, int, SearchMode], Sequence[SearchHit]]
ScreenStep = Callable[[TedNotice, FilterResult, StepEnv], ScreeningOutput]
ExtractStep = Callable[[TenderDocs, StepEnv], ExtractionOutput]
# Notice, TenderNed detail (None without a match), documents, then the extraction (PD7).
MatchStep = Callable[
    [TedNotice, Mapping[str, Any] | None, TenderDocs, ExtractionOutput, StepEnv], MatchingOutput
]
# Notice, TenderNed closing date, TenderNed detail, documents, then extraction and matching
# (None when the documents cannot be read: the memo is then a notice-only memo).
MemoStep = Callable[
    [
        TedNotice,
        str | None,
        Mapping[str, Any] | None,
        TenderDocs,
        ExtractionOutput | None,
        MatchingOutput | None,
        StepEnv,
    ],
    Memo,
]
# Notice, TenderNed detail, documents, question. None: the loop gave up.
ChatStep = Callable[
    [TedNotice, Mapping[str, Any] | None, TenderDocs, str, StepEnv], ChatAnswer | None
]
JudgeStep = Callable[[Memo, Rubric, StepEnv], Mapping[str, int]]  # criterion id -> score


@dataclass(frozen=True, slots=True)
class Targets:
    search: SearchStep | None = None
    search_modes: tuple[SearchMode, ...] = SEARCH_MODES  # the modes the retrieval suite reports
    screen: ScreenStep | None = None
    extract: ExtractStep | None = None
    match: MatchStep | None = None
    memo: MemoStep | None = None
    chat: ChatStep | None = None
    judge: JudgeStep | None = None

    def missing(self, names: Sequence[str]) -> list[str]:
        return [name for name in names if getattr(self, name) is None]


# What each unbuilt step waits for. Shown in the results next to `not_built`.
NO_SNAPSHOT_KB = (
    "a company KB in the frozen snapshot (data/snapshot/kb/, manifest kb_version is null): "
    "a new snapshot version after Arthur reviews kb/"
)
WAITING_FOR: dict[str, str] = {
    "search": "rag/search.py",
    "screen": "pipeline/screen.py",
    "extract": "pipeline/extract.py",
    "match": NO_SNAPSHOT_KB,
    "memo": NO_SNAPSHOT_KB,
    "chat": NO_SNAPSHOT_KB,
    "judge": "prompts/judge_v1.md and a judge step",
}
assert set(WAITING_FOR) == {f.name for f in fields(Targets)} - {"search_modes"}


def _load_snapshot_kb(snapshot: Snapshot) -> FileKb | None:
    """The KB of the frozen snapshot, or None when the manifest has no `kb_version` (SD8)."""
    if snapshot.kb_version is None:
        return None
    try:
        kb = load_kb(snapshot.root / "kb")
    except KbError as exc:
        raise SnapshotError(f"the snapshot KB cannot be read: {exc}") from None
    if kb.kb_version != snapshot.kb_version:
        raise SnapshotError(
            f"snapshot kb/ has version {kb.kb_version[:12]}, "
            f"the manifest says {snapshot.kb_version[:12]}"
        )
    return kb


def _tender_backend(
    snapshot: Snapshot,
    searcher: Searcher,
    kb: FileKb,
    notice: TedNotice,
    detail: Mapping[str, Any] | None,
    docs: TenderDocs,
) -> SnapshotToolBackend:
    # Loaded again for the TenderNed rectification, which the step signature does not carry;
    # the notice, detail and documents are the ones the runner passed.
    tender = replace(
        load_tender(snapshot, docs.tender_id), notice=notice, tenderned=detail, docs=docs
    )
    return SnapshotToolBackend(tender, searcher, kb)


def _memo_step(kb: FileKb) -> MemoStep:
    def memo(
        notice: TedNotice,
        sluitingsdatum: str | None,
        detail: Mapping[str, Any] | None,
        docs: TenderDocs,
        extraction: ExtractionOutput | None,
        matching: MatchingOutput | None,
        env: StepEnv,
    ) -> Memo:
        moment, has_time = deadline_truth(
            sluitingsdatum, notice.publication_date or notice.issue_date
        )
        filtered = apply_hard_filter(
            notice,
            sluitingsdatum=sluitingsdatum,
            tenderned_matched=detail is not None,
            now=start_of_day(as_of_date(notice)),
        )
        inputs = MemoInputs(
            tender_id=docs.tender_id,
            facts=tender_facts_from_notice(notice, detail, docs.documents_access),
            notice_title=notice.title,
            notice_description=notice.description,
            buyer_type=notice.buyers[0].legal_type if notice.buyers else None,
            estimated_value_eur=notice.estimated_value if notice.currency == "EUR" else None,
            closing=Closing(moment, has_time) if moment is not None else None,
            filter_unknown=tuple(
                name for name, rule in filtered.rules.items() if rule.outcome == "unknown"
            ),
            docs=docs,
            extraction=extraction,
            matching=matching,
        )
        return build_memo(inputs, kb=kb, env=env).memo

    return memo


def default_targets(
    embedder: Embedder | None = None,
    snapshot: Snapshot | None = None,
    cache_dir: Path | None = None,
) -> Targets:
    """The steps that exist today.

    Screening and extraction are always wired. With a snapshot, search is too. Match, chat and
    memo need the company KB of the snapshot (SD8) and run lexical-only without an embedder.
    """
    if snapshot is None:
        return Targets(screen=screen, extract=extract)
    from rag.snapshot_index import (  # avoids an import cycle
        EMBED_CACHE_DIR,
        SnapshotChunkSource,
        snapshot_search,
    )

    kb = _load_snapshot_kb(snapshot)
    source = SnapshotChunkSource(snapshot, embedder, kb, cache_dir or Path(EMBED_CACHE_DIR))
    modes = LEXICAL_MODES if embedder is None else SEARCH_MODES
    targets = Targets(
        search=snapshot_search(source), search_modes=modes, screen=screen, extract=extract
    )
    if kb is None:
        return targets
    searcher = Searcher(source, embedder)

    def match(
        notice: TedNotice,
        detail: Mapping[str, Any] | None,
        docs: TenderDocs,
        extraction: ExtractionOutput,
        env: StepEnv,
    ) -> MatchingOutput:
        backend = _tender_backend(snapshot, searcher, kb, notice, detail, docs)
        return match_all(extraction, backend=backend, env=env)

    def chat(
        notice: TedNotice,
        detail: Mapping[str, Any] | None,
        docs: TenderDocs,
        question: str,
        env: StepEnv,
    ) -> ChatAnswer | None:
        backend = _tender_backend(snapshot, searcher, kb, notice, detail, docs)
        return answer_question(
            question, [], backend=backend, pages=page_lookup(docs), env=env
        ).answer

    return replace(targets, match=match, chat=chat, memo=_memo_step(kb))
