"""Requirement matching: one agent loop per batch of evidence knock-outs (ARCHITECTURE.md 2.5).

Only knock-outs with basis "evidence" are matched (`knockout_basis`, decision M1). Commitments
and formal knock-outs are actions in the bid and are never sent. Up to `MATCH_BATCH_SIZE`
requirements share one loop, in extraction order.

Code keys the answers by requirement ID. An answer for an ID that is not in the batch is
dropped, the first answer for a duplicate is kept, and a requirement without an answer becomes
`unclear`. When the loop stops without an answer (a limit, tool errors, a failed model call),
every requirement of the batch is built here in code as `unclear`. An unclear knock-out makes
the recommendation `needs_review` (`pipeline/memo.py`), so a limit never turns into a bid or a
no-bid.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from pydantic import ValidationError

from agent.loop import MATCH_MAX_STEPS, MATCH_TOKEN_BUDGET, LoopResult, run_loop
from agent.tools import MATCHING_TOOLS, ToolBackend
from llm.client import CallContext, Gateway
from llm.prompts import PromptRef, UntrustedText
from llm.redact import Redactor
from llm.verified import reset_verified
from pipeline.env import StepEnv
from pipeline.prompt_specs import MATCH
from pipeline.schemas import (
    ExtractionOutput,
    KnockoutCriterion,
    MatchingOutput,
    RequirementMatch,
    RequirementMatchBatch,
    UnclearReason,
    knockout_basis,
)

MATCH_PROMPT = MATCH.ref
MATCH_BATCH_SIZE = 5
# The message of the RequirementMatch validator for `met` without evidence (decision B8).
_NO_EVIDENCE = "needs at least one company_evidence"
_TWICE = "the model answered 'met' without evidence, twice"
_LEFT_OUT = "the batch answer left it out"

_CAUSES: dict[str, tuple[UnclearReason, str]] = {
    "step_limit": ("step_limit", f"no answer within {MATCH_MAX_STEPS} steps"),
    "token_budget": ("token_budget", f"the budget of {MATCH_TOKEN_BUDGET} tokens was used up"),
    "tool_errors": ("loop_failed", "too many tool errors"),
    "model_error": ("loop_failed", "the model call failed"),
}


def needs_matching(criterion: KnockoutCriterion) -> bool:
    """Only evidence knock-outs are matched; commitments and formal ones are actions."""
    return knockout_basis(criterion) == "evidence"


def match_batch(
    criteria: Sequence[KnockoutCriterion],
    *,
    gateway: Gateway,
    backend: ToolBackend,
    model: str,
    redactor: Redactor,
    context: CallContext,
    prompt: PromptRef = MATCH_PROMPT,
) -> list[RequirementMatch]:
    """One loop over up to MATCH_BATCH_SIZE evidence knock-outs; one match each, in order."""
    if not criteria:
        return []
    if len(criteria) > MATCH_BATCH_SIZE:
        raise ValueError(f"a batch holds at most {MATCH_BATCH_SIZE} requirements")
    for criterion in criteria:
        if not needs_matching(criterion):
            raise ValueError(
                f"{criterion.requirement_id} is {knockout_basis(criterion)}: "
                "it is an action, not matched"
            )
    result = run_loop(
        gateway=gateway,
        task="matching",
        prompt=prompt,
        # The tender ID is the run's own, set by code. The model needs it for tool calls.
        variables={"tender_id": str(context.tender_id)},
        # The criteria were extracted from tender text, so they are passed as untrusted data.
        data=[
            UntrustedText(
                "requirements",
                json.dumps(
                    [c.model_dump(mode="json") for c in criteria],
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
        ],
        tools=MATCHING_TOOLS,
        backend=backend,
        final_schema=RequirementMatchBatch,
        model=model,
        redactor=redactor,
        context=context,
        max_steps=MATCH_MAX_STEPS,
        token_budget=MATCH_TOKEN_BUDGET,
    )
    answers: dict[str, RequirementMatch] = {}
    bad: dict[str, str] = {}  # requirement ID -> cause, for items of a rejected final answer
    if result.stop == "final" and result.output is not None:
        for answer in result.output.matches:
            answers.setdefault(answer.requirement_id, answer)  # first wins; unknown IDs unused
    elif (salvaged := _salvage(result)) is not None:
        answers, bad = salvaged
    else:
        return [unclear_match(criterion, result) for criterion in criteria]
    return [
        answers[criterion.requirement_id]
        if criterion.requirement_id in answers
        else _unclear(
            criterion,
            *bad.get(criterion.requirement_id, ("loop_failed", _LEFT_OUT)),
        )
        for criterion in criteria
    ]


def _salvage(result: LoopResult) -> tuple[dict[str, RequirementMatch], dict[str, tuple]] | None:
    """Item by item reading of a final answer that failed validation twice (decision B8).

    Only when at least one item is `met` without evidence: that item gets `no_evidence_found`,
    an item that is invalid for another reason gets `loop_failed`, and valid items keep their
    answers. Returns None when the answer cannot be read, or has no such item; the whole batch
    then follows `unclear_match`.
    """
    if result.stop != "model_error" or not result.rejected_text:
        return None
    text = result.rejected_text
    start, end = text.find("{"), text.rfind("}")
    try:
        items = json.loads(text[start : end + 1]).get("matches")
    except (ValueError, AttributeError):
        return None
    if not isinstance(items, list):
        return None
    answers: dict[str, RequirementMatch] = {}
    bad: dict[str, tuple] = {}
    no_evidence = False
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("requirement_id"), str):
            continue
        requirement_id = item["requirement_id"]
        seen = requirement_id in answers or requirement_id in bad  # the first answer wins
        try:
            valid = reset_verified(RequirementMatch.model_validate(item))
        except ValidationError as exc:
            missing = any(_NO_EVIDENCE in error["msg"] for error in exc.errors())
            no_evidence = no_evidence or missing  # a repeat still shows why it was rejected
            if not seen:
                bad[requirement_id] = (
                    ("no_evidence_found", _TWICE)
                    if missing
                    else ("loop_failed", "the answer for it was invalid")
                )
        else:
            if not seen:
                answers[requirement_id] = valid
    return (answers, bad) if no_evidence else None


def match_requirement(
    criterion: KnockoutCriterion,
    *,
    gateway: Gateway,
    backend: ToolBackend,
    model: str,
    redactor: Redactor,
    context: CallContext,
    prompt: PromptRef = MATCH_PROMPT,
) -> RequirementMatch:
    """A batch of one, so that the eval target takes the same path as the pipeline."""
    return match_batch(
        [criterion],
        gateway=gateway,
        backend=backend,
        model=model,
        redactor=redactor,
        context=context,
        prompt=prompt,
    )[0]


def _unclear(criterion: KnockoutCriterion, reason: UnclearReason, cause: str) -> RequirementMatch:
    return RequirementMatch(
        requirement_id=criterion.requirement_id,
        status="unclear",
        reasoning=f"Not assessed: {cause}. A person must check this requirement.",
        tender_citation=criterion.citation,
        company_evidence=[],
        gap=f"Not assessed: {cause}.",
        mitigation="none",
        unclear_reason=reason,
    )


def unclear_match(criterion: KnockoutCriterion, result: LoopResult) -> RequirementMatch:
    """The match for a loop that ended without an answer. Never a guess."""
    reason, cause = _CAUSES[result.stop]
    return _unclear(criterion, reason, cause)


def match_all(
    extraction: ExtractionOutput, *, backend: ToolBackend, env: StepEnv
) -> MatchingOutput:
    """One loop per batch of evidence knock-outs, in input order. Other kinds are not sent."""
    evidence = [c for c in extraction.knockout_criteria if needs_matching(c)]
    matches: list[RequirementMatch] = []
    for start in range(0, len(evidence), MATCH_BATCH_SIZE):
        matches += match_batch(
            evidence[start : start + MATCH_BATCH_SIZE],
            gateway=env.gateway,
            backend=backend,
            model=env.model,
            redactor=env.redactor,
            context=env.context,
            prompt=env.prompts["match"],
        )
    return MatchingOutput(matches=matches, award_notes=[])
