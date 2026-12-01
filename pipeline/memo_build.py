"""The memo draft call and its checks (P8), assembly (P9), notice-only memo and re-scoring (P10).

The model proposes fit scores, award positions, risks and questions. Code keeps only what it can
tie to a verified citation or to a pre-fetched KB passage, and numbers every identifier itself.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from ingest.parsing import AMSTERDAM, Closing
from llm.client import GatewayError
from llm.prompts import UntrustedText
from llm.providers.base import ProviderError
from llm.redact import Redactor
from llm.verified import map_models, set_verified
from pipeline.citations import PageLookup, verify_citations
from pipeline.env import StepEnv
from pipeline.inputs import document_tags, documents_missing, page_lookup, tagged_documents
from pipeline.kb_prefetch import Prefetch, prefetch_kb
from pipeline.memo import FIT_WEIGHTS, RecommendationResult, recommend
from pipeline.memo_input import (
    AwardItem,
    HumanScores,
    MemoInputs,
    draft_blocks,
    flatten_award,
    knockout_rows,
)
from pipeline.prompt_specs import MEMO, MEMO_REASON, company_sections
from pipeline.schemas import (
    AwardPosition,
    AwardRow,
    Citation,
    ExtractionOutput,
    FitDimension,
    FitDraft,
    FitScore,
    KbEvidence,
    KnockoutCriterion,
    KnockoutRow,
    Level,
    LotScope,
    MatchingOutput,
    Memo,
    MemoDeadlines,
    MemoDraft,
    MemoReason,
    QaQuestion,
    RequirementMatch,
    ReviewedDocument,
    RiskRow,
    knockout_basis,
)
from rag.kb import KbSource

FALLBACK_RATIONALE = "Not scored: the memo draft could not be written."
NOTICE_ONLY_RATIONALE = "Not scored: the tender documents could not be read."
_FALLBACK_DESCRIPTION_CHARS = 1_000
_FALLBACK_SUMMARY_CHARS = 1_200
_COPILOT_NAMES = tuple(name for name, (_w, by) in FIT_WEIGHTS.items() if by == "copilot")


CONFIDENCE_UNVERIFIED_SHARE = 0.25
KEY_DOC_WARNINGS = (
    "key_document_unreadable:",
    "token_budget_reached",
    "map_failed:",
    "no_guideline",
)

# One fixed sentence per reason code of `decide_recommendation` (pipeline/memo.py).
REASON_SENTENCES: dict[str, str] = {
    "documents_missing": "The tender documents could not be read: a person must review it.",
    "no_knockouts_found": "No knock-out requirement that needs company evidence was found, "
    "only formal steps or commitments: review it.",
    "duplicate_requirement_id": "The knock-out table has a duplicate identifier: review it.",
    "match_without_knockout": "A match result has no knock-out requirement: review the table.",
    "knockout_unmatched": "A knock-out requirement has no match result: review it.",
    "knockout_not_met": "A knock-out requirement is not met and the gap cannot be closed.",
    "knockout_not_met_unverified": "A knock-out looks not met, but its citation is unverified.",
    "knockout_citation_unverified": "A knock-out citation could not be verified: check it.",
    "knockout_unclear": "A knock-out requirement could not be assessed: check it.",
    "knockout_awaiting_qa": "A knock-out requirement depends on the buyer's answer to a question.",
    "lot_specific_knockout": "A knock-out for some lots only is not met: decide which lots to bid.",
    "knockout_gap_closable": "A knock-out gap can be closed with a partner or before closing.",
    "fit_bid": "The fit score is 70 or more.",
    "fit_bid_conditional": "The fit score is from 50 to 69.",
    "fit_no_bid": "The fit score is below 50.",
    "fit_range_50_or_above": "The fit score can still move, but stays at 50 or more.",
    "awaiting_human_scores": "The bid team has not yet scored its three fit dimensions.",
    "fit_score_incomplete": "At least one fit dimension has no score.",
}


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


# --- P9: recommendation, reason call and assembly --------------------------------


@dataclass(frozen=True, slots=True)
class MemoResult:
    memo: Memo
    prompt_version: str  # "memo_v2+memo_reason_v2"
    model: str
    fit_score: int | None
    fit_score_min: int
    fit_score_max: int
    citations_total: int
    citations_verified: int


def human_dimensions(human: HumanScores | None) -> list[FitDimension]:
    if human is None:
        return []
    scores = {
        "win_probability": human.win_probability,
        "commercial": human.commercial,
        "strategic_value": human.strategic_value,
    }
    return [
        FitDimension(
            name=name,  # type: ignore[arg-type]
            weight_pct=FIT_WEIGHTS[name][0],
            scored_by="human",
            score=score,
            rationale=human.rationale.get(name),
        )
        for name, score in scores.items()
    ]


def deadline_differs(extracted: datetime, closing: Closing) -> bool:
    """Compared in Amsterdam time. A date-only side compares by date."""
    local = (
        extracted.replace(tzinfo=AMSTERDAM)
        if extracted.tzinfo is None
        else extracted.astimezone(AMSTERDAM)
    )
    official = closing.moment.astimezone(AMSTERDAM)
    if local.date() != official.date():
        return True
    if closing.has_time and local.time() != local.time().replace(hour=0, minute=0, second=0):
        return abs(local - official) > timedelta(minutes=60)
    return False


def reason_blocks(
    rows: Sequence[KnockoutRow],
    fit: FitScore,
    award_rows: Sequence[AwardRow],
    risks: Sequence[RiskRow],
) -> list[UntrustedText]:
    """The four blocks `memo_reason_v2` names. No citations, no quotes, no rationale text.

    Human dimensions are never sent (ARCHITECTURE 3, memo_human_inputs): the fit block lists
    the copilot dimensions only.
    """

    def block(label: str, value: object) -> UntrustedText:
        return UntrustedText(label, json.dumps(value, ensure_ascii=False))

    return [
        block(
            "knockout_table",
            [
                {
                    "requirement_id": r.requirement_id,
                    "requirement": r.requirement,
                    "kind": r.kind,
                    "basis": r.basis,
                    "status": r.status,
                    "gap": r.gap,
                    "mitigation": r.mitigation,
                }
                for r in rows
            ],
        ),
        block(
            "fit",
            {
                "dimensions": [
                    {"name": d.name, "score": d.score}
                    for d in fit.dimensions
                    if d.scored_by == "copilot"
                ],
                "provisional_min": fit.provisional_min,
                "provisional_max": fit.provisional_max,
                "total": fit.total,
            },
        ),
        block(
            "award_table",
            [
                {"name": a.name, "kind": a.kind, "weight_pct": a.weight_pct, "position": a.position}
                for a in award_rows
            ],
        ),
        block(
            "risks",
            [
                {
                    "risk_id": r.risk_id,
                    "text": r.text,
                    "category": r.category,
                    "likelihood": r.likelihood,
                    "impact": r.impact,
                    "mitigation": r.mitigation,
                }
                for r in risks
            ],
        ),
    ]


def call_reason(
    result: RecommendationResult, blocks: Sequence[UntrustedText], env: StepEnv
) -> MemoReason:
    """The recommendation goes in as a trusted variable; the model only explains it."""
    return env.gateway.call(
        task=MEMO_REASON.stage,
        prompt=env.prompts["memo_reason"],
        data=list(blocks),
        schema=MemoReason,
        model=env.model,
        redactor=env.redactor,
        context=env.context,
        variables={
            "recommendation": result.recommendation,
            "reason_codes": ", ".join(result.reasons),
        },
    )


def fallback_reason(result: RecommendationResult) -> MemoReason:
    sentences = [REASON_SENTENCES[code] for code in result.reasons]
    return MemoReason(
        recommendation_reason=sentences[0] if sentences else "",
        reasons=sentences[:3],
        conditions=[],
    )


def _key(c: Citation) -> tuple[int, int, str]:
    return citation_key(c)


def collect_citations(memo: Memo) -> list[Citation]:
    """Every citation in field order, de-duplicated by triple, first occurrence kept."""
    found: list[Citation] = []

    def collect(model: BaseModel) -> BaseModel:
        if isinstance(model, Citation):
            found.append(model)
        return model

    map_models(memo.model_copy(update={"citations": []}), collect)
    unique: dict[tuple[int, int, str], Citation] = {}
    for citation in found:
        unique.setdefault(_key(citation), citation)
    return list(unique.values())


def finalise_citations(
    memo: Memo,
    *,
    allowed: set[tuple[int, int, str]],
    pages: PageLookup,
    redactor: Redactor,
) -> Memo:
    """Check every citation against its page; one the model wrote itself never counts (R1)."""
    checked = verify_citations(memo.model_copy(update={"citations": []}), pages, redactor)

    def restrict(model: BaseModel) -> BaseModel:
        if isinstance(model, Citation) and model.verified and _key(model) not in allowed:
            return set_verified(model, False)
        return model

    memo = map_models(checked, restrict)
    return memo.model_copy(update={"citations": collect_citations(memo)})


def _evidence_only(knockouts: Sequence[KnockoutCriterion]) -> list[KnockoutCriterion]:
    return [k for k in knockouts if knockout_basis(k) == "evidence"]


def memo_confidence(
    *,
    documents_missing: bool,
    knockouts: Sequence[KnockoutCriterion],
    matches: Sequence[RequirementMatch],
    fit: FitScore,
    citations: Sequence[Citation],
    warnings: Sequence[str],
) -> Level:
    """PD9. Confidence never feeds the recommendation."""
    relevant = _evidence_only(knockouts)
    by_id = {m.requirement_id: m for m in matches}
    unverified = sum(1 for c in citations if c.verified is not True)
    key_warning = any(w.startswith(KEY_DOC_WARNINGS) for w in warnings)
    knockout_unverified = any(
        k.citation.verified is not True
        or (
            (m := by_id.get(k.requirement_id)) is not None
            and m.tender_citation.verified is not True
        )
        for k in relevant
    )
    if (
        documents_missing
        or not relevant
        or knockout_unverified
        or (citations and unverified / len(citations) >= CONFIDENCE_UNVERIFIED_SHARE)
        or key_warning
    ):
        return "low"
    copilot_scored = all(d.score is not None for d in fit.dimensions if d.scored_by == "copilot")
    if (
        all(k.requirement_id in by_id for k in relevant)
        and not any(m.status == "unclear" for m in matches)
        and copilot_scored
        and unverified == 0
        and not warnings
    ):
        return "high"
    return "medium"


def _prompt_version(env: StepEnv) -> str:
    return f"{env.prompts['memo'].filename[:-3]}+{env.prompts['memo_reason'].filename[:-3]}"


def _result(memo: Memo, env: StepEnv) -> MemoResult:
    return MemoResult(
        memo=memo,
        prompt_version=_prompt_version(env),
        model=env.model,
        fit_score=memo.fit.total,
        fit_score_min=memo.fit.provisional_min,
        fit_score_max=memo.fit.provisional_max,
        citations_total=len(memo.citations),
        citations_verified=sum(1 for c in memo.citations if c.verified is True),
    )


def notice_only_memo(inputs: MemoInputs, env: StepEnv) -> MemoResult:
    """PD4: the documents are missing. No model call; the summary is the redacted notice text."""
    draft = draft_fallback(inputs, [], env)
    copilot = [d.model_copy(update={"rationale": NOTICE_ONLY_RATIONALE}) for d in draft.fit]
    checked = recommend(
        knockouts=[],
        matches=[],
        dimensions=[*copilot, *human_dimensions(inputs.human)],
        documents_missing=True,
        pages=page_lookup(inputs.docs),
        redactor=env.redactor,
    )
    reason = fallback_reason(checked.result)
    limitations = ["documents_not_accessible"]
    limitations += [f"filter_unknown:{rule}" for rule in inputs.filter_unknown]
    closing = inputs.closing
    if closing is None:
        limitations.append("deadline_unknown")
    elif not closing.has_time:
        limitations.append("deadline_date_only")
    memo = Memo(
        tender_id=inputs.tender_id,
        language="en",
        tender=inputs.facts,
        summary=draft.summary,
        lots=[],
        target_lots=[],
        framework=None,
        deadlines=MemoDeadlines(
            submission_deadline=closing.moment if closing else None, questions_deadline=None
        ),
        fit=checked.fit,
        knockout_table=[],
        award_basis=None,
        price_quality_tradeoff=None,
        award_table=[],
        risks=[],
        questions_for_qa=[],
        recommendation=checked.result.recommendation,
        recommendation_reason=reason.recommendation_reason,
        recommendation_reason_codes=list(checked.result.reasons),
        reasons=reason.reasons,
        conditions=[],
        confidence="low",
        reflects_qa_document_ids=[],
        documents_reviewed=_reviewed(inputs),
        citations=[],
        limitations=limitations,
    )
    return _result(memo, env)


def rescore(
    result: MemoResult, inputs: MemoInputs, human: HumanScores, *, env: StepEnv
) -> MemoResult:
    """New human scores: recompute the fit and the recommendation; the caller stores the version.

    Callers pass the inputs the memo was built from. The stored copilot dimensions are kept.
    The reason call runs again only when the
    recommendation or its codes changed. Human scores and rationales are never sent.
    """
    memo = result.memo
    missing = "documents_not_accessible" in memo.limitations
    extraction = inputs.extraction
    if not missing and extraction is None:
        raise ValueError("rescore needs the extraction the memo was built from")
    copilot = [d for d in memo.fit.dimensions if d.scored_by == "copilot"]
    checked = recommend(
        knockouts=[] if missing or extraction is None else extraction.knockout_criteria,
        matches=[] if missing or inputs.matching is None else inputs.matching.matches,
        dimensions=[*copilot, *human_dimensions(human)],
        documents_missing=missing,
        pages=page_lookup(inputs.docs),
        redactor=env.redactor,
    )
    codes = list(checked.result.reasons)
    update: dict[str, Any] = {"fit": checked.fit}
    stored: dict[str, Any] = {}
    limitations = list(memo.limitations)
    if checked.result.recommendation != memo.recommendation or codes != (
        memo.recommendation_reason_codes
    ):
        try:
            reason = call_reason(
                checked.result,
                reason_blocks(memo.knockout_table, checked.fit, memo.award_table, memo.risks),
                env,
            )
            limitations = [x for x in limitations if x != "reason_not_written"]
        except Exception:  # noqa: BLE001 - any failure gives the fixed sentence
            reason = fallback_reason(checked.result)
            if "reason_not_written" not in limitations:
                limitations.append("reason_not_written")
        stored = {
            "prompt_version": result.prompt_version.split("+")[0]
            + "+"
            + env.prompts["memo_reason"].filename[:-3],
            "model": env.model,
        }
        update |= {
            "recommendation": checked.result.recommendation,
            "recommendation_reason": reason.recommendation_reason,
            "recommendation_reason_codes": codes,
            "reasons": reason.reasons,
            "conditions": reason.conditions
            if checked.result.recommendation == "bid_conditional"
            else [],
            "limitations": limitations,
        }
    new_memo = memo.model_copy(update=update)
    return replace(
        result,
        memo=new_memo,
        **stored,
        fit_score=new_memo.fit.total,
        fit_score_min=new_memo.fit.provisional_min,
        fit_score_max=new_memo.fit.provisional_max,
    )


def _deadlines(inputs: MemoInputs, extraction: ExtractionOutput) -> MemoDeadlines:
    dates = extraction.key_dates
    return MemoDeadlines(
        submission_deadline=inputs.closing.moment if inputs.closing else None,
        questions_deadline=dates.questions_deadline,
        qa_publications=dates.qa_publications,
        site_visit=dates.site_visit,
        presentation=dates.presentation,
        award_expected=dates.award_expected,
        standstill_end=dates.standstill_end,
        tender_validity=dates.tender_validity,
        contract_start=dates.contract_start,
    )


def _reviewed(inputs: MemoInputs) -> list[ReviewedDocument]:
    tags = document_tags(inputs.docs)
    return [
        ReviewedDocument(
            document_id=d.document_id,
            tag=tags[d.document_id],
            filename=d.filename,
            doc_type=d.doc_type,  # type: ignore[arg-type]
            published_at=date.fromisoformat(d.published_at) if d.published_at else None,
            page_kind=d.page_kind,  # type: ignore[arg-type]
        )
        for d in tagged_documents(inputs.docs)
    ]


def build_memo(inputs: MemoInputs, *, kb: KbSource, env: StepEnv) -> MemoResult:
    if documents_missing(inputs.docs) or inputs.extraction is None:
        return notice_only_memo(inputs, env)
    pages = page_lookup(inputs.docs)
    extraction = verify_citations(inputs.extraction, pages, env.redactor)
    matching = verify_citations(inputs.matching, pages, env.redactor) if inputs.matching else None
    rows = knockout_rows(extraction, matching)
    award = flatten_award(extraction.award_criteria)
    prefetch = prefetch_kb(kb)
    allowed = allowed_citations(extraction, rows, matching)
    # Citations the memo input holds, whether or not they passed: for the final restriction.
    known = allowed | {_key(c) for c in _citations([extraction, rows, matching])}

    limitations_late: list[str] = []
    try:
        draft = check_draft(
            call_draft(draft_blocks(inputs, extraction, rows, award, prefetch), env),
            allowed=allowed,
            award=award,
            lots=extraction.lots,
            rows=rows,
            prefetch=prefetch,
        )
    except ProviderError:
        raise
    except GatewayError:
        draft = draft_fallback(inputs, award, env)
        limitations_late.append("draft_not_written")

    checked = recommend(
        knockouts=extraction.knockout_criteria,
        matches=matching.matches if matching else [],
        dimensions=[*draft.fit, *human_dimensions(inputs.human)],
        documents_missing=False,
        pages=pages,
        redactor=env.redactor,
    )
    final_rows = knockout_rows(
        extraction.model_copy(update={"knockout_criteria": list(checked.knockouts)}),
        MatchingOutput(matches=list(checked.matches), award_notes=[]),
    )
    try:
        reason = call_reason(
            checked.result,
            reason_blocks(final_rows, checked.fit, draft.award_rows, draft.risks),
            env,
        )
    except Exception:  # noqa: BLE001 - any failure gives the fixed sentence (ARCHITECTURE 5.4)
        reason = fallback_reason(checked.result)
        limitations_late.append("reason_not_written")
    conditions = reason.conditions if checked.result.recommendation == "bid_conditional" else []

    qa_ids = {d.document_id for d in inputs.docs.documents if d.doc_type == "qa"}
    memo = Memo(
        tender_id=inputs.tender_id,
        language="en",
        tender=inputs.facts,
        summary=draft.summary,
        lots=extraction.lots,
        target_lots=draft.target_lots,
        framework=extraction.framework,
        deadlines=_deadlines(inputs, extraction),
        fit=checked.fit,
        knockout_table=final_rows,
        award_basis=extraction.award_basis,
        price_quality_tradeoff=draft.price_quality_tradeoff,
        award_table=draft.award_rows,
        risks=draft.risks,
        questions_for_qa=draft.questions,
        recommendation=checked.result.recommendation,
        recommendation_reason=reason.recommendation_reason,
        recommendation_reason_codes=list(checked.result.reasons),
        reasons=reason.reasons,
        conditions=conditions,
        confidence="low",
        reflects_qa_document_ids=[i for i in extraction.documents_read if i in qa_ids],
        documents_reviewed=_reviewed(inputs),
        citations=[],
        limitations=[],
    )
    memo = finalise_citations(memo, allowed=known, pages=pages, redactor=env.redactor)

    limitations = [f"filter_unknown:{rule}" for rule in inputs.filter_unknown]
    closing = inputs.closing
    if closing is None:
        limitations.append("deadline_unknown")
    else:
        if not closing.has_time:
            limitations.append("deadline_date_only")
        submitted = extraction.key_dates.submission_deadline
        if submitted is not None and deadline_differs(submitted.value, closing):
            limitations.append("deadline_differs_from_documents")
    limitations += [
        f"extraction_warning:{w}" for w in extraction.warnings if w.startswith(KEY_DOC_WARNINGS)
    ]
    commitments = sum(knockout_basis(c) == "commitment" for c in extraction.knockout_criteria)
    if commitments:
        limitations.append(f"commitments_not_matched:{commitments}")
    if any(c.verified is not True for c in memo.citations):
        limitations.append("citations_unverified")
    if prefetch.dropped > 0:
        limitations.append("kb_cut")
    limitations += limitations_late
    confidence = memo_confidence(
        documents_missing=False,
        knockouts=checked.knockouts,
        matches=checked.matches,
        fit=memo.fit,
        citations=memo.citations,
        warnings=extraction.warnings,
    )
    memo = memo.model_copy(update={"limitations": limitations, "confidence": confidence})
    return _result(memo, env)
