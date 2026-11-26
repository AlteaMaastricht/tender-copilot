"""Notice-only memo and re-scoring (P10). Fakes only; no model call unless a test scripts one."""

from __future__ import annotations

from dataclasses import replace

import pytest

from llm.redact import Redactor
from pipeline.memo_build import (
    NOTICE_ONLY_RATIONALE,
    REASON_SENTENCES,
    build_memo,
    notice_only_memo,
    rescore,
)
from pipeline.memo_input import HumanScores
from tests.fakes import reply
from tests.test_memo_build import (
    CLOSING,
    DRAFT,
    REASON,
    kb_for,
    make_env,
    memo_case,
    run,
)
from tests.test_pipeline_inputs import Doc, Docs

CANARY = "Kanariepiet Jansen"


def missing_case(**kwargs):
    inputs = memo_case(**kwargs)
    return replace(
        inputs, docs=Docs(documents=(Doc(1, "guideline", text=""),)), extraction=None, matching=None
    )


def test_notice_only_makes_no_model_call_and_needs_review():
    env, provider, log = make_env()  # an empty script raises when called
    result = notice_only_memo(missing_case(), env)
    memo = result.memo
    assert provider.requests == [] and log.records == []
    assert memo.recommendation == "needs_review"
    assert memo.recommendation_reason_codes == ["documents_missing"]
    assert memo.recommendation_reason == REASON_SENTENCES["documents_missing"]
    assert memo.confidence == "low" and memo.language == "en"
    assert memo.limitations == ["documents_not_accessible"]
    assert memo.lots == [] and memo.knockout_table == [] and memo.award_table == []
    assert memo.framework is None and memo.award_basis is None and memo.citations == []
    assert all(d.score is None for d in memo.fit.dimensions)
    assert memo.deadlines.submission_deadline == CLOSING.moment
    assert result.prompt_version == "memo_v1+memo_reason_v1"
    assert result.fit_score is None and result.citations_total == 0


def test_build_memo_routes_missing_documents_to_the_notice_only_memo(tmp_path):
    env, provider, _ = make_env()
    inputs = missing_case()
    assert build_memo(inputs, kb=kb_for(tmp_path), env=env).memo.limitations[0] == (
        "documents_not_accessible"
    )
    no_extraction = replace(memo_case(), extraction=None)
    assert build_memo(no_extraction, kb=kb_for(tmp_path), env=env).memo.recommendation == (
        "needs_review"
    )
    assert provider.requests == []


def test_notice_only_limitations_and_documents_reviewed():
    env, _, _ = make_env()
    memo = notice_only_memo(missing_case(closing=None, filter_unknown=("value",)), env).memo
    assert memo.limitations == [
        "documents_not_accessible",
        "filter_unknown:value",
        "deadline_unknown",
    ]
    assert memo.deadlines.submission_deadline is None
    assert [d.document_id for d in memo.documents_reviewed] == [1]
    empty = replace(missing_case(), docs=Docs(documents=()))
    assert notice_only_memo(empty, env).memo.documents_reviewed == []


def test_notice_only_summary_is_the_redacted_notice():
    inputs = missing_case(
        title=f"Dataplatform {CANARY}", description=f"Vragen aan {CANARY}, inkoop@x.example."
    )
    env, _, _ = make_env(redactor=Redactor([CANARY]))
    summary = notice_only_memo(inputs, env).memo.summary
    assert summary.startswith("Dataplatform") and CANARY not in summary


# --- rescore ------------------------------------------------------------------------


def built(tmp_path, *script, **kwargs):
    inputs = memo_case(**kwargs)
    result, _, _ = run(tmp_path, inputs, *script)
    return inputs, result


def test_rescore_with_the_same_recommendation_makes_no_model_call(tmp_path):
    inputs, result = built(tmp_path, reply(DRAFT), reply(REASON))
    result = replace(result, prompt_version="memo_v1+memo_reason_v0")
    assert result.memo.recommendation == "needs_review"
    env, provider, _ = make_env()
    env = replace(env, model="claude-haiku-5-5")  # a different model: it must not be recorded
    # One human score is still missing: awaiting_human_scores stays.
    new = rescore(result, inputs, HumanScores(win_probability=3), env=env)
    assert provider.requests == []
    assert new.prompt_version == "memo_v1+memo_reason_v0" and new.model == result.model
    assert new.memo.recommendation == "needs_review"
    assert new.memo.recommendation_reason == result.memo.recommendation_reason
    assert new.memo.knockout_table == result.memo.knockout_table
    human = {d.name: d.score for d in new.memo.fit.dimensions if d.scored_by == "human"}
    assert human["win_probability"] == 3 and (new.fit_score_min, new.fit_score_max) != (
        result.fit_score_min,
        result.fit_score_max,
    )
    assert result.memo.fit.total is None  # the stored result is not changed


def test_rescore_with_a_changed_band_calls_the_reason_step_once(tmp_path):
    inputs, result = built(tmp_path, reply(DRAFT), reply(REASON))
    result = replace(result, prompt_version="memo_v1+memo_reason_v0")
    env, provider, log = make_env(reply({**REASON, "recommendation_reason": "Fit is high."}))
    env = replace(env, model="claude-haiku-5-5")
    human = HumanScores(4, 4, 4, {"win_probability": "Zoe Secret rationale"})
    new = rescore(result, inputs, human, env=env)
    assert new.memo.recommendation == "bid"
    assert new.memo.recommendation_reason_codes == ["fit_bid"]
    assert new.memo.recommendation_reason == "Fit is high."
    assert new.fit_score == 80
    assert [(r.stage, r.prompt_name) for r in log.records] == [("memo", "memo_reason")]
    assert "Recommendation: `bid`" in provider.requests[0].system
    sent = provider.sent_text()
    assert "Secret rationale" not in sent and "Zoe" not in sent
    user = "\n".join(m.text for m in provider.requests[0].messages)
    for word in ("win_probability", "commercial", "strategic_value", '"scored_by"'):
        assert word not in user
    assert new.prompt_version == "memo_v1+memo_reason_v1"
    assert new.model == "claude-haiku-5-5" and new.model != result.model


def test_rescore_reason_failure_gives_the_fixed_sentence(tmp_path):
    inputs, result = built(tmp_path, reply(DRAFT), reply(REASON))
    env, _, _ = make_env(reply("x"), reply("y"))
    new = rescore(result, inputs, HumanScores(1, 1, 1), env=env)
    assert new.memo.recommendation == "bid_conditional"
    assert new.memo.recommendation_reason == REASON_SENTENCES["fit_bid_conditional"]
    assert "reason_not_written" in new.memo.limitations


def test_rescore_keeps_a_notice_only_memo_needs_review():
    env, provider, _ = make_env()
    inputs = missing_case()
    result = notice_only_memo(inputs, env)
    new = rescore(result, inputs, HumanScores(5, 5, 5), env=env)
    assert provider.requests == []
    assert new.memo.recommendation == "needs_review"
    assert new.memo.recommendation_reason_codes == ["documents_missing"]


def test_notice_only_shows_human_scores_and_its_own_rationale():
    env, provider, _ = make_env()
    inputs = replace(missing_case(), human=HumanScores(4, 4, 4))
    memo = notice_only_memo(inputs, env).memo
    human = [d for d in memo.fit.dimensions if d.scored_by == "human"]
    assert [d.score for d in human] == [4, 4, 4]
    assert (memo.recommendation, memo.recommendation_reason_codes) == (
        "needs_review",
        ["documents_missing"],
    )
    copilot = [d for d in memo.fit.dimensions if d.scored_by == "copilot"]
    assert copilot and all(d.rationale == NOTICE_ONLY_RATIONALE for d in copilot)
    assert provider.requests == []


def test_rescore_of_a_notice_only_memo_ignores_a_later_extraction():
    env, provider, _ = make_env()
    result = notice_only_memo(missing_case(), env)
    new = rescore(result, memo_case(), HumanScores(5, 5, 5), env=env)
    assert provider.requests == []
    assert new.memo.recommendation == "needs_review"
    assert new.memo.recommendation_reason_codes == ["documents_missing"]
    assert new.memo.knockout_table == []


def test_rescore_of_a_full_memo_without_extraction_raises(tmp_path):
    inputs, result = built(tmp_path, reply(DRAFT), reply(REASON))
    env, _, _ = make_env()
    with pytest.raises(ValueError):
        rescore(result, replace(inputs, extraction=None), HumanScores(4, 4, 4), env=env)
