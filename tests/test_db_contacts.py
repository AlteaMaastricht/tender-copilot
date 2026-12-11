"""db/contacts.py over a real Postgres (ui_db.md UD1)."""

from __future__ import annotations

import pytest

from agent.fakes import PLANTED_CONTACT
from db import contacts
from tests import db_seed as seed

pytestmark = pytest.mark.db


def test_contact_rows_names_only(clean_db):
    with clean_db.begin() as conn:
        t = seed.add_tender(conn, "A")
        seed.add_contact(conn, t)
    with clean_db.connect() as conn:
        (row,) = contacts.contact_rows(conn, t)
    assert (row.org_name, row.contact_name) == ("Gemeente Voorbeeldstad", "Jan de Vries")
    assert not hasattr(row, "email") and not hasattr(row, "phone")


def test_approved_contacts_gate(clean_db):
    with clean_db.begin() as conn:
        t = seed.add_tender(conn, "A")
        other = seed.add_tender(conn, "B")
        seed.add_contact(conn, t)
        m = seed.add_memo(conn, t)
        mo = seed.add_memo(conn, other)
    with clean_db.connect() as conn:
        assert contacts.approved_contacts(conn, t) == []
    with clean_db.begin() as conn:
        seed.add_approval(conn, mo, "approved")
    with clean_db.connect() as conn:
        assert contacts.approved_contacts(conn, t) == []
    with clean_db.begin() as conn:
        seed.add_approval(conn, m, "rejected")
    with clean_db.connect() as conn:
        assert contacts.approved_contacts(conn, t) == []
    with clean_db.begin() as conn:
        t2 = seed.add_tender(conn, "C")
        seed.add_contact(conn, t2)
        m2 = seed.add_memo(conn, t2)
        seed.add_approval(conn, m2, "approved")
    with clean_db.connect() as conn:
        (c,) = contacts.approved_contacts(conn, t2)
    assert (c.contact_name, c.email, c.phone, c.role, c.org_name) == (
        PLANTED_CONTACT["contact_name"],
        PLANTED_CONTACT["email"],
        PLANTED_CONTACT["phone"],
        "inkoper",
        "Gemeente Voorbeeldstad",
    )
