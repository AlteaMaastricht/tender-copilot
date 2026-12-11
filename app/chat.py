"""Chat per tender (plan U5, UI5, UI6). No Streamlit here, no writes.

One question runs through ``pipeline.chat.answer_question`` (the hand-written loop, read-only
tools, citations verified in code). History lives in the caller's session object only. The
backend never returns contact data, and every shown string is redacted with the tender's
Redactor.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from agent.tools import ToolError
from app.memo_view import ContactsUnreadable, build_redactor
from app.services import CostUnreadable, Services
from app.store import LazyDocs
from llm.client import CallContext
from pipeline.chat import ChatResult, ChatTurn, answer_question
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.inputs import document_tags
from pipeline.memo_render import source_tag
from rag.chunk import chunk_tender
from rag.kb import FileKb
from rag.lexical import terms
from rag.search import IndexedChunk, IndexedKb, Searcher

QUESTION_MAX = 2_000
CHUNK_ID_STRIDE = 10_000

STOP_TEXT: dict[str, str] = {
    "step_limit": "The question needed more steps than are allowed. Try a narrower question.",
    "token_budget": "The question used up its token budget. Try a narrower question.",
    "tool_errors": "Too many tool errors. Try again or ask differently.",
    "model_error": "The model could not answer. Try again later.",
}
DB_MODE_TEXT = (
    "Chat and human scores are available in file mode until the daily job fills the database "
    "(entry 13)."
)
DECLINE_TEXT = "This question is not about this tender, so it was not answered."
REFUSAL_TEXT: dict[str, str] = {
    "chat_off": "Chat is off: CHAT_DAILY_CAP_USD is not set.",
    "cap_reached": "The daily chat budget is used up. Chat is available again tomorrow (UTC).",
    "empty": "Type a question first.",
    "too_long": f"The question is too long (at most {QUESTION_MAX} characters).",
    "unavailable": "Chat is not available: the chat services or the spend log cannot be used.",
    "redaction_unavailable": "Chat is off for this tender: its redaction list cannot be read.",
}


class ChatRefused(Exception):
    def __init__(
        self,
        code: Literal[
            "chat_off",
            "cap_reached",
            "empty",
            "too_long",
            "unavailable",
            "redaction_unavailable",
        ],
    ) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class CitationLine:
    source: str  # "[LEIDRAAD p.2, niet geverifieerd]"
    quote: str
    verified: bool


@dataclass(frozen=True, slots=True)
class ChatShown:
    question: str
    text: str  # answer text, decline sentence or stop-reason sentence
    answered: bool
    citations: tuple[CitationLine, ...] = ()
    kb_lines: tuple[str, ...] = ()
    cost_usd: Decimal = Decimal(0)


@dataclass
class ChatSession:
    tender_id: int
    context: CallContext
    turns: list[ChatTurn] = field(default_factory=list)
    shown: list[ChatShown] = field(default_factory=list)
    asked: int = 0  # counter the page uses to handle one submitted question once

    @classmethod
    def new(cls, tender_id: int) -> ChatSession:
        return cls(tender_id, CallContext.new_run(tender_id=tender_id))


class _DocsChunks:
    """ChunkSource over one tender's stored pages and the KB (lexical only)."""

    def __init__(self, docs: LazyDocs, kb: FileKb | None) -> None:
        self._docs, self._kb = docs, kb

    def tender_chunks(self, tender_id: int) -> Sequence[IndexedChunk]:
        by_id = {d.document_id: d for d in self._docs.documents}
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
                embedding=None,
                terms=tuple(terms(f"{d.section_path}\n{d.content}", d.language)),
            )
            for d in chunk_tender(self._docs)
        ]

    def kb_chunks(self) -> Sequence[IndexedKb]:
        passages = self._kb.passages() if self._kb else []
        return [
            IndexedKb(
                kb_id=p.kb_id,
                doc_slug=p.doc_slug,
                doc_type=p.doc_type,
                text=p.text,
                embedding=None,
                terms=tuple(terms(f"{p.title}\n{p.text}", p.language)),
            )
            for p in passages
        ]


class ChatBackend:
    """Read-only ``ToolBackend`` over the file store and the KB. Never returns contact data."""

    def __init__(self, services: Services, tender_id: int) -> None:
        assert services.store is not None
        self._store, self._kb, self._tender_id = services.store, services.kb, tender_id
        self._docs = self._store.docs(tender_id)
        self._searcher = Searcher(_DocsChunks(self._docs, self._kb))

    def _check(self, tender_id: int) -> None:
        if tender_id != self._tender_id:
            raise ToolError(f"This run can only read tender {self._tender_id}.")

    def get_tender(self, tender_id: int) -> dict[str, Any]:
        self._check(tender_id)
        display = self._store.tender_display(tender_id)
        if display is None:
            raise ToolError("Tender data is not available.")
        return {
            "tender_id": tender_id,
            "title": display.title,
            "buyer_name": display.buyer_name,
            "deadline_at": display.deadline_at.isoformat() if display.deadline_at else None,
            "deadline_has_time": display.deadline_has_time,
            "documents_access": display.documents_access,
        }

    def search_tender_docs(
        self, tender_id: int, query: str, doc_types: list[str] | None, top_k: int
    ) -> dict[str, Any]:
        self._check(tender_id)
        return self._searcher.search_tender(tender_id, query, doc_types, top_k)

    def read_document_pages(
        self, tender_id: int, document_id: int, page_from: int, page_to: int
    ) -> dict[str, Any]:
        self._check(tender_id)
        doc = next((d for d in self._docs.documents if d.document_id == document_id), None)
        if doc is None or doc.doc_type == "notice":
            raise ToolError(f"Document {document_id} is not part of this tender.")
        pages = [
            {"page": p.page_no, "label": None, "text": p.text}
            for p in sorted(doc.pages, key=lambda p: p.page_no)
            if page_from <= p.page_no <= page_to
        ]
        return {
            "document_id": document_id,
            "filename": doc.filename,
            "doc_type": doc.doc_type,
            "page_kind": doc.page_kind,
            "pages": pages,
        }

    def search_company_kb(
        self, query: str, doc_types: list[str] | None, top_k: int
    ) -> dict[str, Any]:
        return self._searcher.search_kb(query, doc_types, top_k)

    def get_company_facts(self, topics: list[str]) -> dict[str, Any]:
        return self._kb.facts(topics) if self._kb else {}


def _show(
    question: str, result: ChatResult, docs: LazyDocs, redact: Any
) -> tuple[ChatShown, str | None]:
    """The display object, and the answer text to keep as history (``None``: keep nothing)."""
    answer = result.answer
    if answer is None:
        text = STOP_TEXT.get(result.stop, STOP_TEXT["model_error"])
        return ChatShown(question, text, False, cost_usd=result.cost_usd), None
    if not answer.in_scope:
        return ChatShown(question, DECLINE_TEXT, False, cost_usd=result.cost_usd), None
    tags = document_tags(docs)
    kinds = {d.document_id: d.page_kind for d in docs.documents if d.page_kind}
    lines = tuple(
        CitationLine(source_tag(c, tags, kinds), redact(c.quote), c.verified is True)
        for c in answer.citations
    )
    kb_lines = tuple(
        f"[KB {redact(e.doc_slug)}] {redact(e.quote)} (not verified)" for e in answer.kb_evidence
    )
    text = redact(answer.answer)
    return ChatShown(question, text, True, lines, kb_lines, result.cost_usd), text


def ask(services: Services, session: ChatSession, question: str) -> ChatShown:
    """Answer one question. Raises ``ChatRefused`` before any model call when not allowed."""
    if services.mode == "db":
        raise ChatRefused("chat_off")
    config = services.config
    if config.chat_cap_usd is None:
        raise ChatRefused("chat_off")
    question = question.strip()
    if not question:
        raise ChatRefused("empty")
    if len(question) > QUESTION_MAX:
        raise ChatRefused("too_long")
    try:
        spent = services.chat_cost_today()
    except CostUnreadable:  # the spend is unknown: fail closed
        raise ChatRefused("cap_reached") from None
    if spent >= config.chat_cap_usd:
        raise ChatRefused("cap_reached")
    if services.store is None or services.paths is None or services.gateway is None:
        raise ChatRefused("unavailable")
    tender_id = session.tender_id
    docs = services.store.docs(tender_id)
    try:
        redactor = build_redactor(services.paths, tender_id)
    except ContactsUnreadable:
        raise ChatRefused("redaction_unavailable") from None

    def pages(document_id: int, page: int) -> PageText | None:
        return next((p for p in docs.pages(document_id) if p.page_no == page), None)

    env = StepEnv(
        gateway=services.gateway,
        model=config.chat_model,
        prompts={"chat": services.prompts["chat"]},
        context=session.context,
        redactor=redactor,
    )
    session.asked += 1
    result = answer_question(
        question,
        session.turns,
        backend=ChatBackend(services, tender_id),
        pages=pages,
        env=env,
    )
    shown, kept = _show(question, result, docs, redactor.redact)
    if kept is not None:
        session.turns.append(ChatTurn(question, kept))
    session.shown.append(shown)
    return shown


def cap_state(services: Services) -> str:
    if services.mode == "db":
        return DB_MODE_TEXT
    cap = services.config.chat_cap_usd
    if cap is None:
        return REFUSAL_TEXT["chat_off"]
    try:
        spent = services.chat_cost_today()
    except CostUnreadable:
        return REFUSAL_TEXT["cap_reached"]
    return f"Chat spend today: USD {spent:.2f} of USD {cap:.2f}."


__all__ = [
    "ChatBackend",
    "ChatRefused",
    "ChatSession",
    "ChatShown",
    "CitationLine",
    "ask",
    "cap_state",
]
