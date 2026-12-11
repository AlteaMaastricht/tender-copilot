"""Contacts SQL lives only in db/contacts.py and db/retention.py (no database needed)."""

from __future__ import annotations

import ast
import re
from pathlib import Path

DB = Path(__file__).resolve().parent.parent / "db"
RULE = re.compile(r"\b(from|join|into|update)\s+contacts\b", re.IGNORECASE)
ALLOWED = {"contacts.py", "retention.py"}


def _strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]


def test_contacts_sql_only_in_allowed_modules():
    hits = {p.name for p in DB.glob("*.py") if any(RULE.search(s) for s in _strings(p))}
    assert hits <= ALLOWED
    assert "contacts.py" in hits
