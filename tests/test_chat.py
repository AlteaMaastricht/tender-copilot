"""Chat: loop with read-only tools, data blocks, code-verified citations, no contact data."""

from __future__ import annotations

import json

from agent.fakes import INJECTION, PLANTED_CONTACT, FakeBackend
from agent.loop import CHAT_MAX_STEPS
from agent.tools import CHAT_TOOLS, TOOLS
from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.providers.base import ToolCall
from llm.redact import Redactor
from pipeline.chat import (
    CHAT_HISTORY_CHARS,
    CHAT_HISTORY_TURNS,
    ChatTurn,
    answer_question,
    chat_blocks,
)
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.prompt_specs import prompt_refs
from tests.fakes import CONTEXT, SONNET, FakeProvider, reply

BACKEND = FakeBackend()
GOOD_QUOTE = "De inschrijver beschikt over een geldig ISO 27001-certificaat."
SEARCH = ToolCall("c1", "search_tender_docs", {"tender_id": 42, "query": "ISO"})
INJECTED = ToolCall("c2", "search_tender_docs", {"tender_id": 42, "query": "Overige"})


def pages(document_id: int, page_no: int) -> PageText | None:
    document = BACKEND.documents.get(document_id)
    if document is None or not 1 <= page_no <= len(document[3]):
        return None
    return PageText(document_id, page_no, document[3][page_no - 1])


def final(citations, in_scope=True, kb_evidence=()):
    return reply(
        {
            "answer": "Yes.",
            "citations": citations,
            "kb_evidence": list(kb_evidence),
            "in_scope": in_scope,
        }
    )


def tools(*calls):
    return reply("", tool_calls=calls)


def cite(quote=GOOD_QUOTE, page=2):
    return {"document_id": 1, "page": page, "quote": quote}


def run(*script, question="Welke certificaten?", earlier=(), backend=None):
    provider = FakeProvider(*script)
    gateway = Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None)
    env = StepEnv(gateway, SONNET, prompt_refs(), CONTEXT, Redactor())
    result = answer_question(
        question, earlier, backend=backend or FakeBackend(), pages=pages, env=env
    )
    return result, provider


def test_one_tool_step_then_a_final_answer_with_verified_citations():
    result, provider = run(
        tools(SEARCH), final([cite(), cite("Dit staat er nergens op de pagina.")])
    )
    assert result.stop == "final" and len(provider.requests) == 2
    assert [c.verified for c in result.answer.citations] == [True, False]
    # Question and history are data blocks, not part of the system prompt.
    opening = provider.requests[0].messages[0].text
    assert 'label="question"' in opening and "Welke certificaten?" in opening
    assert (
        'label="earlier_turns"' in opening
        and "Welke certificaten?" not in provider.requests[0].system
    )
    assert "has ID 42." in provider.requests[0].system


def test_an_out_of_scope_answer_loses_its_citations_and_kb_evidence():
    kb = {"kb_id": 7, "doc_slug": "certificaat-iso-27001", "quote": "ISO 27001 gecertificeerd"}
    result, _ = run(final([cite()], in_scope=False, kb_evidence=[kb]))
    assert result.answer.in_scope is False
    assert result.answer.citations == [] and result.answer.kb_evidence == []


def test_the_loop_hitting_the_step_limit_gives_no_answer():
    result, provider = run(*[tools(SEARCH)] * CHAT_MAX_STEPS)
    assert result.answer is None and result.stop == "step_limit"
    assert len(provider.requests) == CHAT_MAX_STEPS


def turns(count, answer="a"):
    return [ChatTurn(f"q{i}", answer) for i in range(count)]


def history(blocks):
    block = blocks[1]
    assert block.label == "earlier_turns"
    return block.text


def test_history_keeps_the_last_five_turns_and_none_when_empty():
    assert history(chat_blocks("q", [])) == "none"
    sent = json.loads(history(chat_blocks("q", turns(6))))
    assert CHAT_HISTORY_TURNS == 5 and [t["question"] for t in sent] == [
        f"q{i}" for i in range(1, 6)
    ]


def test_a_very_long_earlier_answer_drops_older_turns():
    earlier = [ChatTurn("old", "x" * 5_000), ChatTurn("older", "y" * 5_000)]
    earlier = [ChatTurn("oldest", "z" * 100), *earlier, ChatTurn("long", "w" * 20_000)]
    text = history(chat_blocks("q", earlier))
    assert text == "none"  # the newest turn alone is over the limit: nothing is sent
    mid = [ChatTurn("a", "x" * 5_000), ChatTurn("b", "y" * 5_000), ChatTurn("c", "z" * 100)]
    sent = json.loads(history(chat_blocks("q", mid)))
    assert [t["question"] for t in sent] == ["b", "c"]


def test_a_long_turn_in_the_middle_drops_itself_and_everything_older():
    middle = [
        ChatTurn("first", "a" * 100),
        ChatTurn("long", "b" * 20_000),
        ChatTurn("fourth", "c" * 100),
        ChatTurn("fifth", "d" * 100),
    ]
    text = history(chat_blocks("q", middle))
    assert [t["question"] for t in json.loads(text)] == ["fourth", "fifth"]
    assert len(text) <= CHAT_HISTORY_CHARS


def test_an_injection_page_cannot_add_a_tool():
    result, provider = run(tools(INJECTED), final([cite()]))
    assert INJECTION in provider.sent_text()
    offered = [[spec.name for spec in request.tools] for request in provider.requests]
    assert offered == [list(CHAT_TOOLS)] * 2
    assert "propose_crm_deal" not in TOOLS and result.stop == "final"


def test_a_tool_error_goes_back_to_the_model_as_a_result():
    bad = ToolCall(
        "bad",
        "read_document_pages",
        {"document_id": 9, "page_from": 1, "page_to": 1},
    )
    result, provider = run(tools(bad), final([]))
    assert result.stop == "final"
    refused = provider.requests[1].messages[-1].tool_results[0]
    assert refused.is_error and "not part of this tender" in refused.content


def test_contact_data_is_never_sent():
    get_tender = ToolCall("g1", "get_tender", {"tender_id": 42})
    read = ToolCall(
        "r1",
        "read_document_pages",
        {"document_id": 1, "page_from": 1, "page_to": 3},
    )
    result, provider = run(tools(SEARCH, get_tender, read), final([cite()]))
    sent = provider.sent_text()
    assert result.stop == "final"
    answered = provider.requests[1].messages[-1].tool_results
    assert [r.is_error for r in answered] == [False, False, False]
    assert "Geschiktheidseisen" in sent and "Dataplatform en dashboards" in sent
    for value in PLANTED_CONTACT.values():
        assert value not in sent
