"""Headless walk-through of database mode (ui_db.md UD3). Seeded schema, FakeProvider only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlalchemy as sa

from agent.fakes import PLANTED_CONTACT
from app.notice import TRANSPARENCY_NOTICE
from tests import db_seed as seed
from tests.test_ui_db_pages import _entry, _page, _seed_memo_tender, _services, _values
from tests.ui_memo import memo_dict

pytestmark = pytest.mark.db


def _button(at, label: str):
    return next(b for b in at.button if b.label == label)


def _count(engine) -> int:
    with engine.connect() as conn:
        return conn.execute(sa.text("SELECT count(*) FROM approvals")).scalar_one()


def test_inbox_to_approval_to_contacts(clean_db, tmp_path: Path) -> None:
    a, _ = _seed_memo_tender(clean_db)
    with clean_db.begin() as conn:
        b = seed.add_tender(conn, "B", title="Tender B", buyer_name="Buyer B")
        seed.add_memo(conn, b, content=memo_dict(b), recommendation="needs_review")
        seed.add_contact(conn, b, org_name="Buyer B")
    services, provider = _services(clean_db, tmp_path)
    inbox = _entry(services).run()
    assert not inbox.exception

    memo = _page("memo.py", services, a).run()
    assert not memo.exception
    next(t for t in memo.text_area).set_value("Looks right.")
    _button(memo, "Approve (bid)").click().run()
    assert not memo.exception
    assert any("Decision recorded" in s.value for s in memo.success)
    assert _count(clean_db) == 1
    dry = services.paths.CRM_DRY_RUN / "db" / f"{a}.json"
    assert json.loads(dry.read_text())["deal"]["comment"] == "Looks right."
    first = dry.read_bytes()

    memo.run()
    memo.run()
    assert _count(clean_db) == 1 and dry.read_bytes() == first
    assert all(b.label != "Approve (bid)" for b in memo.button)

    contacts_a = _page("contacts.py", services, a).run()
    assert not contacts_a.exception
    assert len(contacts_a.dataframe) == 1
    assert PLANTED_CONTACT["email"] in json.dumps(contacts_a.dataframe[0].value.to_dict())
    contacts_b = _page("contacts.py", services, b).run()
    assert any("Contacts are shown only for an approved memo." in i.value for i in contacts_b.info)
    assert len(contacts_b.dataframe) == 0

    # The entry file shows both texts before it runs any page (test_ui_notice checks that).
    entry = _entry(services).run()
    assert any(i.value == TRANSPARENCY_NOTICE for i in entry.info)
    assert any(c.value == "Data source: database" for c in entry.caption)
    assert len(provider.requests) == 0
    for at in (memo, inbox):
        state = repr({k: at.session_state[k] for k in at.session_state})
        for value in PLANTED_CONTACT.values():
            assert value not in state
    assert PLANTED_CONTACT["email"] not in "\n".join(_values(memo))
