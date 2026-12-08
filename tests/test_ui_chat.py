"""Chat per tender (plan U5). FakeProvider and fixtures only; no network, no live model."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import app.chat as chat_module
from agent.fakes import INJECTION, PLANTED_CONTACT
from agent.tools import CHAT_TOOLS
from app.chat import (
    ChatBackend,
    ChatRefused,
    ChatSession,
    ask,
)
from app.paths import Paths
from app.services import AppConfig, Services
from app.store import FileStore
from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.providers.base import ToolCall
from tests.fakes import FakeProvider, reply

PAGE_FILE = Path(__file__).parent.parent / "app" / "pages" / "chat.py"
UI_DATA = Path(__file__).parent / "fixtures" / "ui_data"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
TENDER = 1001
HOSTILE = "![x](https://evil.example/a.png)"
CONTACT_TEXT = (
    f"Het contactpunt is {PLANTED_CONTACT['contact_name']}, mail {PLANTED_CONTACT['email']}, "
    f"tel {PLANTED_CONTACT['phone']}. De inschrijver beschikt over een ISO 27001-certificaat."
)
GOOD_QUOTE = "De inschrijver beschikt over een ISO 27001-certificaat."
SEARCH = ToolCall("c1", "search_tender_docs", {"tender_id": TENDER, "query": "ISO"})


def final(citations=(), *, text="Yes.", in_scope=True, kb_evidence=()):
    return reply(
        {
            "answer": text,
            "citations": list(citations),
            "kb_evidence": list(kb_evidence),
            "in_scope": in_scope,
        }
    )


def cite(quote=GOOD_QUOTE):
    return {"document_id": 1, "page": 1, "quote": quote}


@pytest.fixture()
def make(tmp_path: Path):
    def build(*script, cap: str | None = "1.00") -> tuple[Services, FakeProvider]:
        root = tmp_path / "data"
        shutil.copytree(UI_DATA / "snapshot", root / "snapshot")
        shutil.copytree(UI_DATA / "eval_memos", root / "eval_memos")
        folder = root / "snapshot" / "tenders" / str(TENDER)
        (folder / "pages" / "aaaaaaaaaaaa.jsonl").write_text(
            json.dumps({"page_no": 1, "text": CONTACT_TEXT}) + "\n", encoding="utf-8"
        )
        (folder / "contacts.json").write_text(
            json.dumps({"names": [PLANTED_CONTACT["contact_name"]]}), encoding="utf-8"
        )
        paths = Paths(DATA_ROOT=root)
        provider = FakeProvider(*script)
        gateway = Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None)
        services = Services(
            store=FileStore(paths),
            paths=paths,
            now=lambda: NOW,
            gateway=gateway,
            config=AppConfig(chat_cap_usd=None if cap is None else Decimal(cap)),
        )
        return services, provider

    return build


def seed_cost(services: Services, amount: str, stage: str = "chat") -> None:
    folder = services.paths.DATA_ROOT / "llm_calls"
    folder.mkdir(parents=True, exist_ok=True)
    rows = [
        {"stage": stage, "cost_usd": amount, "failed_send_estimate_usd": "0"},
        {"stage": "screen", "cost_usd": "99", "failed_send_estimate_usd": "0"},
    ]
    (folder / "2026-12-08.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8"
    )
    (folder / "2026-12-07.jsonl").write_text(
        json.dumps({"stage": "chat", "cost_usd": "50"}) + "\n", encoding="utf-8"
    )


def test_a_tool_step_then_an_answer_two_requests_one_run_per_session(make) -> None:
    services, provider = make(reply("", tool_calls=(SEARCH,)), final([cite()]), final([cite()]))
    session = ChatSession.new(TENDER)
    shown = ask(services, session, "Welke certificaten?")
    assert len(provider.requests) == 2 and shown.answered
    assert shown.citations[0].verified and "LEIDRAAD" in shown.citations[0].source
    ask(services, session, "En nog iets?")
    gateway_log = services.gateway._log.records  # type: ignore[attr-defined]
    assert {r.stage for r in gateway_log} == {"chat"}
    assert {(r.prompt_name, r.prompt_version) for r in gateway_log} == {("chat", "v1")}
    assert len({r.run_id for r in gateway_log}) == 1
    assert gateway_log[0].run_id == session.context.run_id
    assert ChatSession.new(TENDER).context.run_id != session.context.run_id
    assert [t.question for t in session.turns] == ["Welke certificaten?", "En nog iets?"]


def test_cap_unset_makes_no_request(make) -> None:
    services, provider = make(final(), cap=None)
    with pytest.raises(ChatRefused) as off:
        ask(services, ChatSession.new(TENDER), "Vraag")
    assert off.value.code == "chat_off" and provider.requests == []


def test_cap_reached_makes_no_request(make) -> None:
    services, provider = make(final(), cap="1.00")
    seed_cost(services, "1.00")
    with pytest.raises(ChatRefused) as capped:
        ask(services, ChatSession.new(TENDER), "Vraag")
    assert capped.value.code == "cap_reached" and provider.requests == []


def test_just_below_the_cap_is_allowed_and_only_chat_today_counts(make) -> None:
    services, provider = make(final(), cap="1.00")
    seed_cost(services, "0.99")
    assert services.chat_cost_today() == Decimal("0.99")
    assert ask(services, ChatSession.new(TENDER), "Vraag").answered
    assert len(provider.requests) == 1


def test_failed_send_estimates_count_towards_the_cap(make) -> None:
    services, _ = make(final())
    folder = services.paths.DATA_ROOT / "llm_calls"
    folder.mkdir()
    (folder / "2026-12-08.jsonl").write_text(
        json.dumps({"stage": "chat", "cost_usd": "0.5", "failed_send_estimate_usd": "0.5"}),
        encoding="utf-8",
    )
    assert services.chat_cost_today() == Decimal("1.0")


@pytest.mark.parametrize(("question", "code"), [("   ", "empty"), ("x" * 2001, "too_long")])
def test_empty_and_long_questions_are_refused(make, question, code) -> None:
    services, provider = make(final())
    with pytest.raises(ChatRefused) as refused:
        ask(services, ChatSession.new(TENDER), question)
    assert refused.value.code == code and provider.requests == []


def test_out_of_scope_shows_the_decline_and_no_citations(make) -> None:
    services, _ = make(final([cite()], in_scope=False, text="Het weer is mooi."))
    session = ChatSession.new(TENDER)
    shown = ask(services, session, "Hoe is het weer?")
    assert shown.text == chat_module.DECLINE_TEXT
    assert shown.citations == () and shown.kb_lines == () and not shown.answered
    assert session.turns == []


def test_the_step_limit_shows_its_sentence(make) -> None:
    services, _ = make(*[reply("", tool_calls=(SEARCH,)) for _ in range(30)])
    shown = ask(services, ChatSession.new(TENDER), "Vraag")
    assert shown.text == chat_module.STOP_TEXT["step_limit"] and not shown.answered


def test_an_unverified_citation_is_marked_and_kb_evidence_is_not_verified(make) -> None:
    kb = [{"kb_id": 7, "doc_slug": "certificaat", "quote": "ISO geldig tot 2028"}]
    services, _ = make(final([cite("Dit staat er nergens op de pagina.")], kb_evidence=kb))
    shown = ask(services, ChatSession.new(TENDER), "Vraag")
    assert not shown.citations[0].verified
    assert "niet geverifieerd" in shown.citations[0].source
    assert shown.kb_lines == ("[KB certificaat] ISO geldig tot 2028 (not verified)",)


def test_contact_data_never_reaches_the_model_or_the_session(make) -> None:
    services, provider = make(
        reply("", tool_calls=(SEARCH,)),
        final([cite()], text=f"Yes. {HOSTILE} {INJECTION}"),
    )
    session = ChatSession.new(TENDER)
    shown = ask(services, session, "Welke certificaten?")
    sent = provider.sent_text()
    for value in PLANTED_CONTACT.values():
        assert value not in sent
        assert value not in repr(session) and value not in repr(shown)
    assert GOOD_QUOTE in sent  # the page text did reach the model, redacted
    for request in provider.requests:
        assert [spec.name for spec in request.tools] == list(CHAT_TOOLS)


def test_the_backend_returns_no_contact_keys_and_stays_on_its_tender(make) -> None:
    services, _ = make()
    backend = ChatBackend(services, TENDER)
    assert "contact" not in json.dumps(backend.get_tender(TENDER)).lower()
    assert backend.get_company_facts(["headcount"]) == {}
    assert backend.search_company_kb("iso", None, 3)["passages"] == []
    with pytest.raises(Exception, match="only read tender"):
        backend.get_tender(TENDER + 1)
    pages = backend.read_document_pages(TENDER, 1, 1, 1)["pages"]
    assert pages[0]["text"] == CONTACT_TEXT  # redaction happens in the gateway


def test_the_chat_modules_do_not_use_the_contacts_view() -> None:
    root = Path(__file__).parent.parent / "app"
    for path in (root / "chat.py", root / "pages" / "chat.py"):
        assert "contacts" not in path.read_text(encoding="utf-8").replace("contacts.json", "")


def _page(services: Services) -> AppTest:
    at = AppTest.from_file(str(PAGE_FILE), default_timeout=30)
    at.session_state["services"] = services
    at.query_params["tender"] = str(TENDER)
    return at


def test_apptest_asks_once_escapes_text_and_survives_a_rerun(make) -> None:
    services, provider = make(final([cite()], text=f"Yes. {HOSTILE} {INJECTION}"), final())
    at = _page(services).run()
    assert not at.exception
    at.chat_input[0].set_value("Welke certificaten?").run()
    assert not at.exception and len(provider.requests) == 1
    at.run()
    assert len(provider.requests) == 1
    shown = [m.value for m in at.markdown]
    assert any("\\!\\[x\\]\\(https\\://evil" in v or "\\[x\\]" in v for v in shown)
    assert not any(HOSTILE in v for v in shown)
    assert any("Answers cite the tender documents" in c.value for c in at.caption)
    for value in PLANTED_CONTACT.values():
        assert value not in repr(at.session_state["chat_sessions"])
        assert value not in "".join(str(e.value) for e in at.markdown)


def test_apptest_shows_the_refusal_when_chat_is_off(make) -> None:
    services, provider = make(final(), cap=None)
    at = _page(services).run()
    assert any("Chat is off" in c.value for c in at.caption)
    at.chat_input[0].set_value("Vraag").run()
    assert any("Chat is off" in w.value for w in at.warning)
    assert provider.requests == []
