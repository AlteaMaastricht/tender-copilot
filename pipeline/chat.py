"""Tender chat: one question, answered by the agent loop with read-only tools.

The question and the earlier turns go to the model as data blocks, never into the system
prompt: earlier answers are model output derived from tender text. The model has no write
tool (`CHAT_TOOLS`). Citations in the final answer are verified in code against the stored
page text. KB evidence stays unverified (known gap).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from agent.loop import CHAT_MAX_STEPS, CHAT_TOKEN_BUDGET, StopReason, run_loop
from agent.tools import CHAT_TOOLS, ToolBackend
from llm.prompts import UntrustedText
from pipeline.citations import PageLookup, verify_citations
from pipeline.env import StepEnv
from pipeline.schemas import ChatAnswer

CHAT_HISTORY_TURNS = 5
CHAT_HISTORY_CHARS = 8_000


@dataclass(frozen=True, slots=True)
class ChatTurn:
    question: str
    answer: str  # the earlier answer text only, no citations


@dataclass(frozen=True, slots=True)
class ChatResult:
    answer: ChatAnswer | None  # None: the loop stopped without an answer
    stop: StopReason
    cost_usd: Decimal


def _turns_json(turns: Sequence[ChatTurn]) -> str:
    return json.dumps(
        [{"question": t.question, "answer": t.answer} for t in turns], ensure_ascii=False
    )


def chat_blocks(question: str, earlier: Sequence[ChatTurn]) -> list[UntrustedText]:
    """The two data blocks: the question, and the last turns that fit the character limit."""
    turns = list(earlier)[-CHAT_HISTORY_TURNS:]
    while turns and len(_turns_json(turns)) > CHAT_HISTORY_CHARS:
        turns.pop(0)  # oldest first
    history = _turns_json(turns) if turns else "none"
    return [UntrustedText("question", question), UntrustedText("earlier_turns", history)]


def answer_question(
    question: str,
    earlier: Sequence[ChatTurn],
    *,
    backend: ToolBackend,
    pages: PageLookup,
    env: StepEnv,
) -> ChatResult:
    result = run_loop(
        gateway=env.gateway,
        task="chat",
        prompt=env.prompts["chat"],
        variables={"tender_id": str(env.context.tender_id)},
        data=chat_blocks(question, earlier),
        tools=CHAT_TOOLS,
        backend=backend,
        final_schema=ChatAnswer,
        model=env.model,
        redactor=env.redactor,
        context=env.context,
        max_steps=CHAT_MAX_STEPS,
        token_budget=CHAT_TOKEN_BUDGET,
    )
    answer = result.output if result.stop == "final" else None
    if answer is not None:
        if not answer.in_scope:
            answer = answer.model_copy(update={"citations": [], "kb_evidence": []})
        answer = verify_citations(answer, pages, env.redactor)
    return ChatResult(answer, result.stop, result.cost_usd)
