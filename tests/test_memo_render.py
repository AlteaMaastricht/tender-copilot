"""Memo rendering (database.md B7). A synthetic memo built by the pipeline with fakes."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal
from inspect import getsource
from pathlib import Path

import pytest

import pipeline.memo_build as memo_build
from ingest.parsing import AMSTERDAM
from pipeline.memo_input import HumanScores
from pipeline.memo_render import (
    LIMITATION_TEXT,
    RECOMMENDATION_LABEL,
    limitation_sentence,
    render_markdown,
    source_tag,
)
from pipeline.schemas import Citation
from tests.fakes import reply
from tests.test_memo_build import DRAFT, Q_KO, REASON, cite, memo_case, run
from tests.test_schemas import knockout

HEADINGS = [
    "## 1. Summary",
    "## 2. Deadlines",
    "## 3. Fit score",
    "## 4. Knock-out table",
    "## 5. Award-criteria strategy",
    "## 6. Risks and gaps",
    "## 7. Questions for the Nota van Inlichtingen",
    "## 8. Recommendation and citations",
]


def build(tmp_path, **kw):
    result, _, _ = run(tmp_path, memo_case(**kw), reply(DRAFT), reply(REASON))
    return result.memo


def columns(line: str) -> int:
    return len(re.split(r"(?<!\\)\|", line.strip())) - 2


def test_full_memo_has_all_sections_in_order(tmp_path):
    memo = build(tmp_path, human=HumanScores(4, 4, 4))
    md = render_markdown(memo)
    positions = [md.index(h) for h in HEADINGS]
    assert positions == sorted(positions)
    assert RECOMMENDATION_LABEL[memo.recommendation] in md
    assert "[LEIDRAAD p.1]" in md and "[TenderNed API]" in md
    assert "2026-12-15 12:00" in md
    assert "Gemeente Voorbeeldstad" in md


def test_page_kind_words(tmp_path):
    c = Citation(document_id=1, page=3, quote="x" * 12, verified=True)
    assert source_tag(c, {1: "PvE"}, {1: "slide"}) == "[PvE slide 3]"
    assert source_tag(c, {1: "PvE"}, {1: "sheet"}) == "[PvE sheet 3]"
    assert source_tag(c, {1: "PvE"}, {1: "section"}) == "[PvE section 3]"
    assert source_tag(c, {1: "PvE"}, {1: "page"}) == "[PvE p.3]"


def test_unverified_citation_is_tagged():
    c = Citation(document_id=1, page=2, quote="x" * 12, verified=False)
    assert source_tag(c, {1: "NvI-1"}, {}) == "[NvI-1 p.2, niet geverifieerd]"
    assert source_tag(c.model_copy(update={"verified": None}), {}, {}).endswith(
        "niet geverifieerd]"
    )


def test_unverified_knockout_citation_in_the_table(tmp_path):
    memo = build(tmp_path)
    row = memo.knockout_table[0]
    bad = row.model_copy(
        update={"tender_citation": row.tender_citation.model_copy(update={"verified": False})}
    )
    memo = memo.model_copy(update={"knockout_table": [bad]})
    assert "niet geverifieerd" in render_markdown(memo)


def test_null_deadline_shows_unknown_and_missing_value(tmp_path):
    memo = build(tmp_path, closing=None)
    md = render_markdown(memo)
    assert re.search(r"Sluiting inschrijving \| unknown", md)
    assert "The closing date is unknown." in md
    assert "Niet gevonden in stukken" in md


def test_human_cells_stay_blank(tmp_path):
    lines = render_markdown(build(tmp_path)).splitlines()
    assert "- **Bid investment:** " in lines
    assert "- **Decision owner · date:** " in lines
    row = next(x for x in lines if x.startswith("| Internal: go/no-go"))
    assert [c.strip() for c in row.strip("|").split("|")][1:] == ["", "", ""]
    inc = next(x for x in lines if x.startswith("| Incumbent"))
    assert [c.strip() for c in inc.strip("|").split("|")] == [
        "Incumbent (zittende partij)",
        "",
        "",
        "[human]",
    ]


def test_filled_by_column_in_summary(tmp_path):
    md = render_markdown(build(tmp_path))
    assert "| Field | Value | Source | Filled by |" in md
    assert "| Aanbestedende dienst | Gemeente Voorbeeldstad | [notice] | [code] notice |" in md


def test_render_markdown_uses_page_kinds(tmp_path):
    memo = build(tmp_path)
    assert "[LEIDRAAD p.1]" in render_markdown(memo)
    md = render_markdown(memo, {1: "slide"})
    assert "[LEIDRAAD slide 1]" in md and "[LEIDRAAD p.1]" not in md


def test_page_kind_on_reviewed_document_drives_the_source_word(tmp_path):
    memo = build(tmp_path)
    assert all(d.page_kind == "page" for d in memo.documents_reviewed)
    reviewed = [d.model_copy(update={"page_kind": "slide"}) for d in memo.documents_reviewed]
    slides = memo.model_copy(update={"documents_reviewed": reviewed})
    md = render_markdown(slides)
    assert "[LEIDRAAD slide 1]" in md and "[LEIDRAAD p.1]" not in md
    # The explicit mapping still overrides, for memos stored before the field existed.
    assert "[LEIDRAAD sheet 1]" in render_markdown(slides, {1: "sheet"})


def test_page_kind_survives_a_json_round_trip(tmp_path):
    memo = build(tmp_path)
    reviewed = [d.model_copy(update={"page_kind": "section"}) for d in memo.documents_reviewed]
    memo = memo.model_copy(update={"documents_reviewed": reviewed})
    again = type(memo).model_validate_json(memo.model_dump_json())
    assert [d.page_kind for d in again.documents_reviewed] == ["section"] * len(reviewed)
    old = memo.model_dump(mode="json")
    for d in old["documents_reviewed"]:
        del d["page_kind"]
    assert type(memo).model_validate(old).documents_reviewed[0].page_kind is None


def test_human_score_shows_only_when_the_memo_holds_it(tmp_path):
    def row(md):
        return next(x for x in md.splitlines() if x.startswith("| Win probability"))

    blank = row(render_markdown(build(tmp_path)))
    assert blank.split("|")[4].strip() == ""
    scored = row(render_markdown(build(tmp_path, human=HumanScores(4, 2, 3))))
    assert scored.split("|")[4].strip() == "4"


def _row(md: str, start: str) -> str:
    return next(x for x in md.splitlines() if x.startswith(start))


def test_every_lot_is_rendered_and_a_missing_value_is_not_found(tmp_path):
    memo = build(tmp_path)
    first = memo.lots[0].model_copy(
        update={
            "lot_identifier": "LOT-0001",
            "estimated_value_eur": Decimal("1000"),
            "duration_months": 24,
            "extension_months": None,
        }
    )
    second = first.model_copy(
        update={
            "lot_identifier": "LOT-0002",
            "estimated_value_eur": None,
            "ceiling_value_eur": None,
            "duration_months": None,
            "extension_months": None,
        }
    )
    md = render_markdown(memo.model_copy(update={"lots": [first, second]}))
    value, term = _row(md, "| Geraamde waarde"), _row(md, "| Looptijd")
    assert "LOT-0001: EUR 1,000" in value and "LOT-0002: *Niet gevonden in stukken*" in value
    assert "LOT-0001: 24 months" in term and "LOT-0002: *Niet gevonden in stukken*" in term
    assert "?" not in value and "?" not in term


def test_a_lot_with_only_an_extension_and_a_lot_with_neither(tmp_path):
    memo = build(tmp_path)
    lot = memo.lots[0].model_copy(
        update={
            "estimated_value_eur": None,
            "ceiling_value_eur": None,
            "duration_months": None,
            "extension_months": 12,
        }
    )
    md = render_markdown(memo.model_copy(update={"lots": [lot]}))
    term = _row(md, "| Looptijd")
    assert "Niet gevonden in stukken" in term and "12 extension" in term and "?" not in term
    assert "Niet gevonden in stukken" in _row(md, "| Geraamde waarde")
    both = lot.model_copy(update={"extension_months": None})
    md = render_markdown(memo.model_copy(update={"lots": [both]}))
    assert "Niet gevonden in stukken" in _row(md, "| Looptijd")


def test_reflected_nvi_is_stated(tmp_path):
    memo = build(tmp_path)
    doc = memo.documents_reviewed[0]
    md = render_markdown(memo.model_copy(update={"reflects_qa_document_ids": [doc.document_id]}))
    assert f"**Reflects Nota('s) van Inlichtingen:** {doc.tag}" in md
    assert "van Inlichtingen:** *Niet gevonden in stukken*" in render_markdown(memo)


def test_pipe_and_newline_do_not_break_tables(tmp_path):
    memo = build(tmp_path)
    memo = memo.model_copy(
        update={
            "summary": "a | b\nc",
            "knockout_table": [
                memo.knockout_table[0].model_copy(update={"requirement": "x | y\nz"})
            ],
        }
    )
    lines = render_markdown(memo).splitlines()
    block: list[str] = []
    for line in [*lines, ""]:
        if line.startswith("|"):
            block.append(line)
            continue
        if block:
            assert {columns(x) for x in block} == {columns(block[0])}, block[0]
        block = []
    assert "x \\| y z" in "\n".join(lines)


def test_deadline_date_only_hides_time(tmp_path):
    from pipeline.memo_build import Closing

    closing = Closing(moment=datetime(2026, 12, 15, tzinfo=AMSTERDAM), has_time=False)
    md = render_markdown(build(tmp_path, closing=closing))
    assert "2026-12-15 00:00" not in md and "2026-12-15 | [TenderNed API]" in md


# --- limitation codes -----------------------------------------------------------


def emitted_codes() -> set[str]:
    src = getsource(memo_build)
    plain = set(re.findall(r'limitations(?:_late)?(?:\.append\(| = \[| \+= \[)\s*"([a-z_]+)"', src))
    plain |= set(re.findall(r'limitations(?:_late)?\.append\("([a-z_]+)"\)', src))
    prefixed = set(re.findall(r'f"([a-z_]+):\{', src))
    return plain | prefixed


def pd8_codes() -> set[str]:
    text = (Path(__file__).resolve().parent.parent / "docs/plans/pipeline.md").read_text()
    line = next(x for x in text.splitlines() if x.startswith("| PD8 |"))
    return {m.split(":")[0] for m in re.findall(r"`([a-z_]+(?::<[a-z]+>)?)`", line)}


def test_every_emitted_and_planned_code_has_a_sentence():
    emitted = emitted_codes()
    assert {
        "documents_not_accessible",
        "draft_not_written",
        "reason_not_written",
        "kb_cut",
        "citations_unverified",
        "filter_unknown",
        "deadline_unknown",
        "deadline_date_only",
        "deadline_differs_from_documents",
        "extraction_warning",
    } <= emitted
    assert not emitted - set(LIMITATION_TEXT)
    planned = pd8_codes()
    assert "deadline_unknown" in planned
    assert not planned - set(LIMITATION_TEXT)


@pytest.mark.parametrize(
    ("code", "text"),
    [
        ("filter_unknown:country", "The country rule could not be checked: country."),
        (
            "extraction_warning:token_budget_reached:9003,9002",
            "Extraction warning on a key document: token_budget_reached:9003,9002.",
        ),
    ],
)
def test_suffix_codes_keep_the_suffix(code, text):
    assert limitation_sentence(code) == text


def test_unknown_code_is_shown_not_dropped():
    assert "weird" in limitation_sentence("weird")


def test_forced_run_codes_have_sentences():
    from pipeline.memo_render import limitation_sentence

    for code in (
        "forced_after_filter",
        "forced_after_screening",
        "forced_filter_fail:value:below_50k",
    ):
        assert "Unknown limitation" not in limitation_sentence(code)


def test_commitments_have_their_own_section_apart_from_formal_rows(tmp_path):
    criteria = [
        knockout(citation=cite(Q_KO), kind="minimum_requirement", category="other", proof=None),
        knockout(requirement_id="KO-02", citation=cite(Q_KO), kind="formal"),
    ]
    memo = build(tmp_path, knockouts=criteria, matches=[])
    md = render_markdown(memo)
    section4 = md[md.index("## 4. Knock-out table") : md.index("## 4b.")]
    section4b = md[md.index("## 4b.") : md.index("## 5.")]
    assert "| KO-02 " in section4 and "actie nodig" in _row(section4, "| KO-02 ")
    assert "| KO-01 " not in section4
    assert "Check you can deliver this" in section4b and "| KO-01 " in section4b
    assert "| KO-02 " not in section4b and "formal" not in section4b.lower()
    assert "actie nodig" not in section4b
    assert md.index("## 4. ") < md.index("## 4b.") < md.index("## 5.")
    assert "1 requirements are commitments the bid must promise" in md


def test_memo_without_commitments_has_no_commitment_section(tmp_path):
    md = render_markdown(build(tmp_path))
    assert "## 4b." not in md and "Check you can deliver this" not in md
