"""The memo draft call and its checks (plan P8). Assembly into `Memo` comes in P9.

The model proposes fit scores, award positions, risks and questions. Code keeps only what it can
tie to a verified citation or to a pre-fetched KB passage, and numbers every identifier itself.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from llm.prompts import UntrustedText
from pipeline.env import StepEnv
from pipeline.kb_prefetch import Prefetch
from pipeline.memo import FIT_WEIGHTS
from pipeline.memo_input import AwardItem, MemoInputs
from pipeline.prompt_specs import MEMO, company_sections
from pipeline.schemas import (
    AwardPosition,
    AwardRow,
    Citation,
    ExtractionOutput,
    FitDimension,
    FitDraft,
    KbEvidence,
    KnockoutRow,
    LotScope,
    MatchingOutput,
    MemoDraft,
    QaQuestion,
    RiskRow,
)

FALLBACK_RATIONALE = "Not scored: the memo draft could not be written."
_FALLBACK_DESCRIPTION_CHARS = 1_000
_FALLBACK_SUMMARY_CHARS = 1_200
_COPILOT_NAMES = tuple(name for name, (_w, by) in FIT_WEIGHTS.items() if by == "copilot")


@dataclass(frozen=True, slots=True)
class CheckedDraft:
    summary: str
    target_lots: list[str]
    fit: list[FitDimension]  # four copilot dimensions, checked
    price_quality_tradeoff: str | None
    award_rows: list[AwardRow]
    risks: list[RiskRow]
    questions: list[QaQuestion]


def citation_key(c: Citation) -> tuple[int, int, str]:
    return (c.document_id, c.page, c.quote)


def _citations(value: Any) -> list[Citation]:
    """Every `Citation` anywhere inside a pydantic value."""
    if isinstance(value, Citation):
        return [value]
    if isinstance(value, BaseModel):
        return [c for name in type(value).model_fields for c in _citations(getattr(value, name))]
    if isinstance(value, list | tuple):
        return [c for item in value for c in _citations(item)]
    if isinstance(value, dict):
        return [c for item in value.values() for c in _citations(item)]
    return []


def allowed_citations(
    extraction: ExtractionOutput, rows: Sequence[KnockoutRow], matching: MatchingOutput | None
) -> set[tuple[int, int, str]]:
    """Triples of the verified citations in the memo input (ARCHITECTURE 5.4)."""
    found = [*_citations(extraction), *_citations(list(rows))]
    if matching is not None:
        found += _citations(matching)
    return {citation_key(c) for c in found if c.verified is True}


def call_draft(blocks: Sequence[UntrustedText], env: StepEnv) -> MemoDraft:
    return env.gateway.call(
        task=MEMO.stage,
        prompt=env.prompts["memo"],
        data=list(blocks),
        schema=MemoDraft,
        model=env.model,
        redactor=env.redactor,
        context=env.context,
        variables={"company_profile": company_sections(MEMO.company_sections)},
    )


def _fit(draft: FitDraft, allowed: set[tuple[int, int, str]], kb_keys: frozenset) -> FitDimension:
    citation = draft.citation
    if citation is not None:
        if citation_key(citation) in allowed:
            # Equal to a verified citation in the memo input, so it is verified too.
            citation = citation.model_copy(update={"verified": True})
        else:
            citation = None
    evidence: list[KbEvidence] = [e for e in draft.kb_evidence if (e.kb_id, e.doc_slug) in kb_keys]
    score = draft.score if citation is not None or evidence else None
    return FitDimension(
        name=draft.name,
        weight_pct=FIT_WEIGHTS[draft.name][0],
        scored_by="copilot",
        score=score,
        rationale=draft.rationale,
        citation=citation,
        kb_evidence=evidence,
    )


def _award_rows(positions: dict[str, AwardPosition], award: Sequence[AwardItem]) -> list[AwardRow]:
    # Positions with an unknown ID are never looked up, so they fall away.
    names = {item.criterion_id: item.criterion.name for item in award}
    rows = []
    for item in award:
        c = item.criterion
        name = f"{names[item.parent]} / {c.name}" if item.parent in names else c.name
        position = positions.get(item.criterion_id)
        rows.append(
            AwardRow(
                name=name,
                kind=c.kind,
                weight_pct=c.weight_pct,
                max_points=c.max_points,
                scoring_method=c.scoring_method,
                position=position.position if position else None,
                win_theme=position.win_theme if position else None,
                evidence=position.evidence if position else [],
                citation=c.citation,
            )
        )
    return rows


def check_draft(
    draft: MemoDraft,
    *,
    allowed: set[tuple[int, int, str]],
    award: Sequence[AwardItem],
    lots: Sequence[LotScope],
    rows: Sequence[KnockoutRow],
    prefetch: Prefetch,
) -> CheckedDraft:
    kb_keys = prefetch.evidence_keys()  # passages and facts in the block (PD13, PD13a)
    risk_ids: dict[str, str] = {}
    risks = []
    for number, risk in enumerate(draft.risks, start=1):
        new_id = f"R-{number:02d}"
        risk_ids.setdefault(risk.risk_id, new_id)
        # A citation that is not allowed stays; P9 marks it unverified.
        risks.append(risk.model_copy(update={"risk_id": new_id}))
    row_ids = {row.requirement_id for row in rows}
    questions = []
    for number, question in enumerate(draft.questions_for_qa, start=1):
        linked: list[str] = []
        for old in question.linked_to:
            new = risk_ids.get(old) if old.startswith("R-") else old if old in row_ids else None
            if new is not None and new not in linked:
                linked.append(new)
        questions.append(
            question.model_copy(update={"question_id": f"Q-{number:02d}", "linked_to": linked})
        )
    lot_ids = {lot.lot_identifier for lot in lots}
    return CheckedDraft(
        summary=draft.summary,
        target_lots=[lot for lot in draft.target_lots if lot in lot_ids],
        fit=[_fit(f, allowed, kb_keys) for f in draft.fit],
        price_quality_tradeoff=draft.price_quality_tradeoff,
        award_rows=_award_rows({p.criterion_id: p for p in draft.award_positions}, award),
        risks=risks,
        questions=questions,
    )


def draft_fallback(inputs: MemoInputs, award: Sequence[AwardItem], env: StepEnv) -> CheckedDraft:
    """PD5: no draft, so the summary is the redacted notice text and nothing is scored."""
    title = env.redactor.redact(inputs.notice_title or "")
    description = env.redactor.redact(inputs.notice_description or "")
    summary = "\n\n".join(t for t in (title, description[:_FALLBACK_DESCRIPTION_CHARS]) if t)
    return CheckedDraft(
        summary=summary[:_FALLBACK_SUMMARY_CHARS],
        target_lots=[],
        fit=[
            FitDimension(
                name=name,  # type: ignore[arg-type]
                weight_pct=FIT_WEIGHTS[name][0],
                scored_by="copilot",
                rationale=FALLBACK_RATIONALE,
            )
            for name in _COPILOT_NAMES
        ],
        price_quality_tradeoff=None,
        award_rows=_award_rows({}, award),
        risks=[],
        questions=[],
    )
