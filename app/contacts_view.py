"""Contacts of an approved memo (plan U6, UI8). No Streamlit, no cache, no writes.

The buyer's contact data is read here and only when ``data/approvals.jsonl`` holds an approved
line for the tender. It is never sent to a model and never returned by a tool.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from app.paths import Paths
from app.store import FileStore

log = logging.getLogger(__name__)

_FIELDS = ("org_name", "contact_name", "email", "phone", "role")


@dataclass(frozen=True, slots=True)
class ContactView:
    org_name: str | None
    contact_name: str | None
    email: str | None
    phone: str | None
    role: str | None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def contacts_for(services: Any, tender_id: int) -> list[ContactView]:
    """Contacts of an approved tender: the files in file mode, the database in database mode."""
    if getattr(services, "mode", "file") == "db":
        return services.store.approved_contacts(tender_id)
    return contacts_for_approved_memo(services.paths, tender_id)


def contacts_for_approved_memo(paths: Paths, tender_id: int) -> list[ContactView]:
    """The contact rows of a tender, or ``[]`` when it has no approved line or no readable file."""
    approvals = FileStore(paths).approvals_for_tender(tender_id)
    if not any(a.decision == "approved" for a in approvals):
        return []
    path = paths.SNAPSHOT / "tenders" / str(tender_id) / "contacts.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if "contacts" in data:
            rows = data["contacts"]
            if not isinstance(rows, list):
                raise TypeError("contacts is not a list")
            return [ContactView(*(_text(row.get(name)) for name in _FIELDS)) for row in rows]
        # The frozen snapshot keeps only names ({"names": [...]}); the other fields stay empty.
        names = data["names"]
        if not isinstance(names, list):
            raise TypeError("names is not a list")
        return [ContactView(None, _text(name), None, None, None) for name in names]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.warning("contacts.json of tender %d is missing or malformed", tender_id)
        return []
