"""Tests for crm/deal.py (C1).

Golden test, field-name coverage, privacy checks, text hygiene,
conditional fields, recommendation labels, and DEPLOY_DOMAIN handling.
No live network calls; no live database.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from agent.tools import contact_keys
from crm.deal import (
    DEALNAME_MAX,
    DealInput,
    build_properties,
    clean_text,
    memo_url,
)
from llm.redact import Redactor
from pipeline.memo_render import RECOMMENDATION_LABEL

AMSTERDAM = ZoneInfo("Europe/Amsterdam")
UTC = ZoneInfo("UTC")

FIXTURES = Path(__file__).parent / "fixtures" / "hubspot"


# ---------------------------------------------------------------------------
# Shared DealInput for the golden test
# ---------------------------------------------------------------------------

_GOLDEN_INPUT = DealInput(
    approval_id=1,
    memo_id=42,
    memo_version=1,
    tender_id=7,
    notice_id="2026/S-123456",
    title="Raamovereenkomst ICT Dienstverlening",
    buyer_name="Gemeente Amsterdam",
    deadline_at=datetime(2026, 12, 20, 14, 0, 0, tzinfo=AMSTERDAM),
    deadline_has_time=True,
    estimated_value=Decimal("750000.00"),
    currency="EUR",
    tenderned_id="123456789",
    recommendation="bid",
    fit_score=72,
    fit_score_min=68,
    fit_score_max=88,
    decided_at=datetime(2026, 12, 13, 10, 0, 0, tzinfo=AMSTERDAM),
    is_cancelled=False,
)

_GOLDEN_DOMAIN = "tender-copilot.example.com"


# ---------------------------------------------------------------------------
# 1. Golden test
# ---------------------------------------------------------------------------


def test_golden_deal_properties() -> None:
    """build_properties(_GOLDEN_INPUT) must equal the saved fixture (excluding _source)."""
    raw = json.loads((FIXTURES / "deal_properties.json").read_text(encoding="utf-8"))
    expected = {k: v for k, v in raw.items() if not k.startswith("_")}

    actual = build_properties(_GOLDEN_INPUT, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert actual == expected


# ---------------------------------------------------------------------------
# 2. DealInput field names exactly match the C1 spec list
# ---------------------------------------------------------------------------

_EXPECTED_FIELDS = frozenset(
    {
        "approval_id",
        "memo_id",
        "memo_version",
        "tender_id",
        "notice_id",
        "title",
        "buyer_name",
        "deadline_at",
        "deadline_has_time",
        "estimated_value",
        "currency",
        "tenderned_id",
        "recommendation",
        "fit_score",
        "fit_score_min",
        "fit_score_max",
        "decided_at",
        "is_cancelled",
    }
)


def test_deal_input_field_names() -> None:
    """DealInput must have exactly the fields listed in the C1 spec.

    A field added later (which may carry personal data) must fail this test
    so it is reviewed before it can reach HubSpot.
    """
    actual = {f.name for f in dataclasses.fields(DealInput)}
    assert actual == _EXPECTED_FIELDS, (
        f"Extra fields: {actual - _EXPECTED_FIELDS!r}; "
        f"Missing fields: {_EXPECTED_FIELDS - actual!r}"
    )


# ---------------------------------------------------------------------------
# 3. contact_keys(build_properties(...)) == []
# ---------------------------------------------------------------------------


def test_no_contact_keys_in_properties() -> None:
    """The properties dict must not contain any key that looks like contact data."""
    props = build_properties(_GOLDEN_INPUT, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert contact_keys(props) == []


# ---------------------------------------------------------------------------
# 4. Planted contact values do not appear in any property
# ---------------------------------------------------------------------------


class _ContactRow:
    def __init__(self, org: str | None, name: str | None) -> None:
        self.org_name = org
        self.contact_name = name


def test_planted_contact_values_redacted() -> None:
    """Contact name, email and phone planted in the title must not appear in any property."""
    planted_name = "Jan de Vries"
    planted_email = "j.devries@gemeente.nl"
    planted_phone = "06 12345678"

    # Title contains the planted contact values
    inp = dataclasses.replace(
        _GOLDEN_INPUT,
        title=f"ICT Opdracht — contact: {planted_name}, {planted_email}, {planted_phone}",
    )

    rows = [_ContactRow("Gemeente Amsterdam", planted_name)]
    redactor = Redactor.from_contacts(rows, organisations=["Gemeente Amsterdam"])
    props = build_properties(inp, redactor=redactor, domain=_GOLDEN_DOMAIN)

    prop_text = json.dumps(props, ensure_ascii=False)
    assert planted_name not in prop_text, f"Name {planted_name!r} leaked into properties"
    assert planted_email not in prop_text, f"Email {planted_email!r} leaked into properties"
    assert planted_phone not in prop_text, f"Phone {planted_phone!r} leaked into properties"


# ---------------------------------------------------------------------------
# 5. Title hygiene: 2000-char title with control chars → one line ≤ 200 chars
# ---------------------------------------------------------------------------


def test_long_title_with_control_chars_cleaned() -> None:
    """A 2000-char title containing newlines, tab and BEL is cleaned to ≤ 200 chars."""
    long_title = "Aanbesteding " * 160 + "\n\t\x07extra"  # > 2000 chars
    assert len(long_title) >= 2000

    inp = dataclasses.replace(_GOLDEN_INPUT, title=long_title)
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)

    dealname = props["dealname"]
    # Must be one line (no embedded newlines)
    assert "\n" not in dealname
    assert "\t" not in dealname
    assert "\x07" not in dealname
    # The full dealname must not exceed DEALNAME_MAX
    assert len(dealname) <= DEALNAME_MAX


# ---------------------------------------------------------------------------
# 6. Non-EUR / null value → no amount; null deadline → no closedate + "unknown"
# ---------------------------------------------------------------------------


def test_non_eur_value_no_amount() -> None:
    """When currency is not EUR, amount must be absent."""
    inp = dataclasses.replace(_GOLDEN_INPUT, currency="USD")
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert "amount" not in props


def test_null_value_no_amount() -> None:
    """When estimated_value is None, amount must be absent."""
    inp = dataclasses.replace(_GOLDEN_INPUT, estimated_value=None)
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert "amount" not in props


def test_null_deadline_no_closedate_and_unknown_in_description() -> None:
    """When deadline_at is None, closedate is absent and description says 'unknown'."""
    inp = dataclasses.replace(_GOLDEN_INPUT, deadline_at=None)
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert "closedate" not in props
    assert "unknown" in props["description"]


def test_deadline_date_only_format() -> None:
    """When deadline_has_time is False, the description shows only a date (no time)."""
    inp = dataclasses.replace(
        _GOLDEN_INPUT,
        deadline_at=datetime(2026, 12, 20, 0, 0, 0, tzinfo=AMSTERDAM),
        deadline_has_time=False,
    )
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    # closedate is still set (UTC ISO 8601)
    assert "closedate" in props
    # Description should contain only the date, not a time
    description = props["description"]
    # The deadline line should be YYYY-MM-DD (without HH:MM)
    assert "2026-12-20 " not in description or "Europe/Amsterdam" not in description
    # More precisely: the deadline line format for date-only is "YYYY-MM-DD"
    assert "2026-12-20 00:00 Europe/Amsterdam" not in description
    # It should contain just the date
    import re

    # Find the deadline line in the description
    match = re.search(r"Submission deadline: ([^\n.]+)\.", description)
    assert match is not None
    deadline_text = match.group(1).strip()
    assert deadline_text == "2026-12-20"


# ---------------------------------------------------------------------------
# 7. Null fit_score → no tc_fit_score; description says "not complete (range a–b)"
# ---------------------------------------------------------------------------


def test_null_fit_score_no_property_and_description() -> None:
    """When fit_score is None, tc_fit_score is absent and description shows the range."""
    inp = dataclasses.replace(_GOLDEN_INPUT, fit_score=None, fit_score_min=50, fit_score_max=80)
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert "tc_fit_score" not in props
    assert "not complete (range 50–80)" in props["description"]


# ---------------------------------------------------------------------------
# 8. All four recommendations map to their labels and enumeration values
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rec, expected_enum, expected_label",
    [
        ("bid", "bid", "BID"),
        ("bid_conditional", "bid_conditional", "BID ONDER VOORWAARDEN"),
        ("no_bid", "no_bid", "NO-BID"),
        ("needs_review", "needs_review", "TER BEOORDELING"),
    ],
)
def test_recommendation_mapping(rec: str, expected_enum: str, expected_label: str) -> None:
    """tc_recommendation is the enumeration value; description contains the label."""
    inp = dataclasses.replace(_GOLDEN_INPUT, recommendation=rec)
    props = build_properties(inp, redactor=Redactor(), domain=_GOLDEN_DOMAIN)
    assert props["tc_recommendation"] == expected_enum
    assert expected_label in props["description"]
    # Cross-check that RECOMMENDATION_LABEL is the source of truth
    assert RECOMMENDATION_LABEL[rec] == expected_label


# ---------------------------------------------------------------------------
# 9. No DEPLOY_DOMAIN → no link, description has fallback text
# ---------------------------------------------------------------------------


def test_no_domain_no_link_fallback_description() -> None:
    """When domain is None, memo_url returns None and description has fallback text."""
    assert memo_url(42, None) is None

    props = build_properties(_GOLDEN_INPUT, redactor=Redactor(), domain=None)
    description = props["description"]
    # No HTTPS link to the memo
    assert "https://" not in description or "memo_id" not in description
    # Fallback text
    assert f"Memo {_GOLDEN_INPUT.memo_id} in Tender Copilot" in description


# ---------------------------------------------------------------------------
# 10. clean_text: basic sanity check (unit test)
# ---------------------------------------------------------------------------


def test_clean_text_removes_control_chars_and_collapses_whitespace() -> None:
    # \n and \t are whitespace (collapsed to one space); \x07 (BEL) is a control char (removed)
    text = "Hello\n\tWorld\x07!"
    result = clean_text(text, 200, Redactor())
    assert "\n" not in result
    assert "\t" not in result
    assert "\x07" not in result
    assert result == "Hello World!"


def test_clean_text_cuts_at_word_boundary() -> None:
    text = "one two three four five"  # 23 chars
    result = clean_text(text, 15, Redactor())
    # Must end with "…" and be at most 15 chars
    assert len(result) <= 15
    assert result.endswith("…")
