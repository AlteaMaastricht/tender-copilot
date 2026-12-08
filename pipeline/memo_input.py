"""What the memo draft call sees (plan P7): data blocks built from checked results.

No contact data, no `tenderned_detail` and no human scores reach a block. Tender facts come from
the notice and the TenderNed detail fields that code reads one by one.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from evals.snapshot import Snapshot, TenderDocs, as_of_date, deadline_truth, load_tender
from ingest.parsing import AMSTERDAM, Closing, start_of_day
from ingest.ted import TedNotice
from llm.prompts import UntrustedText
from pipeline.filter import apply_hard_filter
from pipeline.inputs import DocsView, document_tags, tagged_documents
from pipeline.kb_prefetch import Prefetch
from pipeline.match import needs_matching
from pipeline.schemas import (
    AwardCriterion,
    ExtractionOutput,
    KnockoutRow,
    MatchingOutput,
    RequirementMatch,
    TenderFacts,
    knockout_basis,
)

if TYPE_CHECKING:
    from app.paths import Paths

# (confirm) the URL form in a browser.
TENDERNED_URL = "https://www.tenderned.nl/aankondigingen/overzicht/{id}"
# (confirm) the code values of `nationaalOfEuropeesCode`; the fixtures show "EU".
_EU, _NATIONAL = "EU", "NAT"


@dataclass(frozen=True, slots=True)
class HumanScores:
    """From `memo_human_inputs`. Never sent to a model."""

    win_probability: int | None = None
    commercial: int | None = None
    strategic_value: int | None = None
    rationale: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MemoInputs:
    tender_id: int
    facts: TenderFacts
    notice_title: str | None
    notice_description: str | None
    buyer_type: str | None
    estimated_value_eur: Decimal | None
    closing: Closing | None  # TenderNed sluitingsDatum, already placeholder-checked
    filter_unknown: tuple[str, ...]  # hard-filter rules with outcome unknown
    docs: DocsView
    extraction: ExtractionOutput | None  # None: documents missing
    matching: MatchingOutput | None
    human: HumanScores | None = None


@dataclass(frozen=True, slots=True)
class AwardItem:
    criterion_id: str  # AC-01 ...
    parent: str | None
    criterion: AwardCriterion  # with subcriteria emptied


def tenderned_url(tenderned_id: str | None) -> str | None:
    return TENDERNED_URL.format(id=tenderned_id) if tenderned_id else None


def eu_procedure(detail: Mapping[str, Any] | None) -> bool | None:
    """`nationaalOfEuropeesCode` as a string or `{"code": ..., "omschrijving": ...}`."""
    if not detail:
        return None
    value = detail.get("nationaalOfEuropeesCode")
    code = value.get("code") if isinstance(value, Mapping) else value
    if code == _EU:
        return True
    if code == _NATIONAL:
        return False
    return None


def tender_facts(
    *,
    buyer_name: str | None,
    title: str | None,
    tenderned_id: str | None,
    main_nature: str | None,
    procedure_type: str | None,
    cpv_codes: Sequence[str],
    documents_access: str,
    published_at: datetime | None,
    tenderned_detail: Mapping[str, Any] | None,
) -> TenderFacts:
    return TenderFacts(
        buyer_name=buyer_name or "",
        title=title or "",
        tenderned_id=tenderned_id,
        tenderned_url=tenderned_url(tenderned_id),
        main_nature=main_nature,
        procedure_type=procedure_type,
        eu_procedure=eu_procedure(tenderned_detail),
        cpv_codes=list(cpv_codes),
        documents_access=documents_access,  # type: ignore[arg-type]
        published_at=published_at,
    )


def tender_facts_from_notice(
    notice: TedNotice, detail: Mapping[str, Any] | None, documents_access: str
) -> TenderFacts:
    publicatie_id = detail.get("publicatieId") if detail else None
    day = notice.publication_date or notice.issue_date  # as pipeline/filter.py does
    published = datetime.combine(day, time.min, tzinfo=AMSTERDAM) if day else None
    return tender_facts(
        buyer_name=notice.buyer_name,
        title=notice.title,
        tenderned_id=str(publicatie_id) if publicatie_id is not None else None,
        main_nature=notice.main_nature,
        procedure_type=notice.procedure_type,
        cpv_codes=notice.cpv_codes,
        documents_access=documents_access,
        published_at=published,
        tenderned_detail=detail,
    )


def flatten_award(criteria: Sequence[AwardCriterion]) -> list[AwardItem]:
    """Depth first; every criterion and subcriterion gets the next `AC-NN`."""
    items: list[AwardItem] = []

    def walk(level: Sequence[AwardCriterion], parent: str | None) -> None:
        for criterion in level:
            criterion_id = f"AC-{len(items) + 1:02d}"
            items.append(
                AwardItem(criterion_id, parent, criterion.model_copy(update={"subcriteria": []}))
            )
            walk(criterion.subcriteria, criterion_id)

    walk(criteria, None)
    return items


def _row(criterion: Any, match: RequirementMatch | None) -> KnockoutRow:
    common = {
        "requirement_id": criterion.requirement_id,
        "requirement": criterion.text,
        "kind": criterion.kind,
        "basis": knockout_basis(criterion),
        "proof": criterion.proof,
        "proof_when": criterion.proof_when,
        "disproportionate": criterion.disproportionate,
        "tender_citation": criterion.citation,
    }
    if not needs_matching(criterion):
        return KnockoutRow(
            **common, status="action_required", evidence=[], gap=None, mitigation="none"
        )
    if match is None:
        return KnockoutRow(
            **common,
            status="unclear",
            evidence=[],
            gap="Not assessed: no match result.",
            mitigation="none",
        )
    return KnockoutRow(
        **common,
        status=match.status,
        evidence=match.company_evidence,
        gap=match.gap,
        mitigation=match.mitigation,
    )


def knockout_rows(
    extraction: ExtractionOutput, matching: MatchingOutput | None
) -> list[KnockoutRow]:
    by_id = {m.requirement_id: m for m in matching.matches} if matching else {}
    return [_row(c, by_id.get(c.requirement_id)) for c in extraction.knockout_criteria]


def _number(value: Decimal | None) -> int | float | None:
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def draft_blocks(
    inputs: MemoInputs,
    extraction: ExtractionOutput,
    rows: Sequence[KnockoutRow],
    award: Sequence[AwardItem],
    prefetch: Prefetch,
) -> list[UntrustedText]:
    """The four blocks `memo_v2` names, in order."""
    tags = document_tags(inputs.docs)
    closing = inputs.closing
    facts = {
        "title": inputs.notice_title or inputs.facts.title,
        "buyer_name": inputs.facts.buyer_name,
        "buyer_type": inputs.buyer_type,
        "procedure_type": inputs.facts.procedure_type,
        "main_nature": inputs.facts.main_nature,
        "estimated_value_eur": _number(inputs.estimated_value_eur),
        "deadline_at": closing.moment.astimezone(AMSTERDAM).isoformat() if closing else None,
        "deadline_has_time": closing.has_time if closing else None,
        "cpv_codes": inputs.facts.cpv_codes,
        "documents": [
            {"document_id": d.document_id, "tag": tags.get(d.document_id), "doc_type": d.doc_type}
            for d in tagged_documents(inputs.docs)
        ],
    }
    key_dates = extraction.key_dates.model_dump(mode="json")
    key_dates.pop("submission_deadline", None)  # a memo never shows it
    extracted = {
        "lots": [
            {
                **lot.model_dump(mode="json"),
                "estimated_value_eur": _number(lot.estimated_value_eur),
                "ceiling_value_eur": _number(lot.ceiling_value_eur),
            }
            for lot in extraction.lots
        ],
        "framework": extraction.framework,
        "key_dates": key_dates,
        "award_basis": extraction.award_basis,
        "award_criteria": [
            {
                "criterion_id": item.criterion_id,
                "parent": item.parent,
                **item.criterion.model_dump(
                    mode="json", include={"name", "kind", "weight_pct", "max_points"}
                ),
                "scoring_method": item.criterion.scoring_method,
                "description": item.criterion.description,
                "citation": item.criterion.citation.model_dump(mode="json"),
            }
            for item in award
        ],
        "contract_risks": [r.model_dump(mode="json") for r in extraction.contract_risks],
    }
    reasons = (
        {m.requirement_id: m.unclear_reason for m in inputs.matching.matches}
        if (inputs.matching)
        else {}
    )
    knockouts = []
    for row in rows:
        entry = row.model_dump(mode="json")
        if reasons.get(row.requirement_id):
            entry["unclear_reason"] = reasons[row.requirement_id]
        knockouts.append(entry)
    return [
        UntrustedText("tender_facts", _json(facts)),
        UntrustedText("extraction", _json(extracted)),
        UntrustedText("knockouts", _json(knockouts)),
        prefetch.block,
    ]


def memo_inputs_for(
    notice: TedNotice,
    sluitingsdatum: str | None,
    detail: Mapping[str, Any] | None,
    docs: TenderDocs,
    extraction: ExtractionOutput | None,
    matching: MatchingOutput | None,
    human: HumanScores | None = None,
) -> MemoInputs:
    """The memo inputs of one tender; the eval adapter and the UI build them the same way."""
    moment, has_time = deadline_truth(sluitingsdatum, notice.publication_date or notice.issue_date)
    filtered = apply_hard_filter(
        notice,
        sluitingsdatum=sluitingsdatum,
        tenderned_matched=detail is not None,
        now=start_of_day(as_of_date(notice)),
    )
    return MemoInputs(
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
        human=human,
    )


def _saved(path: Path, model: Any) -> Any:
    """A saved step output, or None when the file does not exist."""
    if not path.is_file():
        return None
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def memo_inputs_from_files(paths: Paths, tender_id: int, human: HumanScores | None) -> MemoInputs:
    """Rebuild the memo inputs from `extraction.json`, `matching.json` and the snapshot folder."""
    snapshot = Snapshot(
        root=paths.SNAPSHOT,
        version="",
        sha256="",
        frozen_at=None,
        kb_version=None,
        tender_ids=(tender_id,),
    )
    tender = load_tender(snapshot, tender_id)
    folder = paths.EVAL_MEMOS / str(tender_id)
    return memo_inputs_for(
        tender.notice,
        tender.sluitingsdatum,
        tender.tenderned,
        tender.docs,
        _saved(folder / "extraction.json", ExtractionOutput),
        _saved(folder / "matching.json", MatchingOutput),
        human,
    )
