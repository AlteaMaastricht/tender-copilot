"""Requirement matching: batches of evidence knock-outs; a limit or failure becomes unclear."""

from __future__ import annotations

import pytest

from agent.fakes import FakeBackend
from llm.prompts import PromptRef
from llm.providers.base import ToolCall, Usage
from llm.redact import Redactor
from pipeline.env import StepEnv
from pipeline.match import (
    MATCH_BATCH_SIZE,
    match_all,
    match_batch,
    match_requirement,
    needs_matching,
)
from pipeline.memo import compute_fit, decide_recommendation
from pipeline.schemas import ExtractionOutput, KnockoutCriterion, RequirementMatch, knockout_basis
from tests.fakes import CONTEXT, SONNET, FakeProvider, http_error, make_gateway, reply
from tests.test_schemas import citation, extraction, knockout, match

SEARCH = ToolCall("c1", "search_tender_docs", {"tender_id": 42, "query": "ISO 27001"})
BAD = ToolCall("bad", "get_tender", {})
BIG = Usage(input_tokens=80_000, output_tokens=100)
NO_EVIDENCE = reply({"matches": [match(requirement_id="KO-07", status="met", company_evidence=[])]})
CRITERION = KnockoutCriterion(
    **knockout(requirement_id="KO-07", citation=citation(page=14, verified=True))
)
# The fake prompts folder has a match_v1 that names the tender ID; the real v2 does the same.
PROMPT = PromptRef("match", "v1")
COMMITMENT = {"kind": "minimum_requirement", "category": "other", "proof": None}
FORMAL = {"kind": "formal"}


def batch_reply(*matches):
    return reply({"matches": list(matches)})


def tools(*calls, usage=None):
    return reply("", tool_calls=calls, usage=usage)


def run(tmp_path, *script) -> tuple[RequirementMatch, FakeProvider]:
    provider = FakeProvider(*script)
    gateway, _ = make_gateway(tmp_path, provider)
    result = match_requirement(
        CRITERION,
        gateway=gateway,
        backend=FakeBackend(),
        model=SONNET,
        redactor=Redactor(),
        context=CONTEXT,
        prompt=PROMPT,
    )
    return result, provider


def run_batch(tmp_path, criteria, *script):
    provider = FakeProvider(*script)
    gateway, _ = make_gateway(tmp_path, provider)
    results = match_batch(
        criteria,
        gateway=gateway,
        backend=FakeBackend(),
        model=SONNET,
        redactor=Redactor(),
        context=CONTEXT,
        prompt=PROMPT,
    )
    return results, provider


def criteria(*ids):
    return [KnockoutCriterion(**knockout(requirement_id=i)) for i in ids]


def test_a_final_answer_is_returned_for_the_criterion(tmp_path):
    result, provider = run(tmp_path, tools(SEARCH), batch_reply(match(requirement_id="KO-07")))
    assert result.status == "met" and result.requirement_id == "KO-07"
    # The criteria are sent as untrusted data, not as an instruction.
    opening = provider.requests[0].messages[0].text
    assert 'label="requirements"' in opening and "KO-07" in opening
    assert "KO-07" not in provider.requests[0].system
    # The tender ID is the run's own, set by code, so it is a trusted variable.
    assert "of tender 42." in provider.requests[0].system and "tender 42" not in opening


@pytest.mark.parametrize(("fields", "word"), [(FORMAL, "formal"), (COMMITMENT, "commitment")])
def test_a_formal_or_commitment_requirement_is_never_sent_to_the_model(tmp_path, fields, word):
    other = KnockoutCriterion(**knockout(requirement_id="KO-08", **fields))
    provider = FakeProvider()
    gateway, log = make_gateway(tmp_path, provider)
    assert knockout_basis(other) == word
    assert not needs_matching(other) and needs_matching(CRITERION)
    with pytest.raises(ValueError, match=word):
        match_requirement(
            other,
            gateway=gateway,
            backend=FakeBackend(),
            model=SONNET,
            redactor=Redactor(),
            context=CONTEXT,
            prompt=PROMPT,
        )
    assert provider.requests == [] and log.records == []


def test_a_batch_has_at_most_five_requirements(tmp_path):
    assert MATCH_BATCH_SIZE == 5
    with pytest.raises(ValueError, match="at most 5"):
        run_batch(tmp_path, criteria(*[f"KO-{i:02d}" for i in range(1, 7)]))


STOPPED = {
    "step_limit": ([tools(SEARCH)] * 8, "step_limit", "8 steps"),
    "token_budget": ([tools(SEARCH, usage=BIG)] * 2, "token_budget", "150000 tokens"),
    "tool_errors": ([tools(BAD, BAD, BAD)], "loop_failed", "tool errors"),
    "refusal": ([reply("{", stop="refusal")], "loop_failed", "model call failed"),
    "truncated": ([reply("{", stop="max_tokens")], "loop_failed", "model call failed"),
    "provider_error": ([http_error(400)], "loop_failed", "model call failed"),
    "invalid_twice": ([reply("x"), reply("y")], "loop_failed", "model call failed"),
}


@pytest.mark.parametrize(("script", "reason", "cause"), STOPPED.values(), ids=STOPPED.keys())
def test_a_stopped_run_gives_an_unclear_match_built_in_code(tmp_path, script, reason, cause):
    result, _ = run(tmp_path, *script)
    assert isinstance(result, RequirementMatch)
    assert (result.status, result.unclear_reason) == ("unclear", reason)
    assert result.requirement_id == "KO-07"
    assert result.company_evidence == [] and result.mitigation == "none"
    assert result.tender_citation == CRITERION.citation  # the criterion's own citation
    assert result.gap.startswith("Not assessed") and cause in result.gap
    # A valid RequirementMatch: it passes its own validators again.
    assert RequirementMatch.model_validate(result.model_dump()) == result


@pytest.mark.parametrize(("script", "reason", "cause"), STOPPED.values(), ids=STOPPED.keys())
def test_a_stopped_run_makes_the_tender_needs_review(tmp_path, script, reason, cause):
    result, _ = run(tmp_path, *script)
    decision = decide_recommendation(
        knockouts=[CRITERION],
        matches=[result],
        fit=compute_fit([]),
        documents_missing=False,
    )
    assert decision.recommendation == "needs_review"
    assert "knockout_unclear" in decision.reasons


@pytest.mark.parametrize(("script", "reason", "cause"), STOPPED.values(), ids=STOPPED.keys())
def test_a_loop_without_an_answer_makes_every_item_of_the_batch_unclear(
    tmp_path, script, reason, cause
):
    results, _ = run_batch(tmp_path, criteria("KO-01", "KO-02", "KO-03"), *script)
    assert [r.requirement_id for r in results] == ["KO-01", "KO-02", "KO-03"]
    for result in results:
        assert (result.status, result.unclear_reason) == ("unclear", reason)
        assert cause in result.gap


def test_the_single_item_path_still_gives_no_evidence_found(tmp_path):
    result, provider = run(tmp_path, NO_EVIDENCE, NO_EVIDENCE)
    assert (result.status, result.unclear_reason) == ("unclear", "no_evidence_found")
    assert "without evidence, twice" in result.gap and len(provider.requests) == 2


def _bad(requirement_id):
    return match(requirement_id=requirement_id, status="met", company_evidence=[])


def test_only_the_item_met_without_evidence_twice_is_no_evidence_found(tmp_path):
    answer = batch_reply(
        match(requirement_id="KO-01", reasoning="one"),
        _bad("KO-02"),
        match(
            requirement_id="KO-03",
            status="unclear",
            unclear_reason="vague_requirement",
            gap="vague",
        ),
    )
    results, provider = run_batch(tmp_path, criteria("KO-01", "KO-02", "KO-03"), answer, answer)
    assert len(provider.requests) == 2  # one correction message, as before
    first, second, third = results
    assert (first.status, first.reasoning) == ("met", "one")
    assert (second.status, second.unclear_reason) == ("unclear", "no_evidence_found")
    assert "without evidence, twice" in second.gap
    assert (third.status, third.unclear_reason) == ("unclear", "vague_requirement")


def test_a_batch_where_every_item_is_met_without_evidence_is_all_no_evidence_found(tmp_path):
    answer = batch_reply(_bad("KO-01"), _bad("KO-02"))
    results, _ = run_batch(tmp_path, criteria("KO-01", "KO-02"), answer, answer)
    assert [(r.status, r.unclear_reason) for r in results] == [("unclear", "no_evidence_found")] * 2


def test_a_missing_id_in_a_rejected_answer_is_loop_failed_and_valid_items_stay(tmp_path):
    answer = batch_reply(match(requirement_id="KO-01"), _bad("KO-02"))
    results, _ = run_batch(tmp_path, criteria("KO-01", "KO-02", "KO-03"), answer, answer)
    assert [(r.status, r.unclear_reason) for r in results] == [
        ("met", None),
        ("unclear", "no_evidence_found"),
        ("unclear", "loop_failed"),
    ]
    assert "left it out" in results[2].gap


def _invalid(requirement_id):
    return match(requirement_id=requirement_id, status="not_met", gap=None)


def test_each_kind_of_bad_item_in_a_rejected_answer_gets_its_own_result(tmp_path):
    answer = batch_reply(match(requirement_id="KO-01"), _bad("KO-02"), _invalid("KO-03"))
    results, _ = run_batch(tmp_path, criteria("KO-01", "KO-02", "KO-03"), answer, answer)
    assert [(r.status, r.unclear_reason) for r in results] == [
        ("met", None),
        ("unclear", "no_evidence_found"),
        ("unclear", "loop_failed"),
    ]
    assert "the answer for it was invalid" in results[2].gap


def test_a_rejected_answer_without_a_met_without_evidence_item_is_all_loop_failed(tmp_path):
    answer = batch_reply(match(requirement_id="KO-01"), _invalid("KO-02"))
    results, _ = run_batch(tmp_path, criteria("KO-01", "KO-02"), answer, answer)
    assert [(r.status, r.unclear_reason) for r in results] == [("unclear", "loop_failed")] * 2


def test_a_bad_repeat_of_an_id_does_not_drop_the_valid_answers(tmp_path):
    answer = batch_reply(
        match(requirement_id="KO-01", reasoning="first"),
        _bad("KO-01"),
        match(requirement_id="KO-02"),
    )
    results, _ = run_batch(tmp_path, criteria("KO-01", "KO-02"), answer, answer)
    assert [(r.status, r.reasoning == "first") for r in results[:1]] == [("met", True)]
    assert results[1].status == "met"


def test_a_second_answer_that_cannot_be_read_keeps_the_whole_batch_rule(tmp_path):
    results, _ = run_batch(
        tmp_path,
        criteria("KO-01", "KO-02"),
        batch_reply(_bad("KO-01"), _bad("KO-02")),
        reply("not json"),
    )
    assert [(r.status, r.unclear_reason) for r in results] == [("unclear", "loop_failed")] * 2


def test_a_missing_id_is_unclear_loop_failed(tmp_path):
    results, _ = run_batch(
        tmp_path,
        criteria("KO-01", "KO-02"),
        batch_reply(match(requirement_id="KO-01", reasoning="one")),
    )
    first, second = results
    assert (first.status, first.reasoning) == ("met", "one")
    assert (second.requirement_id, second.status, second.unclear_reason) == (
        "KO-02",
        "unclear",
        "loop_failed",
    )
    assert "the batch answer left it out" in second.gap


def test_an_id_that_is_not_in_the_batch_is_dropped(tmp_path):
    results, _ = run_batch(
        tmp_path,
        criteria("KO-01"),
        batch_reply(match(requirement_id="KO-99"), match(requirement_id="KO-01")),
    )
    assert [r.requirement_id for r in results] == ["KO-01"] and results[0].status == "met"


def test_the_first_answer_for_a_duplicate_is_kept(tmp_path):
    results, _ = run_batch(
        tmp_path,
        criteria("KO-01"),
        batch_reply(
            match(requirement_id="KO-01", reasoning="first"),
            match(requirement_id="KO-01", status="unclear", unclear_reason="vague_requirement"),
        ),
    )
    assert [(r.status, r.reasoning) for r in results] == [("met", "first")]


def run_all(tmp_path, *script, kinds=None, **fields):
    provider = FakeProvider(*script)
    gateway, log = make_gateway(tmp_path, provider)
    env = StepEnv(
        gateway=gateway,
        model=SONNET,
        prompts={"match": PROMPT},
        context=CONTEXT,
        redactor=fields.pop("redactor", Redactor()),
    )
    kinds = kinds or [{}, FORMAL, {"kind": "suitability"}]
    items = [
        knockout(requirement_id=f"KO-{i + 1:02d}", **{**fields, **kind})
        for i, kind in enumerate(kinds)
    ]
    backend = FakeBackend()
    out = match_all(
        ExtractionOutput.model_validate(extraction(knockout_criteria=items)),
        backend=backend,
        env=env,
    )
    return out, provider, backend, log


def test_match_all_skips_formal_and_commitments_keeps_order_and_has_no_award_notes(tmp_path):
    out, provider, backend, _ = run_all(
        tmp_path,
        tools(SEARCH),
        batch_reply(
            match(requirement_id="KO-04", reasoning="second"),
            match(requirement_id="KO-01", reasoning="first"),
        ),
        kinds=[{}, FORMAL, COMMITMENT, {"kind": "suitability"}],
    )
    # One loop of two model calls, one tool call; the formal and commitment rows are not sent.
    assert len(provider.requests) == 2 and len(backend.calls) == 1
    sent = provider.requests[0].messages[0].text
    assert '"KO-01"' in sent and '"KO-04"' in sent
    assert '"KO-02"' not in sent and '"KO-03"' not in sent
    assert [m.requirement_id for m in out.matches] == ["KO-01", "KO-04"]
    assert [m.reasoning for m in out.matches] == ["first", "second"]
    assert out.award_notes == []


def test_match_all_runs_loops_of_5_5_and_2_for_12_evidence_3_commitment_2_formal(tmp_path):
    # Evidence, commitment and formal rows are mixed; ids follow the extraction order.
    pattern = ["e", "e", "c", "e", "e", "f", "e", "e", "e", "c", "e", "e", "f", "e", "c", "e", "e"]
    assert (pattern.count("e"), pattern.count("c"), pattern.count("f")) == (12, 3, 2)
    fields = {"e": {}, "c": COMMITMENT, "f": FORMAL}
    kinds = [fields[x] for x in pattern]
    ids = [f"KO-{i + 1:02d}" for i in range(len(pattern))]
    evidence = [i for i, x in zip(ids, pattern, strict=True) if x == "e"]
    batches = [evidence[0:5], evidence[5:10], evidence[10:12]]
    out, provider, _, _ = run_all(
        tmp_path,
        *[batch_reply(*[match(requirement_id=i) for i in reversed(group)]) for group in batches],
        kinds=kinds,
    )
    assert len(provider.requests) == 3
    for request, group in zip(provider.requests, batches, strict=True):
        text = request.messages[0].text
        assert [i for i in ids if f'"{i}"' in text] == group  # exactly the batch
    assert [m.requirement_id for m in out.matches] == evidence  # extraction order


def test_match_all_one_loop_at_the_step_limit_is_unclear(tmp_path):
    out, _, backend, _ = run_all(
        tmp_path,
        *[tools(SEARCH)] * 8,
        batch_reply(match(requirement_id="KO-06")),
        kinds=[{} for _ in range(6)],
    )
    assert len(backend.calls) == 8
    *first_five, last = out.matches
    assert [m.requirement_id for m in first_five] == [f"KO-0{i}" for i in range(1, 6)]
    assert all(m.status == "unclear" and m.unclear_reason == "step_limit" for m in first_five)
    assert (last.requirement_id, last.status) == ("KO-06", "met")


def test_match_all_redacts_with_the_env_redactor_and_shares_one_run_id(tmp_path):
    _, provider, _, log = run_all(
        tmp_path,
        batch_reply(match(requirement_id="KO-01"), match(requirement_id="KO-03")),
        redactor=Redactor(["Kanariepiet Jansen"]),
        text="Contact Kanariepiet Jansen, inkoop@kanariestad.example",
    )
    sent = provider.sent_text()
    assert "Contact" in sent  # the criterion text was sent, with the canaries removed
    assert "Kanariepiet Jansen" not in sent and "inkoop@kanariestad.example" not in sent
    assert log.records and {r.run_id for r in log.records} == {CONTEXT.run_id}
