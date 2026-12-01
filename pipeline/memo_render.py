"""Markdown rendering of a `Memo` in the `docs/MEMO_TEMPLATE.md` layout (database.md B7).

Reads only the `Memo`: no database, no contacts, no model. `[human]` cells stay blank.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal

from ingest.parsing import AMSTERDAM
from pipeline.schemas import Citation, KbEvidence, Memo

MISSING = "*Niet gevonden in stukken*"
UNKNOWN = "unknown"
API_TAG = "[TenderNed API]"

RECOMMENDATION_LABEL = {
    "bid": "BID",
    "bid_conditional": "BID ONDER VOORWAARDEN",
    "no_bid": "NO-BID",
    "needs_review": "TER BEOORDELING",
}

# Codes of `Memo.limitations` (pipeline.md PD8 and the codes `pipeline/memo_build.py` emits).
# `{suffix}` is the text after the first ":" of a code that has one.
LIMITATION_TEXT: dict[str, str] = {
    "documents_not_accessible": "The tender documents could not be read, so this memo rests on "
    "the notice only.",
    "citations_unverified": "Some citations could not be verified against the document text.",
    "deadline_differs_from_documents": "The closing date in the documents differs from the "
    "TenderNed closing date; the TenderNed date is shown.",
    "deadline_unknown": "The closing date is unknown.",
    "deadline_date_only": "The closing date has no time of day.",
    "reason_not_written": "The reason for the recommendation was not written by the model; "
    "a fixed sentence is shown.",
    "draft_not_written": "The memo draft was not written by the model; scores and summary are "
    "incomplete.",
    "kb_cut": "Some company knowledge base passages were left out for size.",
    "commitments_not_matched": "{suffix} requirements are commitments the bid must promise; "
    "check you can deliver them (section 4b). They were not checked against company evidence.",
    "filter_unknown": "The {suffix} rule could not be checked: {suffix}.",
    "extraction_warning": "Extraction warning on a key document: {suffix}.",
    "forced_after_filter": "This run went on although the hard filter failed (forced run); "
    "the tender would normally have been dropped.",
    "forced_after_screening": "This run went on although screening said reject (forced run); "
    "the tender would normally have stopped at screening.",
    "forced_filter_fail": "The hard filter rule failed ({suffix}); this is a forced diagnostic "
    "run, not a passing filter.",
}

SOURCE_WORD = {"slide": "slide", "sheet": "sheet", "section": "section"}

FIT_LABEL = {
    "scope_match": "Scope match with core capabilities",
    "win_probability": "Win probability",
    "references": "Strength of references / track record",
    "commercial": "Commercial attractiveness",
    "capacity_timing": "Capacity & timing",
    "contract_risk": "Contract & risk profile",
    "strategic_value": "Strategic value",
}
STATUS_LABEL = {
    "met": "✅ voldoet",
    "not_met": "❌ voldoet niet",
    "unclear": "⚠️ onzeker",
    "action_required": "⚠️ actie nodig",
}
COMMITMENT_NOTE = (
    "Check you can deliver this: nobody has checked these requirements against company "
    "evidence, and they do not change the recommendation."
)
LEVEL = {"high": "H", "medium": "M", "low": "L"}


def esc(value: object) -> str:
    """Escape text for a Markdown table cell."""
    text = str(value).replace("\\", "\\\\").replace("|", "\\|")
    return " ".join(text.split())


def source_tag(citation: Citation, tags: Mapping[int, str], page_kinds: Mapping[int, str]) -> str:
    tag = tags.get(citation.document_id, f"DOC-{citation.document_id}")
    word = SOURCE_WORD.get(page_kinds.get(citation.document_id, ""), "p.")
    place = f"{word} {citation.page}" if word != "p." else f"p.{citation.page}"
    if citation.verified is True:
        return f"[{tag} {place}]"
    return f"[{tag} {place}, niet geverifieerd]"


def limitation_sentence(code: str) -> str:
    base, _, suffix = code.partition(":")
    template = LIMITATION_TEXT.get(base)
    if template is None:
        return f"Unknown limitation: {code}."
    return template.format(suffix=suffix)


def _table(header: list[str], rows: Iterable[list[str]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    for row in rows:
        cells = [esc(c) if c else "" for c in row]
        out.append("| " + " | ".join(cells) + " |")
    return out


def _local(moment: datetime, with_time: bool = True) -> str:
    if moment.tzinfo is not None:
        moment = moment.astimezone(AMSTERDAM)
    return moment.strftime("%Y-%m-%d %H:%M") if with_time else moment.strftime("%Y-%m-%d")


def _money(value: Decimal) -> str:
    return f"EUR {value:,.0f}"


class _Ctx:
    def __init__(self, memo: Memo, page_kinds: Mapping[int, str]) -> None:
        self.tags = {d.document_id: d.tag for d in memo.documents_reviewed}
        self.page_kinds = {
            d.document_id: d.page_kind for d in memo.documents_reviewed if d.page_kind
        } | dict(page_kinds)

    def tag(self, citation: Citation | None) -> str:
        return source_tag(citation, self.tags, self.page_kinds) if citation else ""

    def tags_of(self, citations: Iterable[Citation]) -> str:
        return " ".join(self.tag(c) for c in citations)

    def kb(self, items: Iterable[KbEvidence]) -> str:
        return "; ".join(f"[KB {e.doc_slug}] {e.quote}" for e in items)


def _summary(memo: Memo, ctx: _Ctx) -> list[str]:
    t = memo.tender
    out = ["## 1. Summary", ""]
    out.append(f"**Advice (BLUF):** {RECOMMENDATION_LABEL[memo.recommendation]}. ")
    out[-1] += esc(memo.recommendation_reason)
    out.append("")
    lots = memo.lots
    value = (
        "; ".join(
            f"{lot.lot_identifier or 'lot'}: "
            + (_money(lot.estimated_value_eur) if lot.estimated_value_eur is not None else MISSING)
            + (f" (ceiling {_money(lot.ceiling_value_eur)})" if lot.ceiling_value_eur else "")
            for lot in lots
        )
        or MISSING
    )
    duration = (
        "; ".join(
            f"{lot.lot_identifier or 'lot'}: "
            + (f"{lot.duration_months} months" if lot.duration_months else MISSING)
            + (f" + {lot.extension_months} extension" if lot.extension_months else "")
            for lot in lots
        )
        or MISSING
    )
    value_cites = ctx.tags_of(c for lot in lots for c in lot.citations)
    time_cites = value_cites
    framework = {"none": "no", "single": "yes, single party", "multi": "yes, multi-party"}
    link = f"{t.title} · {t.tenderned_id or UNKNOWN} · {t.tenderned_url or UNKNOWN}"
    scope = "EU" if t.eu_procedure else ("national" if t.eu_procedure is False else UNKNOWN)
    rows = [
        ["Aanbestedende dienst", t.buyer_name, "[notice]", "[code] notice"],
        ["Title · TenderNed-kenmerk · link", link, "[TenderNed]", "[code] TenderNed"],
        ["What is being bought", memo.summary, "", "[copilot]"],
        [
            "Type opdracht · procedure",
            f"{t.main_nature or UNKNOWN} · {t.procedure_type or UNKNOWN}",
            "[notice]",
            "[code] notice",
        ],
        [
            "Europees / nationaal · CPV-codes",
            f"{scope} · {', '.join(t.cpv_codes)}",
            "[notice]",
            "[code] notice",
        ],
        ["Percelen we target", ", ".join(memo.target_lots) or MISSING, "", "[copilot]"],
        ["Geraamde waarde · plafondbedrag", value, value_cites, "[copilot]"],
        ["Looptijd + verlengingsopties", duration, time_cites, "[copilot]"],
        [
            "Raamovereenkomst? Single or multi-party",
            framework.get(memo.framework or "", MISSING),
            "",
            "[copilot]",
        ],
        ["Inschrijven via", t.documents_access, "[TenderNed]", "[code] TenderNed"],
        ["Incumbent (zittende partij)", "", "", "[human]"],
    ]
    out += _table(["Field", "Value", "Source", "Filled by"], rows)
    return out


def _deadlines(memo: Memo, ctx: _Ctx) -> list[str]:
    d = memo.deadlines
    date_only = "deadline_date_only" in memo.limitations

    def kdt(item) -> list[str]:
        if item is None:
            return [MISSING, ""]
        return [_local(item.value), ctx.tag(item.citation)]

    def kd(item) -> list[str]:
        if item is None:
            return [MISSING, ""]
        return [item.value.isoformat(), ctx.tag(item.citation)]

    published = _local(memo.tender.published_at, False) if memo.tender.published_at else MISSING
    if d.submission_deadline is None:
        closing = [UNKNOWN, ""]
    else:
        closing = [_local(d.submission_deadline, not date_only), API_TAG]
    qa = [
        [f"Publicatie NvI {i}", item.value.isoformat(), ctx.tag(item.citation), ""]
        for i, item in enumerate(d.qa_publications, 1)
    ] or [["Publicatie NvI 1, 2, …", MISSING, "", ""]]
    validity = (
        [d.tender_validity.text, ctx.tag(d.tender_validity.citation)]
        if d.tender_validity
        else [MISSING, ""]
    )
    rows = [
        ["Publicatie", published, "TenderNed API", ""],
        ["Deadline vragen (NvI)", *kdt(d.questions_deadline), ""],
        *qa,
        ["Sluiting inschrijving", *closing, ""],
        ["Presentatie / interview / demo", *kdt(d.presentation), ""],
        ["Site visit", *kdt(d.site_visit), ""],
        ["Voorlopige gunning", *kd(d.award_expected), ""],
        ["Alcatel-termijn eind", *kd(d.standstill_end), ""],
        ["Gestanddoeningstermijn", *validity, ""],
        ["Start opdracht", *kd(d.contract_start), ""],
        ["Internal: go/no-go · red team · sign-off", "", "", ""],
    ]
    out = ["## 2. Deadlines", ""]
    out += _table(["Moment", "Date & time", "Source", "Internal action / owner"], rows)
    return out


def _fit(memo: Memo, ctx: _Ctx) -> list[str]:
    fit = memo.fit
    rows = []
    for dim in fit.dimensions:
        if dim.scored_by == "copilot" and dim.score is None:
            score, why = MISSING, dim.rationale or ""
        else:
            score = "" if dim.score is None else str(dim.score)
            why = " ".join(
                x
                for x in (dim.rationale or "", ctx.tag(dim.citation), ctx.kb(dim.kb_evidence))
                if x
            )
        rows.append([FIT_LABEL[dim.name], f"{dim.weight_pct}%", f"[{dim.scored_by}]", score, why])
    if fit.total is not None:
        total = f"**{fit.total}/100**"
    else:
        total = f"**provisional {fit.provisional_min}–{fit.provisional_max}/100**"
    rows.append(["**Total**", "100%", "[code]", total, f"Confidence: {memo.confidence}"])
    out = ["## 3. Fit score (0–100)", ""]
    out += _table(["Dimension", "Weight", "Scored by", "1–5", "Rationale + source"], rows)
    return out


def _knockouts(memo: Memo, ctx: _Ctx) -> list[str]:
    rows = []
    for ko in memo.knockout_table:
        if ko.basis == "commitment":
            continue  # listed in section 4b
        closure = " ".join(
            x for x in (ko.gap or "", "" if ko.mitigation == "none" else ko.mitigation) if x
        )
        req = ko.requirement + (" (possibly disproportionate)" if ko.disproportionate else "")
        rows.append(
            [
                ko.requirement_id,
                req,
                ko.kind,
                " · ".join(x for x in (ko.proof or "", ko.proof_when or "") if x),
                STATUS_LABEL[ko.status],
                ctx.kb(ko.evidence) or MISSING,
                closure,
                ctx.tag(ko.tender_citation),
            ]
        )
    out = ["## 4. Knock-out table", ""]
    out += _table(
        [
            "#",
            "Requirement",
            "Type",
            "Proof & when",
            "Status",
            "Our evidence (KB)",
            "Gap closure · owner",
            "Source",
        ],
        rows,
    )
    return out


def _commitments(memo: Memo, ctx: _Ctx) -> list[str]:
    """Section 4b: commitments the bid must promise, apart from the formal steps in section 4."""
    rows = [
        [
            ko.requirement_id,
            ko.requirement + (" (possibly disproportionate)" if ko.disproportionate else ""),
            " · ".join(x for x in (ko.proof or "", ko.proof_when or "") if x),
            ctx.tag(ko.tender_citation),
        ]
        for ko in memo.knockout_table
        if ko.basis == "commitment"
    ]
    if not rows:
        return []
    out = ["## 4b. Commitments: check you can deliver this", "", COMMITMENT_NOTE, ""]
    return out + _table(["#", "Requirement", "Proof & when", "Source"], rows)


def _awards(memo: Memo, ctx: _Ctx) -> list[str]:
    rows = []
    for a in memo.award_table:
        weight = (f"{a.weight_pct:g}%" if a.weight_pct is not None else "") + (
            f" / {a.max_points:g} pts" if a.max_points is not None else ""
        )
        theme = " ".join(x for x in (a.win_theme or "", ctx.kb(a.evidence)) if x)
        rows.append(
            [
                f"{a.name} ({a.kind})",
                weight.strip() or MISSING,
                " ".join(x for x in (a.scoring_method or "", ctx.tag(a.citation)) if x),
                LEVEL.get(a.position or "", MISSING),
                theme,
                "",
            ]
        )
    out = ["## 5. Award-criteria strategy", ""]
    out.append(f"Gunningsmaatstaf: {memo.award_basis or MISSING}")
    out.append("")
    out += _table(
        [
            "Criterion",
            "Weight / max pts",
            "How it is scored",
            "Our position H/M/L",
            "Win theme + proof",
            "Owner",
        ],
        rows,
    )
    if memo.price_quality_tradeoff:
        out += ["", f"Quality-vs-price: {memo.price_quality_tradeoff}"]
    return out


def _risks(memo: Memo, ctx: _Ctx) -> list[str]:
    rows = [
        [
            r.risk_id,
            r.text,
            r.category,
            LEVEL[r.likelihood],
            LEVEL[r.impact],
            r.mitigation,
            ctx.tag(r.citation) or "—",
        ]
        for r in memo.risks
    ]
    out = ["## 6. Risks and gaps", ""]
    out += _table(
        ["#", "Risk / gap", "Category", "Likelihood", "Impact", "Mitigation", "Source"], rows
    )
    return out


def _questions(memo: Memo, ctx: _Ctx) -> list[str]:
    rows = [
        [
            q.question_id,
            q.question + (" " + ctx.tag(q.citation) if q.citation else ""),
            q.purpose,
            ", ".join(q.linked_to),
            LEVEL[q.priority],
        ]
        for q in memo.questions_for_qa
    ]
    out = ["## 7. Questions for the Nota van Inlichtingen", ""]
    out += _table(["#", "Question", "Purpose", "Linked to", "Priority"], rows)
    return out


def _decision(memo: Memo, ctx: _Ctx) -> list[str]:
    out = ["## 8. Recommendation and citations", ""]
    out.append(f"**Decision:** {RECOMMENDATION_LABEL[memo.recommendation]}")
    out.append(
        f"- **Why:** {' '.join(esc(r) for r in memo.reasons) or esc(memo.recommendation_reason)}"
    )
    if memo.recommendation == "bid_conditional":
        out.append(f"- **Conditions:** {' '.join(esc(c) for c in memo.conditions) or MISSING}")
    nvi = [ctx.tags[i] for i in memo.reflects_qa_document_ids if i in ctx.tags]
    out.append(f"- **Reflects Nota('s) van Inlichtingen:** {', '.join(nvi) or MISSING}")
    out.append("- **Bid investment:** ")
    out.append("- **Decision owner · date:** ")
    out.append(f"- **Confidence:** {memo.confidence}")
    out.append("")
    out.append("**Documents reviewed**")
    out.append("")
    rows = [
        [
            d.tag,
            f"{d.filename} (id {d.document_id})",
            d.published_at.isoformat() if d.published_at else "",
        ]
        for d in memo.documents_reviewed
    ]
    out += _table(["ID", "Document", "Version / date"], rows)
    if memo.limitations:
        out += ["", "**Limitations**", ""]
        out += [f"- {esc(limitation_sentence(code))}" for code in memo.limitations]
    return out


def render_markdown(memo: Memo, page_kinds: Mapping[int, str] | None = None) -> str:
    """Render sections 1-8. Places are named from `documents_reviewed[].page_kind`.

    `page_kinds` (document ID to page_kind) overrides it, for memos stored before the field existed.
    """
    ctx = _Ctx(memo, page_kinds or {})
    title = memo.tender.title
    parts = [
        [f"# Bid/No-Bid Memo — {esc(title)}", ""],
        _summary(memo, ctx),
        _deadlines(memo, ctx),
        _fit(memo, ctx),
        _knockouts(memo, ctx),
        _commitments(memo, ctx),
        _awards(memo, ctx),
        _risks(memo, ctx),
        _questions(memo, ctx),
        _decision(memo, ctx),
    ]
    return "\n\n".join("\n".join(p) for p in parts if p) + "\n"


__all__ = [
    "LIMITATION_TEXT",
    "RECOMMENDATION_LABEL",
    "limitation_sentence",
    "render_markdown",
    "source_tag",
]
