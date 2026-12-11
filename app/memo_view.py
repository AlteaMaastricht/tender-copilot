"""Memo view logic (plan U3, UI7). No Streamlit here.

Builds display rows from the validated ``Memo`` and re-checks every citation against the stored
page text. Nothing here writes, and contact values never leave the ``Redactor``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from app.inbox import working_days_left
from app.paths import Paths
from app.store import ApprovalRecord, DatabaseUnreachable, MemoRecord
from ingest.parsing import AMSTERDAM
from llm.redact import Redactor
from pipeline.citations import PageText, verify_redacted_citation
from pipeline.memo_render import (
    API_TAG,
    FIT_LABEL,
    MISSING,
    RECOMMENDATION_LABEL,
    STATUS_LABEL,
    limitation_sentence,
    source_tag,
)
from pipeline.schemas import Citation, KbEvidence, Memo

Row = tuple[str, ...]

KNOCKOUT_HEADERS = ("#", "Requirement", "Type", "Proof and when", "Status", "Our evidence", "Gap")
COMMITMENT_HEADERS = ("#", "Requirement", "Proof and when", "Source")
FIT_HEADERS = ("Dimension", "Weight", "Scored by", "Score (1-5)", "Rationale and source")
AWARD_HEADERS = (
    "Criterion",
    "Weight / max points",
    "How it is scored",
    "Our position",
    "Win theme",
)
RISK_HEADERS = ("#", "Risk", "Category", "Likelihood", "Impact", "Mitigation", "Source")
QUESTION_HEADERS = ("#", "Question (Dutch)", "Purpose", "Linked to", "Priority", "Source")
DEADLINE_HEADERS = ("Moment", "Date and time", "Source")

REFUSAL_TEXT: dict[str, str] = {
    "unknown_memo": "This memo no longer exists.",
    "stale_memo": "A newer memo exists for this tender; only the newest version can be decided.",
    "cancelled": "This tender is cancelled, so it cannot be decided.",
    "reanalysis_pending": "Re-analysis is pending, so the memo cannot be decided yet.",
    "already_decided": "This memo has already been decided.",
    "tender_approved": "An earlier version of this tender is already approved.",
    "closed": "The submission deadline has passed, so the tender cannot be approved.",
    "comment_required": "A comment is required for this decision.",
    "bad_user": "The user name is missing or too long.",
    "comment_too_long": "The comment is too long.",
}


class PagesView(Protocol):
    def pages(self, document_id: int) -> Sequence[PageText]: ...


@dataclass(frozen=True, slots=True)
class CitationView:
    tag: str
    quote: str
    stored_verified: bool | None
    recheck: Literal["passed", "failed", "page_missing"]
    page_label: str | None
    page_text: str | None  # redacted with the tender's Redactor

    @property
    def differs(self) -> bool:
        """The re-check disagrees with the flag stored when the memo was built."""
        if self.recheck == "page_missing" or self.stored_verified is None:
            return False
        return (self.recheck == "passed") != self.stored_verified


@dataclass(frozen=True, slots=True)
class MemoSections:
    label: str
    reason: str
    reasons: tuple[str, ...]
    conditions: tuple[str, ...]
    confidence: str
    fit_text: str
    deadlines: tuple[Row, ...]
    working_days_left: int | None
    fit: tuple[Row, ...]
    knockouts: tuple[Row, ...]
    commitments: tuple[Row, ...]
    award_basis: str
    awards: tuple[Row, ...]
    price_quality_tradeoff: str | None
    risks: tuple[Row, ...]
    questions: tuple[Row, ...]
    limitations: tuple[str, ...]


def load_memo(record: MemoRecord) -> Memo | None:
    """The validated memo, or ``None`` when the stored JSON no longer fits the schema."""
    try:
        return Memo.model_validate(record.content)
    except ValidationError:
        return None


class ContactsUnreadable(Exception):
    """``contacts.json`` exists but cannot be parsed, so names cannot be redacted (fail closed)."""


def build_redactor(paths: Paths, tender_id: int) -> Redactor:
    """The Redactor for one tender from ``contacts.json``. Names stay inside it.

    A missing file means the tender has no contacts. A file that exists but cannot be read or
    parsed raises ``ContactsUnreadable``: the caller must not show or send text unredacted.
    """
    path = paths.SNAPSHOT / "tenders" / str(tender_id) / "contacts.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return Redactor([])
    except (OSError, ValueError) as exc:
        raise ContactsUnreadable(str(tender_id)) from exc
    try:
        names = [str(n) for n in json.loads(raw).get("names", [])]
    except (ValueError, AttributeError, TypeError) as exc:
        raise ContactsUnreadable(str(tender_id)) from exc
    return Redactor(names)


def redactor_for(services: Any, tender_id: int) -> Redactor:
    """The tender's Redactor: from ``contacts.json`` in file mode, from the database otherwise.

    Raises ``ContactsUnreadable`` when the names cannot be read (the caller fails closed).
    """
    if getattr(services, "mode", "file") == "db":
        try:
            return services.store.redactor(tender_id)
        except DatabaseUnreachable:
            raise
        except Exception as exc:  # noqa: BLE001 - never carry a message that may hold a value
            raise ContactsUnreadable(str(tender_id)) from exc
    return build_redactor(services.paths, tender_id)


def _tags(memo: Memo) -> tuple[dict[int, str], dict[int, str]]:
    tags = {d.document_id: d.tag for d in memo.documents_reviewed}
    kinds = {d.document_id: d.page_kind for d in memo.documents_reviewed if d.page_kind}
    return tags, kinds


def _place(citation: Citation, kinds: Mapping[int, str]) -> str:
    word = kinds.get(citation.document_id, "page")
    return f"{word} {citation.page}"


def citation_views(
    memo: Memo, docs: PagesView, redactor: Redactor, *, show_text: bool = True
) -> list[CitationView]:
    """One view per citation. ``show_text=False`` leaves ``page_text`` empty (names unknown)."""
    tags, kinds = _tags(memo)
    views: list[CitationView] = []
    for c in memo.citations:
        page = next((p for p in docs.pages(c.document_id) if p.page_no == c.page), None)
        if page is None:
            recheck: Literal["passed", "failed", "page_missing"] = "page_missing"
            text = None
        else:
            ok = verify_redacted_citation(c, page, redactor).passed
            recheck = "passed" if ok else "failed"
            text = redactor.redact(page.text) if show_text else None
        views.append(
            CitationView(
                tag=source_tag(c, tags, kinds),
                quote=c.quote,
                stored_verified=c.verified,
                recheck=recheck,
                page_label=_place(c, kinds),
                page_text=text,
            )
        )
    return views


def _kb(items: Sequence[KbEvidence]) -> str:
    return "; ".join(f"[KB {e.doc_slug}] {e.quote}" for e in items)


def _local(moment: datetime, with_time: bool = True) -> str:
    local = moment.astimezone(AMSTERDAM)
    return local.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")


def _weight(weight_pct: float | None, max_points: float | None) -> str:
    text = (f"{weight_pct:g}%" if weight_pct is not None else "") + (
        f" / {max_points:g} pts" if max_points is not None else ""
    )
    return text.strip() or MISSING


def sections(memo: Memo, now: datetime) -> MemoSections:
    tags, kinds = _tags(memo)

    def tag(c: Citation | None) -> str:
        return source_tag(c, tags, kinds) if c else ""

    def tags_of(cs: Sequence[Citation]) -> str:
        return " ".join(tag(c) for c in cs)

    d = memo.deadlines
    date_only = "deadline_date_only" in memo.limitations
    if d.submission_deadline is None:
        closing: Row = ("Submission deadline", "unknown", API_TAG)
    else:
        closing = (
            "Submission deadline",
            _local(d.submission_deadline, not date_only),
            API_TAG,
        )
    deadlines: list[Row] = [closing]
    for label, item in (
        ("Questions deadline", d.questions_deadline),
        ("Presentation / interview / demo", d.presentation),
        ("Site visit", d.site_visit),
    ):
        if item is not None:
            deadlines.append((label, _local(item.value), tag(item.citation)))
    for i, qa in enumerate(d.qa_publications, 1):
        deadlines.append((f"Nota van Inlichtingen {i}", qa.value.isoformat(), tag(qa.citation)))
    for label, kd in (
        ("Provisional award", d.award_expected),
        ("End of standstill", d.standstill_end),
        ("Contract start", d.contract_start),
    ):
        if kd is not None:
            deadlines.append((label, kd.value.isoformat(), tag(kd.citation)))
    if d.tender_validity is not None:
        deadlines.append(
            ("Tender validity", d.tender_validity.text, tag(d.tender_validity.citation))
        )

    fit_rows: list[Row] = []
    for dim in memo.fit.dimensions:
        score = "" if dim.score is None else str(dim.score)
        why = " ".join(
            x for x in (dim.rationale or "", tag(dim.citation), _kb(dim.kb_evidence)) if x
        )
        fit_rows.append(
            (FIT_LABEL[dim.name], f"{dim.weight_pct}%", dim.scored_by, score or MISSING, why)
        )

    knock: list[Row] = []
    commit: list[Row] = []
    for ko in memo.knockout_table:
        proof = " | ".join(x for x in (ko.proof or "", ko.proof_when or "") if x)
        req = ko.requirement + (" (possibly disproportionate)" if ko.disproportionate else "")
        if ko.basis == "commitment":
            commit.append((ko.requirement_id, req, proof, tag(ko.tender_citation)))
            continue
        gap = " ".join(
            x for x in (ko.gap or "", "" if ko.mitigation == "none" else ko.mitigation) if x
        )
        knock.append(
            (
                ko.requirement_id,
                req,
                ko.kind,
                proof,
                STATUS_LABEL[ko.status],
                _kb(ko.evidence) or MISSING,
                " ".join(x for x in (gap, tag(ko.tender_citation)) if x),
            )
        )

    awards: list[Row] = [
        (
            f"{a.name} ({a.kind})",
            _weight(a.weight_pct, a.max_points),
            " ".join(x for x in (a.scoring_method or "", tag(a.citation)) if x),
            a.position or MISSING,
            " ".join(x for x in (a.win_theme or "", _kb(a.evidence)) if x),
        )
        for a in memo.award_table
    ]
    risks: list[Row] = [
        (
            r.risk_id,
            r.text,
            r.category,
            r.likelihood,
            r.impact,
            r.mitigation,
            tag(r.citation) or "-",
        )
        for r in memo.risks
    ]
    questions: list[Row] = [
        (
            q.question_id,
            q.question,
            q.purpose,
            ", ".join(q.linked_to),
            q.priority,
            tag(q.citation) or "-",
        )
        for q in memo.questions_for_qa
    ]

    fit = memo.fit
    if fit.total is not None:
        fit_text = f"{fit.total}/100"
    else:
        fit_text = (
            f"awaiting human scores (provisional {fit.provisional_min}-{fit.provisional_max}/100)"
        )

    return MemoSections(
        label=RECOMMENDATION_LABEL.get(memo.recommendation, memo.recommendation),
        reason=memo.recommendation_reason,
        reasons=tuple(memo.reasons),
        conditions=tuple(memo.conditions),
        confidence=memo.confidence,
        fit_text=fit_text,
        deadlines=tuple(deadlines),
        working_days_left=working_days_left(d.submission_deadline, now),
        fit=tuple(fit_rows),
        knockouts=tuple(knock),
        commitments=tuple(commit),
        award_basis=memo.award_basis or MISSING,
        awards=tuple(awards),
        price_quality_tradeoff=memo.price_quality_tradeoff,
        risks=tuple(risks),
        questions=tuple(questions),
        limitations=tuple(limitation_sentence(code) for code in memo.limitations),
    )


def refusal_code(
    record: MemoRecord,
    approvals: Sequence[ApprovalRecord],
    now: datetime,
    decision: Literal["approved", "rejected"],
) -> str | None:
    """The code ``decide`` would refuse with for reasons known before submit, else ``None``."""
    if not record.is_current:
        return "stale_memo"
    if record.is_cancelled:
        return "cancelled"
    if record.tender_status != "memo_ready":
        return "reanalysis_pending"
    if any(a.memo_sha256 == record.memo_sha256 for a in approvals):
        return "already_decided"
    if any(a.decision == "approved" for a in approvals):
        return "tender_approved"
    if decision == "approved" and record.deadline_at is not None and record.deadline_at <= now:
        return "closed"
    return None
