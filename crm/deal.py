"""Deal builder for HubSpot CRM (C1).

A pure module: no I/O, no database, no model calls.
Builds the HubSpot deal properties dict from a DealInput.

CR3 (Decided APD11): only structured notice fields and code-decided values are sent.
No model free text, no contact data, no decided_by.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from ingest.parsing import AMSTERDAM
from llm.redact import Redactor
from pipeline.memo_input import tenderned_url
from pipeline.memo_render import RECOMMENDATION_LABEL

# ---------------------------------------------------------------------------
# Constants (CR4, C1 spec)
# ---------------------------------------------------------------------------

PIPELINE = "default"
DEAL_STAGE = "qualifiedtobuy"
PROPERTY_GROUP = "tender_copilot"
MEMO_ID_PROPERTY = "tc_memo_id"

DEALNAME_MAX = 200
DESCRIPTION_MAX = 2000

# Enumeration values for tc_recommendation that HubSpot stores.
# The label map comes from RECOMMENDATION_LABEL.
_RECOMMENDATION_ENUM: dict[str, str] = {
    "bid": "bid",
    "bid_conditional": "bid_conditional",
    "no_bid": "no_bid",
    "needs_review": "needs_review",
}


@dataclass(frozen=True, slots=True)
class PropertySpec:
    """Definition of one HubSpot deal property (used by crm/setup.py)."""

    name: str
    label: str
    field_type: str  # "text", "number", "enumeration", "date_time"
    group_name: str
    has_unique_value: bool = False
    options: tuple[dict[str, Any], ...] = ()


CUSTOM_PROPERTIES: tuple[PropertySpec, ...] = (
    PropertySpec(
        name="tc_memo_id",
        label="Tender Copilot Memo ID",
        field_type="text",
        group_name=PROPERTY_GROUP,
        has_unique_value=True,
    ),
    PropertySpec(
        name="tc_tender_ref",
        label="Tender Copilot TED Notice Ref",
        field_type="text",
        group_name=PROPERTY_GROUP,
    ),
    PropertySpec(
        name="tc_recommendation",
        label="Tender Copilot Recommendation",
        field_type="enumeration",
        group_name=PROPERTY_GROUP,
        options=tuple(
            {"label": RECOMMENDATION_LABEL[k], "value": v} for k, v in _RECOMMENDATION_ENUM.items()
        ),
    ),
    PropertySpec(
        name="tc_fit_score",
        label="Tender Copilot Fit Score",
        field_type="number",
        group_name=PROPERTY_GROUP,
    ),
)


# ---------------------------------------------------------------------------
# DealInput (C1 spec — every field from tenders, memos, approvals; nothing else)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DealInput:
    approval_id: int
    memo_id: int
    memo_version: int
    tender_id: int
    notice_id: str
    title: str
    buyer_name: str
    deadline_at: datetime | None
    deadline_has_time: bool
    estimated_value: Decimal | None
    currency: str | None
    tenderned_id: str | None
    recommendation: str
    fit_score: int | None
    fit_score_min: int
    fit_score_max: int
    decided_at: datetime
    is_cancelled: bool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # C0/C1 controls except \t \n \r
_WS = re.compile(r"[ \t\r\n]+")


def clean_text(text: str, limit: int, redactor: Redactor) -> str:
    """Redact, strip control characters, collapse whitespace, cut at a word boundary.

    The result is a single line (no embedded newlines), at most `limit` characters.
    """
    text = redactor.redact(text)
    # Remove C0 / C1 control characters (keep printable ASCII and Unicode)
    text = _CTRL.sub("", text)
    # Collapse all whitespace (including newlines and tabs) to a single space
    text = _WS.sub(" ", text).strip()
    if len(text) <= limit:
        return text
    # Cut at a word boundary: find the last space within the limit
    cut = text[: limit - 1]
    last_space = cut.rfind(" ")
    if last_space > 0:
        cut = cut[:last_space]
    return cut + "…"  # ellipsis


def memo_url(memo_id: int, domain: str | None) -> str | None:
    """Return the memo deep-link URL, or None when DEPLOY_DOMAIN is not set."""
    if not domain:
        return None
    return f"https://{domain}/?memo_id={memo_id}"


def _amsterdam_date(dt: datetime) -> str:
    """Format a datetime as Amsterdam local date YYYY-MM-DD."""
    return dt.astimezone(AMSTERDAM).strftime("%Y-%m-%d")


def _amsterdam_datetime(dt: datetime) -> str:
    """Format a datetime as Amsterdam local 'YYYY-MM-DD HH:MM Europe/Amsterdam'."""
    return dt.astimezone(AMSTERDAM).strftime("%Y-%m-%d %H:%M") + " Europe/Amsterdam"


def _utc_iso(dt: datetime) -> str:
    """Format a datetime as UTC ISO 8601 with Z suffix."""
    import datetime as dt_mod

    utc = dt.astimezone(dt_mod.UTC)
    return utc.strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Description template (CR3)
# ---------------------------------------------------------------------------

_DESCRIPTION_TEMPLATE = """\
Tender Copilot memo {memo_id} (version {memo_version}), approved on {decided_at}.
Copilot recommendation: {recommendation_label}.
Fit score: {fit_score_line}.
Submission deadline: {deadline_line}.
TED notice: {notice_id}. TenderNed: {tenderned_line}.
Memo: {memo_line}."""


def _build_description(inp: DealInput, domain: str | None) -> str:
    # decided_at as Amsterdam date
    decided_at_str = _amsterdam_date(inp.decided_at)

    # recommendation label
    rec_label = RECOMMENDATION_LABEL.get(inp.recommendation, inp.recommendation.upper())

    # fit score line
    if inp.fit_score is not None:
        fit_line = f"{inp.fit_score}/100"
    else:
        fit_line = f"not complete (range {inp.fit_score_min}–{inp.fit_score_max})"

    # deadline line
    if inp.deadline_at is None:
        deadline_line = "unknown"
    elif inp.deadline_has_time:
        deadline_line = _amsterdam_datetime(inp.deadline_at)
    else:
        deadline_line = _amsterdam_date(inp.deadline_at)

    # TenderNed line
    tn_url = tenderned_url(inp.tenderned_id)
    tenderned_line = tn_url if tn_url else "not on TenderNed"

    # Memo line
    url = memo_url(inp.memo_id, domain)
    memo_line = url or f"Memo {inp.memo_id} in Tender Copilot"

    return _DESCRIPTION_TEMPLATE.format(
        memo_id=inp.memo_id,
        memo_version=inp.memo_version,
        decided_at=decided_at_str,
        recommendation_label=rec_label,
        fit_score_line=fit_line,
        deadline_line=deadline_line,
        notice_id=inp.notice_id,
        tenderned_line=tenderned_line,
        memo_line=memo_line,
    )


# ---------------------------------------------------------------------------
# build_properties (C1 spec — returns dict[str, str])
# ---------------------------------------------------------------------------


def build_properties(
    inp: DealInput,
    *,
    redactor: Redactor,
    domain: str | None,
) -> dict[str, str]:
    """Build the HubSpot deal properties dict from a DealInput.

    Every value is a string. Unknown / inapplicable values are left out entirely,
    never sent as empty strings (CR3).
    """
    # Deal name: "<title> | <buyer_name>", at most DEALNAME_MAX characters.
    # The title is cut with "…"; the buyer_name is not cut.
    separator = " | "
    buyer_clean = clean_text(inp.buyer_name, DEALNAME_MAX, redactor)
    # Reserve room for " | <buyer_name>"
    title_limit = DEALNAME_MAX - len(separator) - len(buyer_clean)
    title_clean = clean_text(inp.title, max(1, title_limit), redactor)
    dealname = title_clean + separator + buyer_clean
    if len(dealname) > DEALNAME_MAX:
        dealname = dealname[:DEALNAME_MAX]

    props: dict[str, str] = {
        "dealname": dealname,
        "pipeline": PIPELINE,
        "dealstage": DEAL_STAGE,
        "description": clean_text(_build_description(inp, domain), DESCRIPTION_MAX, Redactor()),
        MEMO_ID_PROPERTY: str(inp.memo_id),
        "tc_tender_ref": inp.notice_id,
        "tc_recommendation": _RECOMMENDATION_ENUM.get(inp.recommendation, inp.recommendation),
    }

    # amount: only when currency is EUR and value is not null
    if inp.estimated_value is not None and inp.currency == "EUR":
        props["amount"] = f"{inp.estimated_value:.2f}"

    # closedate: only when deadline_at is known
    if inp.deadline_at is not None:
        props["closedate"] = _utc_iso(inp.deadline_at)

    # tc_fit_score: only when fit_score is not null
    if inp.fit_score is not None:
        props["tc_fit_score"] = str(inp.fit_score)

    return props


__all__ = [
    "PIPELINE",
    "DEAL_STAGE",
    "PROPERTY_GROUP",
    "MEMO_ID_PROPERTY",
    "CUSTOM_PROPERTIES",
    "DEALNAME_MAX",
    "DESCRIPTION_MAX",
    "DealInput",
    "PropertySpec",
    "build_properties",
    "clean_text",
    "memo_url",
]
