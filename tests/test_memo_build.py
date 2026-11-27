"""Recommendation, reason call and assembly into `Memo` (P9). Fakes only; synthetic documents."""

from __future__ import annotations

import json
import re
from datetime import datetime
from decimal import Decimal
from inspect import getsource
from pathlib import Path

import pytest

from ingest.parsing import AMSTERDAM, Closing
from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.providers.base import ProviderError
from llm.redact import Redactor
from pipeline.env import StepEnv
from pipeline.memo import FIT_WEIGHTS, compute_fit, decide_recommendation
from pipeline.memo_build import (
    KEY_DOC_WARNINGS,
    REASON_SENTENCES,
    MemoResult,
    build_memo,
    deadline_differs,
    fallback_reason,
    human_dimensions,
    memo_confidence,
    reason_blocks,
)
from pipeline.memo_input import HumanScores, MemoInputs, tender_facts
from pipeline.prompt_specs import prompt_refs
from pipeline.schemas import (
    Citation,
    ExtractionOutput,
    FitDimension,
    KnockoutCriterion,
    MatchingOutput,
    Memo,
    RequirementMatch,
)
from rag.kb import load_kb
from tests.fakes import CONTEXT, FakeProvider, http_error, reply
from tests.test_kb import doc, write
from tests.test_pipeline_inputs import Doc, Docs
from tests.test_schemas import award, extraction, fit_draft, knockout, match

PAGE = (
    "Algemeen. Uiterlijk 15 december 2026 om 12:00 uur dient u in. De inschrijver beschikt over "
    "een geldig ISO 27001 certificaat. Aansprakelijkheid is beperkt tot twee miljoen euro per "
    "gebeurtenis. Kwaliteit telt voor zestig procent mee. Het project omvat de bouw van een "
    "dataplatform voor de gemeente. Contact: Kanariepiet Jansen, inkoop@kanariestad.example."
)
Q_KO = "De inschrijver beschikt over een geldig ISO 27001 certificaat."
Q_DL = "Uiterlijk 15 december 2026 om 12:00 uur dient u in."
Q_LIAB = "Aansprakelijkheid is beperkt tot twee miljoen euro per gebeurtenis."
Q_SCOPE = "Het project omvat de bouw van een dataplatform voor de gemeente."
Q_AWARD = "Kwaliteit telt voor zestig procent mee."
Q_OWN = "bouw van een dataplatform"  # on the page, but in no memo input citation
COPILOT = ("scope_match", "references", "capacity_timing", "contract_risk")
CLOSING = Closing(moment=datetime(2026, 12, 15, 12, 0, tzinfo=AMSTERDAM), has_time=True)


def cite(quote: str, **extra) -> dict:
    return {"document_id": 1, "page": 1, "quote": quote, **extra}


DRAFT = {
    "summary": "A municipality buys a data platform.",
    "target_lots": [],
    "fit": [fit_draft(n, citation=cite(Q_SCOPE)) for n in COPILOT],
    "price_quality_tradeoff": None,
    "award_positions": [],
    "risks": [],
    "questions_for_qa": [],
}
REASON = {"recommendation_reason": "KO-01 is met.", "reasons": ["KO-01: met."], "conditions": []}


def kb_for(tmp_path: Path):
    folder = tmp_path / "kb"
    folder.mkdir(exist_ok=True)
    write(folder, "ref-a.md", doc("ref-a", "reference", body="Dataplatform voor een waterschap."))
    return load_kb(folder)


def make_env(*script, redactor=None):
    provider = FakeProvider(*script)
    log = MemoryCallLog()
    gateway = Gateway({"anthropic": provider}, log, sleep=lambda _s: None)
    env = StepEnv(
        gateway=gateway,
        model="claude-sonnet-5-5",
        prompts=prompt_refs(),
        context=CONTEXT,
        redactor=redactor or Redactor(),
    )
    return env, provider, log


def memo_case(
    *,
    knockouts=None,
    matches=None,
    warnings=(),
    closing=CLOSING,
    submission="2026-12-15T12:00:00",
    human=None,
    title="Dataplatform",
    description="Een dataplatform.",
    filter_unknown=(),
):
    knockouts = knockouts if knockouts is not None else [knockout(citation=cite(Q_KO))]
    if matches is None:
        matches = [match(requirement_id="KO-01", tender_citation=cite(Q_KO))]
    ext = ExtractionOutput.model_validate(
        extraction(
            key_dates={
                "submission_deadline": {"value": submission, "citation": cite(Q_DL)},
                "questions_deadline": None,
            },
            lots=[
                {
                    "lot_identifier": "LOT-0001",
                    "title": "Platform",
                    "summary": "s",
                    "estimated_value_eur": None,
                    "ceiling_value_eur": None,
                    "value_includes_vat": None,
                    "duration_months": None,
                    "extension_months": None,
                    "citations": [cite(Q_SCOPE)],
                }
            ],
            contract_risks=[{"text": "Liability capped.", "citation": cite(Q_LIAB)}],
            award_criteria=[award(name="Kwaliteit", citation=cite(Q_AWARD), subcriteria=[])],
            knockout_criteria=knockouts,
            documents_read=[1],
            warnings=list(warnings),
        )
    )
    return MemoInputs(
        tender_id=42,
        facts=tender_facts(
            buyer_name="Gemeente Voorbeeldstad",
            title=title,
            tenderned_id="9001",
            main_nature="services",
            procedure_type="open",
            cpv_codes=["72000000"],
            documents_access="tenderned",
            published_at=None,
            tenderned_detail={"nationaalOfEuropeesCode": "EU"},
        ),
        notice_title=title,
        notice_description=description,
        buyer_type="gemeente",
        estimated_value_eur=Decimal("650000"),
        closing=closing,
        filter_unknown=tuple(filter_unknown),
        docs=Docs(documents=(Doc(1, "guideline", text=PAGE),)),
        extraction=ext,
        matching=MatchingOutput.model_validate({"matches": matches, "award_notes": []})
        if matches
        else None,
        human=human,
    )


def run(tmp_path, inputs, *script, redactor=None) -> tuple[MemoResult, FakeProvider, MemoryCallLog]:
    env, provider, log = make_env(*script, redactor=redactor)
    return build_memo(inputs, kb=kb_for(tmp_path), env=env), provider, log


def test_happy_path_two_calls_and_the_official_deadline(tmp_path):
    inputs = memo_case(submission="2026-12-20T12:00:00")
    result, provider, log = run(tmp_path, inputs, reply(DRAFT), reply(REASON))
    assert [(r.stage, r.prompt_name) for r in log.records] == [
        ("memo", "memo"),
        ("memo", "memo_reason"),
    ]
    memo = result.memo
    assert Memo.model_validate(memo.model_dump(mode="json")) == memo
    assert memo.language == "en" and memo.deadlines.submission_deadline == CLOSING.moment
    assert "deadline_differs_from_documents" in memo.limitations
    assert memo.recommendation == "needs_review"
    assert memo.recommendation_reason_codes == ["awaiting_human_scores"]
    assert result.prompt_version == "memo_v2+memo_reason_v2"
    assert (result.fit_score, result.fit_score_min, result.fit_score_max) == (None, 56, 88)
    assert memo.documents_reviewed[0].tag == "LEIDRAAD"
    assert all(c.verified for c in memo.citations)
    assert memo.confidence == "medium" or memo.confidence == "high"


def test_a_matching_deadline_adds_no_limitation(tmp_path):
    result, _, _ = run(tmp_path, memo_case(), reply(DRAFT), reply(REASON))
    assert not [x for x in result.memo.limitations if x.startswith("deadline")]


def test_unknown_and_date_only_closing(tmp_path):
    result, _, _ = run(tmp_path, memo_case(closing=None), reply(DRAFT), reply(REASON))
    assert result.memo.deadlines.submission_deadline is None
    assert "deadline_unknown" in result.memo.limitations
    date_only = Closing(moment=datetime(2026, 12, 15, tzinfo=AMSTERDAM), has_time=False)
    result, _, _ = run(tmp_path, memo_case(closing=date_only), reply(DRAFT), reply(REASON))
    assert "deadline_date_only" in result.memo.limitations
    assert "deadline_differs_from_documents" not in result.memo.limitations


def test_filter_unknown_codes_come_first(tmp_path):
    inputs = memo_case(closing=None, filter_unknown=("value", "cpv"))
    result, _, _ = run(tmp_path, inputs, reply(DRAFT), reply(REASON))
    assert result.memo.limitations[:3] == [
        "filter_unknown:value",
        "filter_unknown:cpv",
        "deadline_unknown",
    ]


NOT_MET = match(
    requirement_id="KO-01",
    status="not_met",
    gap="No certificate.",
    company_evidence=[],
    mitigation="none",
    tender_citation=cite(Q_KO),
)


def test_the_decided_value_goes_in_as_a_variable_and_the_model_cannot_change_it(tmp_path):
    saying_bid = {**REASON, "recommendation_reason": "We should bid."}
    result, provider, _ = run(
        tmp_path, memo_case(matches=[NOT_MET]), reply(DRAFT), reply(saying_bid)
    )
    assert "Recommendation: `no_bid`" in provider.requests[1].system
    assert "knockout_not_met" in provider.requests[1].system
    assert result.memo.recommendation == "no_bid"
    assert result.memo.recommendation_reason == "We should bid."
    assert result.memo.conditions == []


@pytest.mark.parametrize(
    "failure",
    [[reply("x"), reply("y")], [http_error(400)]],
    ids=["schema_twice", "provider_error"],
)
def test_a_failed_reason_call_gives_the_fixed_sentence(tmp_path, failure):
    result, _, _ = run(tmp_path, memo_case(matches=[NOT_MET]), reply(DRAFT), *failure)
    memo = result.memo
    assert memo.recommendation == "no_bid"
    assert memo.recommendation_reason == REASON_SENTENCES["knockout_not_met"]
    assert "reason_not_written" in memo.limitations


def test_a_failed_draft_call_gives_a_memo_without_a_draft(tmp_path):
    result, _, _ = run(tmp_path, memo_case(), reply("x"), reply("y"), reply(REASON))
    memo = result.memo
    assert "draft_not_written" in memo.limitations and "reason_not_written" not in memo.limitations
    copilot = [d for d in memo.fit.dimensions if d.scored_by == "copilot"]
    assert len(copilot) == 4 and all(d.score is None for d in copilot)
    assert memo.recommendation == "needs_review"
    assert set(memo.recommendation_reason_codes) & {"awaiting_human_scores", "fit_score_incomplete"}
    assert memo.summary.startswith("Dataplatform")


def test_a_provider_error_in_the_draft_call_is_raised(tmp_path):
    with pytest.raises(ProviderError):
        run(tmp_path, memo_case(), http_error(400))


def test_a_citation_the_model_wrote_itself_is_unverified_even_with_its_own_flag(tmp_path):
    own = {
        "risk_id": "R-01",
        "text": "Own risk.",
        "category": "other",
        "likelihood": "low",
        "impact": "low",
        "mitigation": "accept",
        "citation": cite(Q_OWN, verified=True),
    }
    result, _, _ = run(tmp_path, memo_case(), reply({**DRAFT, "risks": [own]}), reply(REASON))
    memo = result.memo
    assert memo.risks[0].citation.verified is False
    assert "citations_unverified" in memo.limitations
    triples = [(c.document_id, c.page, c.quote) for c in memo.citations]
    assert len(triples) == len(set(triples))  # the scope quote is in lots and fit: once
    assert result.citations_total == len(memo.citations)
    assert result.citations_verified == sum(1 for c in memo.citations if c.verified)
    assert result.citations_verified == result.citations_total - 1


def _risk(quote: str, *, verified: bool) -> dict:
    return {
        "risk_id": "R-01",
        "text": "Own risk.",
        "category": "other",
        "likelihood": "low",
        "impact": "low",
        "mitigation": "accept",
        "citation": cite(quote, verified=verified),
    }


def test_a_risk_citation_copying_an_allowed_triple_ends_verified(tmp_path):
    draft = {**DRAFT, "risks": [_risk(Q_LIAB, verified=False)]}
    result, _, _ = run(tmp_path, memo_case(), reply(draft), reply(REASON))
    assert result.memo.risks[0].citation.verified is True
    assert "citations_unverified" not in result.memo.limitations


def test_a_model_set_verified_flag_on_a_quote_not_on_the_page_ends_false(tmp_path):
    draft = {**DRAFT, "risks": [_risk("This sentence is not on the page.", verified=True)]}
    result, _, _ = run(tmp_path, memo_case(), reply(draft), reply(REASON))
    assert result.memo.risks[0].citation.verified is False
    assert "citations_unverified" in result.memo.limitations


def test_a_lot_specific_knockout_needs_review(tmp_path):
    criteria = [knockout(citation=cite(Q_KO), applies_to_lots=["LOT-0001"])]
    result, _, _ = run(
        tmp_path, memo_case(knockouts=criteria, matches=[NOT_MET]), reply(DRAFT), reply(REASON)
    )
    assert result.memo.recommendation == "needs_review"
    assert "lot_specific_knockout" in result.memo.recommendation_reason_codes


def test_formal_only_knockouts_need_review_and_are_actions(tmp_path):
    criteria = [knockout(citation=cite(Q_KO), kind="formal")]
    result, _, _ = run(
        tmp_path, memo_case(knockouts=criteria, matches=[]), reply(DRAFT), reply(REASON)
    )
    memo = result.memo
    assert (memo.recommendation, memo.recommendation_reason_codes) == (
        "needs_review",
        ["no_knockouts_found"],
    )
    assert [r.status for r in memo.knockout_table] == ["action_required"]
    assert memo.confidence == "low"


def test_all_three_human_scores_give_a_total_and_a_band(tmp_path):
    human = HumanScores(4, 4, 4, {"win_probability": "Zoe Secret rationale"})
    result, provider, _ = run(tmp_path, memo_case(human=human), reply(DRAFT), reply(REASON))
    assert result.fit_score == 80 and result.memo.recommendation == "bid"
    assert result.memo.recommendation_reason_codes == ["fit_bid"]
    assert "Secret rationale" not in provider.sent_text()


def test_the_contact_canary_never_reaches_the_model(tmp_path):
    inputs = memo_case(
        title="Dataplatform Kanariepiet Jansen",
        description="Vragen aan Kanariepiet Jansen, inkoop@kanariestad.example.",
    )
    _, provider, _ = run(
        tmp_path, inputs, reply(DRAFT), reply(REASON), redactor=Redactor(["Kanariepiet Jansen"])
    )
    sent = provider.sent_text()
    assert "Dataplatform" in sent
    assert "Kanariepiet" not in sent and "inkoop@kanariestad" not in sent


def test_a_token_budget_warning_is_a_limitation_and_confidence_low(tmp_path):
    inputs = memo_case(warnings=["token_budget_reached:9003,9002", "other_note"])
    human = HumanScores(4, 4, 4)
    result, _, _ = run(
        tmp_path,
        memo_case(warnings=["token_budget_reached:9003,9002"], human=human),
        reply(DRAFT),
        reply(REASON),
    )
    memo = result.memo
    assert "extraction_warning:token_budget_reached:9003,9002" in memo.limitations
    assert memo.confidence == "low"
    assert memo.recommendation == "bid"  # from the rules, not forced
    result, _, _ = run(tmp_path, inputs, reply(DRAFT), reply(REASON))
    assert not [x for x in result.memo.limitations if "other_note" in x]


# --- units ----------------------------------------------------------------------


def test_reason_sentences_cover_every_code_of_the_rules():
    source = getsource(decide_recommendation)
    codes = set(re.findall(r'"([a-z]+(?:_[a-z0-9]+)+)"', source))
    codes -= {"needs_review", "bid_conditional", "no_bid", "not_met"}
    codes |= {"fit_bid", "fit_bid_conditional", "fit_no_bid"}
    assert codes and not codes - set(REASON_SENTENCES)
    assert all(len(text) <= 600 for text in REASON_SENTENCES.values())


def test_fallback_reason_uses_the_first_three_sentences():
    from pipeline.memo import RecommendationResult

    result = RecommendationResult("needs_review", ("knockout_unclear", "fit_score_incomplete"))
    reason = fallback_reason(result)
    assert reason.recommendation_reason == REASON_SENTENCES["knockout_unclear"]
    assert (
        reason.reasons == [REASON_SENTENCES[c] for c in result.reasons] and reason.conditions == []
    )


def test_human_dimensions():
    assert human_dimensions(None) == []
    dims = human_dimensions(HumanScores(win_probability=3, rationale={"commercial": "ok"}))
    assert [(d.name, d.scored_by, d.score) for d in dims] == [
        ("win_probability", "human", 3),
        ("commercial", "human", None),
        ("strategic_value", "human", None),
    ]
    assert dims[1].rationale == "ok" and dims[0].weight_pct == FIT_WEIGHTS["win_probability"][0]


@pytest.mark.parametrize(
    ("extracted", "has_time", "expected"),
    [
        (datetime(2026, 12, 16, 12), True, True),
        (datetime(2026, 12, 15, 12, 30), True, False),
        (datetime(2026, 12, 15, 14, 0), True, True),
        (datetime(2026, 12, 15, 0, 0), True, False),
        (datetime(2026, 12, 15, 14, 0), False, False),
        (datetime(2026, 12, 15, 11, 0, tzinfo=AMSTERDAM), True, False),
    ],
)
def test_deadline_differs(extracted, has_time, expected):
    closing = Closing(moment=datetime(2026, 12, 15, 12, tzinfo=AMSTERDAM), has_time=has_time)
    assert deadline_differs(extracted, closing) is expected


def test_reason_blocks_send_no_human_dimension(tmp_path):
    rationale = "Human rationale must stay out."
    dims = [
        FitDimension(
            name=n, weight_pct=FIT_WEIGHTS[n][0], scored_by="human", score=4, rationale=rationale
        )
        for n in ("win_probability", "commercial", "strategic_value")
    ]
    blocks = reason_blocks([], compute_fit(dims), [], [])
    fit = json.loads(blocks[1].text)
    assert [d["name"] for d in fit["dimensions"]] == list(COPILOT)
    text = blocks[1].text
    assert "human" not in text and rationale not in text and "total" in fit


def test_human_scores_never_reach_the_reason_request(tmp_path):
    rationale = "Zoe Secret rationale"
    human = HumanScores(4, 4, 4, {"win_probability": rationale})
    _, provider, _ = run(tmp_path, memo_case(human=human), reply(DRAFT), reply(REASON))
    user = "\n".join(m.text for m in provider.requests[1].messages)
    for word in ("win_probability", "commercial", "strategic_value", '"scored_by"'):
        assert word not in user
    assert rationale not in provider.sent_text()


def test_reason_blocks_have_no_citations_or_rationale(tmp_path):
    result, _, _ = run(
        tmp_path,
        memo_case(),
        reply({**DRAFT, "risks": [_risk(Q_LIAB, verified=True)]}),
        reply(REASON),
    )
    memo = result.memo
    assert memo.knockout_table[0].tender_citation and memo.risks[0].citation
    assert memo.award_table[0].citation
    rationale = "Rationale text that must stay out."
    dims = [
        d.model_copy(update={"score": 4, "rationale": rationale, "kb_evidence": []})
        for d in memo.fit.dimensions
    ]
    fit = compute_fit(
        d.model_copy(update={"kb_evidence": [{"kb_id": 1, "doc_slug": "a", "quote": "kbq"}]})
        for d in dims
        if d.scored_by == "copilot"
    )
    blocks = reason_blocks(memo.knockout_table, fit, memo.award_table, memo.risks)
    assert [b.label for b in blocks] == ["knockout_table", "fit", "award_table", "risks"]
    text = "".join(b.text for b in blocks)
    assert "KO-01" in text and "Own risk." in text and "Kwaliteit" in text
    quotes = [c.quote for c in memo.citations] + ["kbq"]
    assert not any(q in text for q in quotes)
    assert "quote" not in text and "citation" not in text and rationale not in text


# --- confidence -------------------------------------------------------------------


def ko(i=1, *, verified=True, kind="suitability") -> KnockoutCriterion:
    return KnockoutCriterion(
        **knockout(requirement_id=f"KO-{i:02d}", kind=kind, citation=cite(Q_KO, verified=verified))
    )


def mt(i=1, *, verified=True, status="met") -> RequirementMatch:
    kw = {"company_evidence": []} if status != "met" else {}
    if status == "unclear":
        kw["unclear_reason"] = "vague_requirement"
    return RequirementMatch(
        **match(
            requirement_id=f"KO-{i:02d}",
            status=status,
            gap="x" if status == "not_met" else None,
            tender_citation=cite(Q_KO, verified=verified),
            **kw,
        )
    )


def scored_fit(*, scored=4) -> object:
    dims = [
        FitDimension(
            name=n,
            weight_pct=FIT_WEIGHTS[n][0],
            scored_by="copilot",
            score=4 if i < scored else None,
            rationale="r" if i < scored else None,
            kb_evidence=[{"kb_id": 1, "doc_slug": "a", "quote": "q"}] if i < scored else [],
        )
        for i, n in enumerate(COPILOT)
    ]
    return compute_fit(dims)


def cites(verified: int, unverified: int) -> list[Citation]:
    return [
        Citation(document_id=1, page=1, quote=f"quote number {i:03d}", verified=i < verified)
        for i in range(verified + unverified)
    ]


def conf(**overrides):
    base = dict(
        documents_missing=False,
        knockouts=[ko()],
        matches=[mt()],
        fit=scored_fit(),
        citations=cites(5, 0),
        warnings=[],
    )
    return memo_confidence(**{**base, **overrides})


def test_confidence_high_and_medium():
    assert conf() == "high"
    assert conf(fit=scored_fit(scored=3)) == "medium"
    assert conf(matches=[mt(status="unclear")]) == "medium"
    assert conf(warnings=["scanned_pages"]) == "medium"
    assert conf(knockouts=[ko(), ko(2)], matches=[mt()]) == "medium"  # a knock-out without match


@pytest.mark.parametrize(
    "overrides",
    [
        {"documents_missing": True},
        {"knockouts": [ko(kind="formal")], "matches": []},
        {"knockouts": [ko(verified=False)]},
        {"matches": [mt(verified=False)]},
        {"citations": cites(3, 1)},
        {"warnings": ["map_failed:1:1-2"]},
        {"warnings": ["no_guideline"]},
        {"warnings": ["key_document_unreadable:7"]},
        {"warnings": ["token_budget_reached:9003,9002"]},
    ],
)
def test_confidence_low_triggers(overrides):
    assert conf(**overrides) == "low"


def test_the_unverified_share_boundary():
    assert conf(citations=cites(4, 1)) == "medium"  # 1 of 5 is below 25 percent
    assert conf(citations=cites(3, 1)) == "low"  # 1 of 4 is exactly 25 percent
    assert conf(citations=[]) == "high"


def test_key_doc_warning_prefixes_match_ids_after_the_name():
    assert "token_budget_reached:9003,9002".startswith(KEY_DOC_WARNINGS)
    assert not "scanned_pages".startswith(KEY_DOC_WARNINGS)


def test_commitments_are_action_rows_and_counted_in_a_limitation(tmp_path):
    commitment = knockout(
        requirement_id="KO-02",
        citation=cite(Q_KO),
        kind="minimum_requirement",
        category="other",
        proof=None,
    )
    criteria = [knockout(citation=cite(Q_KO)), commitment]
    result, provider, _ = run(
        tmp_path,
        memo_case(
            knockouts=criteria, matches=[match(requirement_id="KO-01", tender_citation=cite(Q_KO))]
        ),
        reply(DRAFT),
        reply(REASON),
    )
    memo = result.memo
    assert [(r.requirement_id, r.basis, r.status) for r in memo.knockout_table] == [
        ("KO-01", "evidence", "met"),
        ("KO-02", "commitment", "action_required"),
    ]
    assert "commitments_not_matched:1" in memo.limitations
    assert "knockout_unmatched" not in memo.recommendation_reason_codes
    user = "\n".join(m.text for m in provider.requests[1].messages)
    assert '"requirement_id": "KO-01"' in user
    assert '"basis": "evidence"' in user and '"basis": "commitment"' in user


def test_no_commitments_means_no_limitation(tmp_path):
    result, _, _ = run(tmp_path, memo_case(), reply(DRAFT), reply(REASON))
    assert not any(x.startswith("commitments_not_matched") for x in result.memo.limitations)
