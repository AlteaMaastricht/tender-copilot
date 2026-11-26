"""Memo input (P7): facts, award numbering, knock-out rows and the four draft blocks."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal

import pytest

from agent.tools import contact_keys
from evals.snapshot import load_tender, open_snapshot
from ingest.parsing import AMSTERDAM, Closing
from llm.prompts import UntrustedText
from pipeline.kb_prefetch import Prefetch
from pipeline.memo_input import (
    HumanScores,
    MemoInputs,
    draft_blocks,
    eu_procedure,
    flatten_award,
    knockout_rows,
    tender_facts_from_notice,
    tenderned_url,
)
from pipeline.schemas import ExtractionOutput, KnockoutRow, MatchingOutput
from tests.test_pipeline_inputs import SNAPSHOT
from tests.test_schemas import award, extraction, knockout, match


def tree():
    return ExtractionOutput.model_validate(
        extraction(
            award_criteria=[
                award(
                    name="Kwaliteit",
                    subcriteria=[
                        award(name="Plan van aanpak", subcriteria=[]),
                        award(name="Team", subcriteria=[]),
                    ],
                ),
                award(name="Prijs", kind="price", subcriteria=[]),
            ]
        )
    )


def test_flatten_award_numbers_depth_first_with_parents():
    items = flatten_award(tree().award_criteria)
    assert [i.criterion_id for i in items] == ["AC-01", "AC-02", "AC-03", "AC-04"]
    assert [i.criterion.name for i in items] == ["Kwaliteit", "Plan van aanpak", "Team", "Prijs"]
    assert [i.parent for i in items] == [None, "AC-01", "AC-01", None]
    assert all(i.criterion.subcriteria == [] for i in items)


def rows_for(criteria, matches):
    ext = ExtractionOutput.model_validate(extraction(knockout_criteria=criteria))
    matching = MatchingOutput.model_validate({"matches": matches, "award_notes": []})
    return knockout_rows(ext, matching), ext


def test_knockout_rows_cover_met_not_met_unclear_formal_and_unmatched():
    rows, _ = rows_for(
        [
            knockout(requirement_id="KO-01"),
            knockout(requirement_id="KO-02"),
            knockout(requirement_id="KO-03"),
            knockout(requirement_id="KO-04", kind="formal"),
            knockout(requirement_id="KO-05"),
        ],
        [
            match(requirement_id="KO-01"),
            match(
                requirement_id="KO-02",
                status="not_met",
                gap="No certificate.",
                company_evidence=[],
                mitigation="subcontractor",
            ),
            match(
                requirement_id="KO-03",
                status="unclear",
                unclear_reason="vague_requirement",
                company_evidence=[],
                gap="Undefined.",
            ),
        ],
    )
    assert [r.requirement_id for r in rows] == [f"KO-0{i}" for i in range(1, 6)]
    assert [r.status for r in rows] == ["met", "not_met", "unclear", "action_required", "unclear"]
    assert (
        rows[0].evidence
        and rows[1].gap == "No certificate."
        and rows[1].mitigation == "subcontractor"
    )
    formal = rows[3]
    assert KnockoutRow.model_validate(formal.model_dump()) == formal
    assert formal.evidence == [] and formal.gap is None and formal.mitigation == "none"
    assert rows[4].gap == "Not assessed: no match result." and rows[4].evidence == []
    assert rows[0].requirement == knockout()["text"] and rows[0].proof_when == "on_request"


def test_knockout_rows_without_any_matching():
    ext = ExtractionOutput.model_validate(extraction())
    assert [r.status for r in knockout_rows(ext, None)] == ["unclear"]


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ({"nationaalOfEuropeesCode": "EU"}, True),
        ({"nationaalOfEuropeesCode": {"code": "EU", "omschrijving": "Europees"}}, True),
        ({"nationaalOfEuropeesCode": "NAT"}, False),
        (None, None),
        ({"nationaalOfEuropeesCode": "XYZ"}, None),
        ({}, None),
    ],
)
def test_eu_procedure(detail, expected):
    assert eu_procedure(detail) is expected


def test_tenderned_url():
    assert tenderned_url("9001") == "https://www.tenderned.nl/aankondigingen/overzicht/9001"
    assert tenderned_url(None) is None


def snapshot_tender():
    return load_tender(open_snapshot(SNAPSHOT), 9001)


def test_tender_facts_from_notice_on_fixture_9001():
    tender = snapshot_tender()
    facts = tender_facts_from_notice(tender.notice, tender.tenderned, "tenderned")
    assert facts.buyer_name == tender.notice.buyer_name and facts.title == tender.notice.title
    assert facts.tenderned_id == "9001"
    day = tender.notice.publication_date or tender.notice.issue_date
    assert day is not None and facts.published_at == datetime(
        day.year, day.month, day.day, tzinfo=AMSTERDAM
    )
    assert facts.tenderned_url == tenderned_url("9001")
    assert facts.eu_procedure is True and facts.documents_access == "tenderned"
    assert "tenderned_detail" not in facts.model_dump()
    bare = tender_facts_from_notice(tender.notice, None, "none")
    assert bare.tenderned_id is None and bare.tenderned_url is None and bare.eu_procedure is None


def test_published_at_falls_back_to_the_issue_date_at_midnight_amsterdam():
    from dataclasses import replace

    tender = snapshot_tender()
    notice = replace(tender.notice, publication_date=None)
    facts = tender_facts_from_notice(notice, tender.tenderned, "tenderned")
    assert facts.published_at == datetime(2026, 3, 1, tzinfo=AMSTERDAM)
    none = replace(notice, issue_date=None)
    assert tender_facts_from_notice(none, None, "none").published_at is None


def make_inputs(*, closing, matching=None, human=None):
    tender = snapshot_tender()
    ext = ExtractionOutput.model_validate(
        extraction(
            knockout_criteria=[knockout(), knockout(requirement_id="KO-02", kind="formal")],
            key_dates={
                "submission_deadline": {
                    "value": "2026-12-15T12:00:00",
                    "citation": {"document_id": 1, "page": 1, "quote": "Uiterlijk 15 december"},
                },
                "questions_deadline": None,
            },
        )
    )
    inputs = MemoInputs(
        tender_id=9001,
        facts=tender_facts_from_notice(tender.notice, tender.tenderned, "tenderned"),
        notice_title=tender.notice.title,
        notice_description=tender.notice.description,
        buyer_type="ra",
        estimated_value_eur=Decimal("650000"),
        closing=closing,
        filter_unknown=(),
        docs=tender.docs,
        extraction=ext,
        matching=matching,
        human=human,
    )
    return inputs, ext


def blocks_for(closing, human=None):
    matching = MatchingOutput.model_validate(
        {
            "matches": [
                match(
                    requirement_id="KO-01",
                    status="unclear",
                    unclear_reason="vague_requirement",
                    company_evidence=[],
                    gap="Undefined.",
                )
            ],
            "award_notes": [],
        }
    )
    inputs, ext = make_inputs(closing=closing, matching=matching, human=human)
    rows = knockout_rows(ext, matching)
    prefetch = Prefetch(
        UntrustedText("company_kb", json.dumps({"passages": [], "facts": {}})), (), 0
    )
    return draft_blocks(inputs, ext, rows, flatten_award(ext.award_criteria), prefetch)


def test_draft_blocks_labels_content_and_privacy():
    closing = Closing(moment=datetime(2026, 4, 20, 12, 0, tzinfo=AMSTERDAM), has_time=True)
    human = HumanScores(win_probability=4, commercial=3, rationale={"owner": "Zoë Voorbeeld"})
    blocks = blocks_for(closing, human)
    assert [b.label for b in blocks] == ["tender_facts", "extraction", "knockouts", "company_kb"]
    parsed = {b.label: json.loads(b.text) for b in blocks}
    for value in parsed.values():
        assert contact_keys(value) == []
    facts = parsed["tender_facts"]
    assert facts["deadline_at"] == "2026-04-20T12:00:00+02:00" and facts["deadline_has_time"]
    assert facts["estimated_value_eur"] == 650000 and facts["buyer_type"] == "ra"
    assert facts["documents"][0] == {"document_id": 1, "tag": "LEIDRAAD", "doc_type": "guideline"}
    assert "tenderned_detail" not in facts and "sluitingsDatum" not in json.dumps(facts)
    ext = parsed["extraction"]
    assert "submission_deadline" not in ext["key_dates"] and "2026-12-15" not in blocks[1].text
    assert ext["award_criteria"][0]["criterion_id"] == "AC-01"
    assert ext["award_criteria"][0]["citation"]["quote"]
    knockouts = parsed["knockouts"]
    assert knockouts[0]["unclear_reason"] == "vague_requirement"
    assert knockouts[1]["status"] == "action_required" and "unclear_reason" not in knockouts[1]
    everything = " ".join(b.text for b in blocks)
    assert "Zoë Voorbeeld" not in everything and "win_probability" not in everything


def test_deadline_is_null_when_unknown():
    facts = json.loads(blocks_for(None)[0].text)
    assert facts["deadline_at"] is None and facts["deadline_has_time"] is None


def test_lot_values_are_numbers_like_the_tender_facts():
    inputs, ext = make_inputs(closing=None)
    prefetch = Prefetch(UntrustedText("company_kb", "{}"), (), 0)
    blocks = draft_blocks(inputs, ext, [], flatten_award(ext.award_criteria), prefetch)
    lot = json.loads(blocks[1].text)["lots"][0]
    assert lot["estimated_value_eur"] == 750000.5 and lot["ceiling_value_eur"] is None
