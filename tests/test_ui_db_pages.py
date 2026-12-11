"""Pages in database mode (ui_db.md UD2). Seeded test schema, FakeProvider, no network."""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from streamlit.testing.v1 import AppTest

from agent.fakes import PLANTED_CONTACT
from app.chat import DB_MODE_TEXT, ChatRefused, ChatSession, ask
from app.human import RescoreRefused, save_and_rescore
from app.paths import Paths
from app.services import AppConfig, Services, ServicesUnavailable, default_services
from app.store import FileStore
from app.store_db import DbStore, open_db_store
from ingest.parsing import AMSTERDAM
from llm.client import Gateway
from llm.log import MemoryCallLog
from pipeline.memo_input import HumanScores
from tests import db_seed as seed
from tests.db_ui_seed import FIXTURE, seed_fixture_tenders
from tests.fakes import FakeProvider
from tests.ui_memo import QUOTE, memo_dict

PAGES = Path(__file__).parent.parent / "app" / "pages"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)


def _services(engine, tmp_path: Path):
    provider = FakeProvider()
    gateway = Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None)
    paths = Paths(DATA_ROOT=tmp_path / "data")
    services = Services(
        store=DbStore(engine),
        mode="db",
        paths=paths,
        now=lambda: NOW,
        gateway=gateway,
        user=lambda: "ann",
        config=AppConfig(chat_cap_usd=None),
    )
    return services, provider


def _page(name: str, services: Services, tender: int | None = None) -> AppTest:
    at = AppTest.from_file(str(PAGES / name), default_timeout=30)
    at.session_state["services"] = services
    if tender is not None:
        at.query_params["tender"] = str(tender)
    return at


def _entry(services: Services) -> AppTest:
    at = AppTest.from_file(str(PAGES.parent / "streamlit_app.py"), default_timeout=30)
    at.session_state["services"] = services
    return at


def _values(at: AppTest) -> list[str]:
    out: list[str] = []
    for kind in ("markdown", "caption", "text", "warning", "error", "success", "info", "code"):
        out += [str(e.value) for e in at.get(kind)]
    for expander in at.expander:
        out += [str(e.value) for e in [*expander.markdown, *expander.get("text")]]
    return out


def _types(node) -> set[str]:
    found = {getattr(node, "type", "")}
    for child in getattr(node, "children", {}).values():
        found |= _types(child)
    return found


def _seed_memo_tender(engine) -> tuple[int, int]:
    """A tender with a valid memo, one cited page holding the planted contact, one contact."""
    page = (
        f"Het contactpunt is {PLANTED_CONTACT['contact_name']}, "
        f"mail {PLANTED_CONTACT['email']} voor vragen over het dataplatform."
    )
    with engine.begin() as conn:
        t = seed.add_tender(
            conn,
            "MEMO",
            title="Fixture tender one",
            buyer_name="Buyer",
            documents_access="tenderned",
            deadline_at=datetime(2026, 12, 20, 14, tzinfo=AMSTERDAM),
        )
        m = seed.add_memo(conn, t, content=memo_dict(t), recommendation="needs_review")
        conn.execute(
            sa.text("INSERT INTO documents (id, tender_id, sha256) VALUES (1, :t, :s)"),
            {"t": t, "s": "c" * 64},
        )
        seed.add_page(conn, 1, 1, page)
        seed.add_contact(conn, t, org_name="Buyer")
    return t, m


@pytest.mark.db
def test_inbox_matches_file_mode_output(clean_db, tmp_path: Path) -> None:
    seed_fixture_tenders(clean_db)
    services, provider = _services(clean_db, tmp_path)
    at = _entry(services).run()
    assert not at.exception
    assert any(c.value == "Data source: database" for c in at.caption)
    root = tmp_path / "files"
    shutil.copytree(FIXTURE, root)
    paths = Paths(DATA_ROOT=root)
    file_services = Services(store=FileStore(paths), paths=paths, now=lambda: NOW)
    expected = _entry(file_services).run()
    titles = [m.value for m in at.markdown if "Fixture tender" in m.value or "Buyer" in m.value]
    assert titles and titles == [
        m.value for m in expected.markdown if "Fixture tender" in m.value or "Buyer" in m.value
    ]
    assert len(provider.requests) == 0


@pytest.mark.db
def test_memo_page_citation_panel_is_redacted_and_leaks_nothing(clean_db, tmp_path: Path) -> None:
    t, _ = _seed_memo_tender(clean_db)
    services, provider = _services(clean_db, tmp_path)
    at = _page("memo.py", services, t).run()
    assert not at.exception
    shown = "\n".join(_values(at))
    assert QUOTE in shown  # the citation panel is there
    assert "Het contactpunt is" in shown  # redacted page text is shown
    for value in PLANTED_CONTACT.values():
        assert value not in shown
        assert value not in repr({k: at.session_state[k] for k in at.session_state})
    assert "imgs" not in _types(at.main)
    assert not at.get("form_submit_button") or all(
        "scores" not in str(b.label).lower() for b in at.get("form_submit_button")
    )
    assert not any(s.label == "Win probability" for s in at.selectbox)
    assert any(b.label == "Approve (bid)" for b in at.button)  # decisions work (UD3)
    assert len(provider.requests) == 0


@pytest.mark.db
def test_chat_page_and_backends_refuse_in_database_mode(clean_db, tmp_path: Path) -> None:
    t, _ = _seed_memo_tender(clean_db)
    services, provider = _services(clean_db, tmp_path)
    at = _page("chat.py", services, t).run()
    assert not at.exception
    assert any(i.value == DB_MODE_TEXT for i in at.info)
    assert len(at.chat_input) == 0
    with pytest.raises(ChatRefused) as chat:
        ask(services, ChatSession.new(t), "Welke certificaten?")
    assert chat.value.code == "chat_off"
    with pytest.raises(RescoreRefused) as rescore:
        save_and_rescore(services, t, HumanScores())
    assert rescore.value.code == "database_mode"
    assert len(provider.requests) == 0


@pytest.mark.db
def test_contacts_page_waits_for_an_approved_memo(clean_db, tmp_path: Path) -> None:
    t, m = _seed_memo_tender(clean_db)
    services, _ = _services(clean_db, tmp_path)
    before = _page("contacts.py", services, t).run()
    assert any("Contacts are shown only for an approved memo." in i.value for i in before.info)
    assert len(before.dataframe) == 0
    with clean_db.begin() as conn:
        seed.add_approval(conn, m, "approved")
    after = _page("contacts.py", services, t).run()
    assert not after.exception
    assert len(after.dataframe) == 1
    assert PLANTED_CONTACT["email"] in json.dumps(after.dataframe[0].value.to_dict())


def test_database_mode_without_a_url_names_the_variable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UI_STORE", "db")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("llm.env.ENV_FILE", tmp_path / "no.env")
    with pytest.raises(ServicesUnavailable) as caught:
        default_services(Paths(DATA_ROOT=tmp_path))
    assert caught.value.var == "DATABASE_URL"
    assert "postgresql" not in str(caught.value)
    with pytest.raises(ServicesUnavailable):
        open_db_store({})


def test_database_mode_builds_services_without_connecting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("UI_STORE", "db")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@127.0.0.1:1/unused")
    monkeypatch.setenv("KB_DIR", str(Path(__file__).parent.parent / "kb"))
    monkeypatch.delenv("CHAT_DAILY_CAP_USD", raising=False)
    services = default_services(Paths(DATA_ROOT=tmp_path))
    assert services.mode == "db"
    assert isinstance(services.store, DbStore)
    assert not (tmp_path / "approvals.jsonl").exists()


class _UnreachableStore:
    """A store whose reads fail as an unreachable database does (no URL in the message)."""

    def inbox(self):
        from app.store import DatabaseUnreachable

        raise DatabaseUnreachable("the database is not reachable")


def test_an_unreachable_database_shows_one_plain_error(tmp_path: Path) -> None:
    services = Services(
        store=_UnreachableStore(),  # type: ignore[arg-type]
        mode="db",
        paths=Paths(DATA_ROOT=tmp_path / "data"),
        now=lambda: NOW,
    )
    at = _entry(services).run()
    assert not at.exception
    assert [e.value for e in at.error] == ["The database is not reachable."]
    shown = "\n".join(_values(at))
    assert "postgresql" not in shown and "://" not in shown
