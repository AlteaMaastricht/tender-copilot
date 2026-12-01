"""The file-based company KB and the memo pre-fetch."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.fakes import FakeBackend
from pipeline.kb_prefetch import FACT_TOPICS, MEMO_KB_DOC_TYPES, prefetch_kb
from rag.kb import KbError, kb_version, load_kb

ROOT = Path(__file__).resolve().parents[1]


def doc(
    slug: str, doc_type: str = "profile", facts: str = "", body: str = "Body.", extra: str = ""
):
    return (
        f'+++\ndoc_slug = "{slug}"\ndoc_type = "{doc_type}"\ntitle = "T {slug}"\n'
        f'language = "en"\n{extra}\n{facts}+++\n{body}\n'
    )


def fact(topic: str, quote: str, value: str = "1") -> str:
    return f'[[facts]]\ntopic = "{topic}"\nvalue = {value}\nquote = "{quote}"\n\n'


def write(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def test_passages_and_ids_in_file_order(tmp_path: Path) -> None:
    write(tmp_path, "b.md", doc("b", body="Intro.\n\n## Part\nMore text."))
    write(tmp_path, "a.md", doc("a", body="Only passage."))
    kb = load_kb(tmp_path)
    found = kb.passages()
    assert [(p.kb_id, p.doc_slug, p.chunk_index) for p in found] == [
        (1, "a", 0),
        (2, "b", 0),
        (3, "b", 1),
    ]
    assert found[2].text == "## Part\nMore text."
    assert [p.kb_id for p in kb.passages(["profile"])] == [1, 2, 3]
    assert kb.passages(["cv"]) == []


def test_a_fact_gets_the_passage_that_holds_its_quote(tmp_path: Path) -> None:
    facts = fact("headcount", "forty people", "40")
    write(tmp_path, "a.md", doc("a", facts=facts, body="Intro.\n\n## Staff\nWe have forty people."))
    result = load_kb(tmp_path).facts(["headcount"])
    assert result["headcount"]["kb_id"] == 2
    assert result["headcount"]["value"] == 40
    assert result["headcount"]["text"] == "## Staff\nWe have forty people."


@pytest.mark.parametrize("body", ["Nothing here.", "The quote.\n\n## Again\nThe quote."])
def test_a_quote_not_found_or_found_twice_is_an_error(tmp_path: Path, body: str) -> None:
    write(tmp_path, "a.md", doc("a", facts=fact("headcount", "The quote.", "1"), body=body))
    with pytest.raises(KbError, match=r"a\.md"):
        load_kb(tmp_path)


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("a.md", doc("a", doc_type="memo")),
        ("a.md", doc("other")),
        ("a.md", "No front matter here.\n"),
        ("a.md", doc("a", facts=fact("weather", "Body.", "1"))),
        ("a.md", doc("a", extra='draft = "yes"')),
        ("a.md", doc("a", extra="facts = [1]")),
        ("a.md", doc("a", extra='facts = ["x"]')),
        ("a.md", doc("a", facts=fact("turnover", "Body.", "1") + fact("turnover", "Body.", "2"))),
    ],
)
def test_bad_files_are_errors(tmp_path: Path, name: str, text: str) -> None:
    write(tmp_path, name, text)
    with pytest.raises(KbError, match=name.replace(".", r"\.")):
        load_kb(tmp_path)


@pytest.mark.parametrize("value", ['"x"', "5"])
def test_facts_that_are_not_a_list_are_refused_with_that_message(
    tmp_path: Path, value: str
) -> None:
    write(tmp_path, "a.md", doc("a", extra=f"facts = {value}"))
    with pytest.raises(KbError, match="'facts' must be a list of"):
        load_kb(tmp_path)


@pytest.mark.parametrize("value", ["[1]", '["x"]'])
def test_a_list_of_non_tables_is_refused_per_fact(tmp_path: Path, value: str) -> None:
    write(tmp_path, "a.md", doc("a", extra=f"facts = {value}"))
    with pytest.raises(KbError, match="each fact must be a"):
        load_kb(tmp_path)


def test_a_missing_folder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(KbError):
        load_kb(tmp_path / "nope")


def test_facts_shape_and_absent_topics(tmp_path: Path) -> None:
    facts = (
        fact("turnover", "EUR 6M", "6")
        + fact("certifications", "ISO 27001", "{name = 'ISO 27001'}")
        + fact("certifications", "ISO 9001", "{name = 'ISO 9001'}")
    )
    write(tmp_path, "a.md", doc("a", facts=facts, body="EUR 6M\n\n## C\nISO 27001 and ISO 9001"))
    result = load_kb(tmp_path).facts(["turnover", "certifications", "headcount"])
    assert set(result) == {"turnover", "certifications"}
    assert isinstance(result["turnover"], dict)
    assert [f["value"]["name"] for f in result["certifications"]] == ["ISO 27001", "ISO 9001"]


def test_the_facts_shape_equals_the_fake_backend_shape() -> None:
    fake = FakeBackend().get_company_facts(list(FACT_TOPICS))
    real = load_kb(ROOT / "kb").facts(list(FACT_TOPICS))
    assert set(real) == set(fake)
    for topic, expected in fake.items():
        assert type(real[topic]) is type(expected)
        entry = expected[0] if isinstance(expected, list) else expected
        got = real[topic][0] if isinstance(real[topic], list) else real[topic]
        assert set(got) == set(entry)
        assert isinstance(got["kb_id"], int) and isinstance(got["text"], str)


def test_kb_version_follows_content_not_listing_order(tmp_path: Path) -> None:
    write(tmp_path, "a.md", doc("a"))
    write(tmp_path, "b.md", doc("b"))
    first = kb_version(tmp_path)
    assert load_kb(tmp_path).kb_version == first
    write(tmp_path, "b.md", doc("b", body="Body!"))
    assert kb_version(tmp_path) != first
    write(tmp_path, "b.md", doc("b"))
    assert kb_version(tmp_path) == first


def test_the_draft_flag_defaults_to_false_and_is_covered_by_the_version(tmp_path: Path) -> None:
    write(tmp_path, "a.md", doc("a"))
    plain = load_kb(tmp_path)
    assert [p.draft for p in plain.passages()] == [False]
    write(tmp_path, "a.md", doc("a", extra="draft = true"))
    drafted = load_kb(tmp_path)
    assert [p.draft for p in drafted.passages()] == [True]
    assert drafted.kb_version != plain.kb_version


# --- pre-fetch -----------------------------------------------------------------


def test_prefetch_has_no_cv_and_follows_type_order(tmp_path: Path) -> None:
    for slug, kind in [("a", "cv"), ("b", "policy"), ("c", "reference"), ("d", "profile")]:
        write(tmp_path, f"{slug}.md", doc(slug, kind, body=f"text {slug}"))
    result = prefetch_kb(load_kb(tmp_path))
    assert [p.doc_type for p in result.passages] == ["profile", "reference", "policy"]
    assert result.block.label == "company_kb" and result.dropped == 0
    data = json.loads(result.block.text)
    assert [p["doc_slug"] for p in data["passages"]] == ["d", "c", "b"]
    assert "text a" not in result.block.text
    assert "cv" not in MEMO_KB_DOC_TYPES


def test_a_fact_declared_in_a_cv_file_stays_out_of_the_prefetch(tmp_path: Path) -> None:
    write(
        tmp_path,
        "cv-x.md",
        doc(
            "cv-x", "cv", facts=fact("headcount", "Jan Voorbeeld", "1"), body="Jan Voorbeeld, lead."
        ),
    )
    write(tmp_path, "p.md", doc("p", facts=fact("turnover", "EUR 6M", "6"), body="EUR 6M"))
    kb = load_kb(tmp_path)
    assert "headcount" in kb.facts(["headcount"])  # get_company_facts is unchanged
    result = prefetch_kb(kb)
    assert "Jan Voorbeeld" not in result.block.text
    assert set(json.loads(result.block.text)["facts"]) == {"turnover"}


def test_prefetch_cap_keeps_whole_passages_only(tmp_path: Path) -> None:
    write(tmp_path, "a.md", doc("a", body="x" * 30))
    write(tmp_path, "b.md", doc("b", body="y" * 5))
    result = prefetch_kb(load_kb(tmp_path), max_chars=10)
    assert result.passages == () and result.dropped == 2
    assert json.loads(result.block.text)["passages"] == []
    wide = prefetch_kb(load_kb(tmp_path), max_chars=35)
    assert [p.doc_slug for p in wide.passages] == ["a", "b"] and wide.dropped == 0


# --- the reviewed KB ------------------------------------------------------------


def test_the_reviewed_kb_loads_and_no_file_is_a_draft() -> None:
    kb = load_kb(ROOT / "kb")
    assert kb.passages() and not any(p.draft for p in kb.passages())
    assert len({p.doc_slug for p in kb.passages()}) == 18
    assert {p.doc_slug for p in kb.passages() if p.language == "nl"} == {
        "policy-bid",
        "reference-rivierwaarde",
    }
    assert {p.doc_type for p in kb.passages()} >= {
        "profile", "certification", "reference", "cv", "policy", "insurance", "financial"
    }  # fmt: skip
    facts = kb.facts(FACT_TOPICS)
    assert set(facts) == set(FACT_TOPICS)
    assert len(facts["references"]) == 6 and len(facts["certifications"]) == 5
    assert facts["turnover"]["value"]["annual_eur"] == 6_000_000


def test_legal_status_comes_from_the_compliance_documents_file() -> None:
    fact = load_kb(ROOT / "kb").facts(FACT_TOPICS)["legal_status"]
    assert fact["doc_slug"] == "compliance-documents"
    assert "Gedragsverklaring Aanbesteden" in fact["text"]


def test_cv_passages_are_not_prefetched_from_the_kb() -> None:
    result = prefetch_kb(load_kb(ROOT / "kb"))
    assert result.dropped == 0 and result.passages
    assert all(p.doc_type != "cv" for p in result.passages)
    assert "Sanne de Vries" not in result.block.text


def test_fact_keys_hold_a_financial_fact_and_no_cv_fact(tmp_path: Path) -> None:
    write(
        tmp_path, "cv-x.md", doc("cv-x", "cv", facts=fact("headcount", "Jan V", "1"), body="Jan V")
    )
    write(
        tmp_path,
        "fin.md",
        doc("fin", "financial", facts=fact("turnover", "EUR 6M", "6"), body="EUR 6M turnover"),
    )
    write(tmp_path, "p.md", doc("p", body="Profile text."))
    kb = load_kb(tmp_path)
    result = prefetch_kb(kb)
    fin_id = kb.facts(["turnover"])["turnover"]["kb_id"]
    cv_id = kb.facts(["headcount"])["headcount"]["kb_id"]
    assert result.fact_keys == {(fin_id, "fin")}
    assert (cv_id, "cv-x") not in result.evidence_keys()
    # The financial passage is not a memo passage type, so only its fact makes it citable.
    assert [p.doc_slug for p in result.passages] == ["p"]
    passage_keys = {(p.kb_id, p.doc_slug) for p in result.passages}
    assert result.evidence_keys() == passage_keys | result.fact_keys
