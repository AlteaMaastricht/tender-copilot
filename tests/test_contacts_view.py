"""Contacts of an approved memo (plan U6, UI8). Fixtures only; no network."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.contacts_view import ContactView, contacts_for_approved_memo
from app.memo_view import ContactsUnreadable, build_redactor
from app.paths import Paths
from app.services import Services
from app.store import FileStore

ROOT = Path(__file__).parent.parent
PAGE_FILE = ROOT / "app" / "pages" / "contacts.py"
UI_DATA = Path(__file__).parent / "fixtures" / "ui_data"
EMAIL = "k.kanariepiet@voorbeeld.example"
ROWS = [
    {
        "org_name": "Gemeente Voorbeeld",
        "contact_name": "Jan Kanariepiet",
        "email": EMAIL,
        "phone": "+31 6 12345678",
        "role": "Inkoper",
    }
]


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    shutil.copytree(UI_DATA / "snapshot", root / "snapshot")
    shutil.copytree(UI_DATA / "eval_memos", root / "eval_memos")
    return Paths(DATA_ROOT=root)


def approve(paths: Paths, tender_id: int, decision: str = "approved") -> None:
    line = {
        "schema": "approval.v1",
        "tender_id": tender_id,
        "memo_version": 1,
        "memo_sha256": "a" * 64,
        "decision": decision,
        "decided_by": "local",
        "comment": None,
        "decided_at": "2026-12-08T10:00:00+00:00",
        "recommendation": "needs_review",
        "crm_status": "pending",
    }
    with paths.APPROVALS.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\n")


def plant(paths: Paths, tender_id: int, content: object) -> Path:
    path = paths.SNAPSHOT / "tenders" / str(tender_id) / "contacts.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
    return path


def test_no_approvals_file_gives_nothing(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    assert contacts_for_approved_memo(paths, 1001) == []


def test_a_rejected_line_gives_nothing(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    approve(paths, 1001, "rejected")
    assert contacts_for_approved_memo(paths, 1001) == []


def test_an_approval_of_another_tender_gives_nothing(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    approve(paths, 1002)
    assert contacts_for_approved_memo(paths, 1001) == []


def test_approved_with_rows_returns_the_rows(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    approve(paths, 1001)
    assert contacts_for_approved_memo(paths, 1001) == [
        ContactView("Gemeente Voorbeeld", "Jan Kanariepiet", EMAIL, "+31 6 12345678", "Inkoper")
    ]


def test_approved_with_names_only_snapshot_returns_name_rows(paths: Paths) -> None:
    plant(paths, 1001, {"names": ["Jan Kanariepiet"]})
    approve(paths, 1001)
    assert contacts_for_approved_memo(paths, 1001) == [
        ContactView(None, "Jan Kanariepiet", None, None, None)
    ]


def test_approved_without_a_file_or_with_a_bad_file_gives_nothing(paths: Paths) -> None:
    approve(paths, 1001)
    assert contacts_for_approved_memo(paths, 1001) == []
    for bad in ("{not json", "[]", json.dumps({"contacts": "x"}), json.dumps({"other": 1})):
        plant(paths, 1001, bad)
        assert contacts_for_approved_memo(paths, 1001) == []


def test_contacts_json_is_named_only_where_allowed() -> None:
    """Only contacts_view and memo_view.build_redactor open contacts.json in app/."""
    allowed = {"app/contacts_view.py", "app/memo_view.py"}
    found = {
        str(p.relative_to(ROOT))
        for p in (ROOT / "app").rglob("*.py")
        if "contacts.json" in p.read_text(encoding="utf-8")
    }
    assert found <= allowed


def test_a_missing_contacts_file_means_no_names_and_a_broken_one_fails_closed(
    paths: Paths,
) -> None:
    assert build_redactor(paths, 1003).redact("Jan Kanariepiet") == "Jan Kanariepiet"
    plant(paths, 1001, "{broken")
    with pytest.raises(ContactsUnreadable):
        build_redactor(paths, 1001)
    plant(paths, 1001, "[]")
    with pytest.raises(ContactsUnreadable):
        build_redactor(paths, 1001)


def _page(paths: Paths, tender: int) -> AppTest:
    at = AppTest.from_file(str(PAGE_FILE), default_timeout=30)
    at.session_state["services"] = Services(store=FileStore(paths), paths=paths)
    at.query_params["tender"] = str(tender)
    return at.run()


def test_the_page_shows_a_table_for_an_approved_memo(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    approve(paths, 1001)
    at = _page(paths, 1001)
    assert not at.exception
    assert len(at.dataframe) == 1
    assert EMAIL in at.dataframe[0].value.to_csv()
    assert any("Deleted after the deadline" in c.value for c in at.caption)


def test_the_page_for_an_unapproved_tender_shows_the_sentence_and_no_table(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    approve(paths, 1001, "rejected")
    at = _page(paths, 1001)
    assert not at.exception
    assert len(at.dataframe) == 0
    assert any("Contacts are shown only for an approved memo." in i.value for i in at.info)
    assert EMAIL not in repr(at.markdown) + repr(at.caption)


def test_the_page_writes_nothing_to_session_state(paths: Paths) -> None:
    plant(paths, 1001, {"contacts": ROWS})
    approve(paths, 1001)
    at = _page(paths, 1001)
    assert set(at.session_state.keys()) <= {"services"}
    assert EMAIL not in repr(at.session_state["services"])


MEMO_PAGE = ROOT / "app" / "pages" / "memo.py"
CHAT_PAGE = ROOT / "app" / "pages" / "chat.py"


def _memo(paths: Paths) -> AppTest:
    from tests.ui_memo import install

    if (
        not (paths.SNAPSHOT / "tenders" / "1001" / "pages" / "aaaaaaaaaaaa.jsonl")
        .read_text()
        .count("Kanariepiet")
    ):
        install(paths)
    at = AppTest.from_file(str(MEMO_PAGE), default_timeout=30)
    at.session_state["services"] = Services(store=FileStore(paths), paths=paths)
    at.query_params["tender"] = "1001"
    return at.run()


def _everything(at: AppTest) -> str:
    out = [
        str(e.value) for kind in ("markdown", "caption", "text", "warning") for e in at.get(kind)
    ]
    for expander in at.expander:
        out += [str(e.value) for e in [*expander.markdown, *expander.get("text")]]
    return " ".join(out)


def test_the_memo_page_shows_the_contacts_link_only_when_approved(paths: Paths) -> None:
    at = _memo(paths)
    assert not at.exception and "Contacts" not in _everything(at)
    approve(paths, 1001)
    at = _memo(paths)
    assert not at.exception and "Contacts" in _everything(at)


def test_a_broken_contacts_file_hides_the_page_text_in_the_citation_panel(paths: Paths) -> None:
    at = _memo(paths)
    assert "Het contactpunt is [NAME]" in _everything(at)  # the panel shows redacted page text
    plant(paths, 1001, "{broken")
    at = _memo(paths)
    assert not at.exception
    text = _everything(at)
    assert "Het contactpunt is" not in text
    assert "page text is hidden" in text


def test_contacts_then_chat_in_one_session_keep_the_email_out_of_state_and_the_model_input(
    paths: Paths,
) -> None:
    from decimal import Decimal

    from app.services import AppConfig
    from llm.client import Gateway
    from llm.log import MemoryCallLog
    from tests.fakes import FakeProvider, reply
    from tests.ui_memo import install

    install(paths)
    plant(paths, 1001, {"contacts": ROWS, "names": ["Jan Kanariepiet"]})
    approve(paths, 1001)
    provider = FakeProvider(
        reply({"answer": "Yes.", "citations": [], "kb_evidence": [], "in_scope": True})
    )
    services = Services(
        store=FileStore(paths),
        paths=paths,
        gateway=Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None),
        config=AppConfig(chat_cap_usd=Decimal("1")),
    )
    contacts = AppTest.from_file(str(PAGE_FILE), default_timeout=30)
    contacts.session_state["services"] = services
    contacts.query_params["tender"] = "1001"
    contacts.run()
    assert len(contacts.dataframe) == 1
    chat = AppTest.from_file(str(CHAT_PAGE), default_timeout=30)
    chat.session_state["services"] = services
    chat.query_params["tender"] = "1001"
    chat.run()
    chat.chat_input[0].set_value("Wie is het contactpunt?").run()
    assert not chat.exception and provider.requests
    for at in (contacts, chat):
        state = repr(
            {k: at.session_state[k] for k in list(at.session_state.keys()) if k != "services"}
        )
        assert EMAIL not in state and "Jan Kanariepiet" not in state
    assert EMAIL not in repr(provider.requests) and "Kanariepiet" not in repr(provider.requests)
