"""Stage 1 screening: one cheap model call on the notice text (P2).

The hard rules ran first, in code (`pipeline/filter.py`). This step sends the notice as
separate untrusted data blocks and returns the typed `ScreeningOutput`. Gateway errors are
not caught here: the caller (the daily job or the eval runner) decides what to do.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from functools import cache
from typing import Literal

from ingest.ted import TedNotice
from llm.prompts import UntrustedText
from pipeline.env import StepEnv
from pipeline.filter import FilterResult
from pipeline.prompt_specs import SCREEN, company_sections
from pipeline.schemas import ScreeningOutput

SCREEN_DESCRIPTION_MAX_CHARS = 4_000
TRUNCATED = " [truncated]"


@cache
def _company_profile() -> str:
    return company_sections(SCREEN.company_sections)


def _money(amount: Decimal, currency: str | None) -> str:
    number = f"{amount:,.0f}" if amount == amount.to_integral_value() else f"{amount:,.2f}"
    return f"{currency} {number}" if currency else number


def _description(notice: TedNotice) -> str:
    text = (notice.description or "").strip()
    if not text:
        return "unknown"
    if len(text) > SCREEN_DESCRIPTION_MAX_CHARS:
        return text[:SCREEN_DESCRIPTION_MAX_CHARS] + TRUNCATED
    return text


def _lots(notice: TedNotice) -> str:
    lines = [f"{lot.lot_id}: {lot.title or 'unknown'}" for lot in notice.lots]
    return "\n".join(lines) or "none"


def _cpv(notice: TedNotice, labels: Mapping[str, str]) -> str:
    codes: list[str] = list(notice.cpv_codes)
    for lot in notice.lots:
        codes.extend(c for c in (lot.cpv_main, *lot.cpv_additional) if c)
    parts = []
    for code in dict.fromkeys(codes):
        label = labels.get(code)
        parts.append(f"{code} {label}" if label else code)
    return "; ".join(parts) or "none"


def _value(notice: TedNotice) -> str:
    lots = [lot for lot in notice.lots if lot.estimated_value is not None]
    if any(lot.currency == "EUR" for lot in lots):
        return "\n".join(
            f"{lot.lot_id}: {_money(lot.estimated_value, lot.currency)}" for lot in lots
        )  # type: ignore[arg-type]
    if notice.estimated_value is not None:
        return _money(notice.estimated_value, notice.currency)
    return "unknown"


def screening_blocks(
    notice: TedNotice, filter_result: FilterResult, *, cpv_labels: Mapping[str, str] | None = None
) -> list[UntrustedText]:
    """The seven data blocks `screen_v1` names, in order. No block is ever empty."""
    buyer_type = notice.buyers[0].legal_type if notice.buyers else None
    return [
        UntrustedText("notice_title", notice.title or "unknown"),
        UntrustedText("notice_description", _description(notice)),
        UntrustedText("lots", _lots(notice)),
        UntrustedText("cpv", _cpv(notice, cpv_labels or {})),
        UntrustedText("buyer_type", buyer_type or "unknown"),
        UntrustedText("value", _value(notice)),
        UntrustedText("filter_flags", ", ".join(filter_result.flags) or "none"),
    ]


def screen(
    notice: TedNotice,
    filter_result: FilterResult,
    env: StepEnv,
    *,
    cpv_labels: Mapping[str, str] | None = None,
) -> ScreeningOutput:
    return env.gateway.call(
        task=SCREEN.stage,
        prompt=env.prompts["screen"],
        data=screening_blocks(notice, filter_result, cpv_labels=cpv_labels),
        schema=ScreeningOutput,
        model=env.model,
        redactor=env.redactor,
        context=env.context,
        variables={"company_profile": _company_profile()},
    )


def status_after_screening(output: ScreeningOutput) -> Literal["shortlisted", "screened_out"]:
    """`reject` leaves the funnel; `shortlist` and `unsure` go on to Stage 2 (Q13)."""
    return "screened_out" if output.decision == "reject" else "shortlisted"
