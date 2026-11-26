"""Extraction part 2: reduce input, post-processing by code, and the whole step."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import pipeline.extract as extract_module
from evals.snapshot import load_tender, open_snapshot
from ingest.parsing import AMSTERDAM
from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.providers.base import ProviderError
from llm.redact import Redactor
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.extract import (
    MapResult,
    Window,
    empty_output,
    extract,
    finish,
    is_empty,
    needs_review,
    reduce_blocks,
    select_documents,
)
from pipeline.inputs import document_tags
from pipeline.prompt_specs import prompt_refs
from pipeline.schemas import ExtractionOutput, ExtractionPartial
from tests.evals_stubs import TRUTH_CANARIES
from tests.fakes import CONTEXT, FakeProvider, http_error, reply
from tests.test_extract_map import FakeDoc, FakeDocs
from tests.test_schemas import citation, knockout, partial

ROOT = Path(__file__).resolve().parents[1]
PAGE_1 = "Geschiktheidseis: de inschrijver heeft een ISO 27001 certificaat."
PAGE_2 = "Eis 1: de inschrijver toont drie referentieopdrachten aan."


def finding(quote: str, doc: int = 9001, page: int = 1, **kw) -> dict:
    data = {k: v for k, v in knockout(**kw).items() if k != "requirement_id"}
    data["citation"] = citation(document_id=doc, page=page, quote=quote)
    return data


def final(**overrides) -> dict:
    return {**partial(), "documents_read": [], "documents_skipped": [], "warnings": [], **overrides}


def two_docs() -> FakeDocs:
    return FakeDocs(
        [
            FakeDoc(9001, "guideline", page_texts=[PAGE_1]),
            FakeDoc(9002, "requirements", page_texts=[PAGE_2]),
        ]
    )


def make_env(*script, redactor: Redactor | None = None):
    provider = FakeProvider(*script)
    log = MemoryCallLog()
    gateway = Gateway({"anthropic": provider}, log, sleep=lambda _s: None)
    env = StepEnv(
        gateway=gateway,
        model="claude-haiku-5-5",
        prompts=prompt_refs(),
        context=CONTEXT,
        redactor=redactor or Redactor(),
    )
    return env, provider, log


def part(**kw) -> dict:
    return partial(**kw)


MAP_1 = part(knockout_criteria=[finding(PAGE_1)])
MAP_2 = part(knockout_criteria=[finding(PAGE_2, doc=9002)])


def test_full_run_sets_what_code_owns() -> None:
    reduced = final(
        knockout_criteria=[
            {
                **knockout(
                    requirement_id="KO-07",
                    citation=citation(document_id=9001, page=1, quote=PAGE_1),
                )
            },
            {
                **knockout(
                    requirement_id="KO-02",
                    citation=citation(document_id=9002, page=1, quote=PAGE_2),
                )
            },
        ],
        documents_read=[999],
    )
    env, provider, log = make_env(reply(MAP_1), reply(MAP_2), reply(reduced))
    out = extract(two_docs(), env)
    assert [r.stage for r in log.records] == [
        "extraction_map",
        "extraction_map",
        "extraction_reduce",
    ]
    assert log.records[-1].prompt_name == "extract_reduce"
    assert out.documents_read == [9001, 9002] and out.documents_skipped == []
    assert [k.requirement_id for k in out.knockout_criteria] == ["KO-01", "KO-02"]
    # Renumbered in the model's output order, not sorted by the old IDs.
    assert [k.citation.document_id for k in out.knockout_criteria] == [9001, 9002]
    assert all(k.citation.verified for k in out.knockout_criteria)
    assert len(provider.requests) == 3


def test_reduce_input_labels_documents_and_no_verified_flags() -> None:
    doc = FakeDoc(9001, "guideline", page_texts=[PAGE_1, PAGE_2], published_at="2026-01-02")
    docs = FakeDocs([doc])
    selection = select_documents(docs)
    tags = document_tags(docs)
    flagged = finding(PAGE_1)
    flagged["citation"]["verified"] = True
    first = ExtractionPartial(**part(knockout_criteria=[flagged]))
    assert first.knockout_criteria[0].citation.verified is True
    win = Window(9001, "guideline", "LEIDRAAD", tuple(doc.pages[:1]))
    win2 = Window(9001, "guideline", "LEIDRAAD", tuple(doc.pages[1:]))
    empty = ExtractionPartial(**part())
    results = [
        MapResult(win, first, None),
        MapResult(win2, empty, None),
        MapResult(win2, None, "x"),
    ]
    blocks = reduce_blocks(selection, tags, results)
    assert [b.label for b in blocks] == ["documents", "partial doc:9001 pages:1-1"]
    assert json.loads(blocks[0].text) == [
        {"document_id": 9001, "doc_type": "guideline", "published": "2026-01-02", "tag": "LEIDRAAD"}
    ]
    assert "verified" not in blocks[1].text
    assert PAGE_1 in blocks[1].text


def test_all_partials_empty_means_no_reduce_call() -> None:
    env, provider, _ = make_env(reply(part()), reply(part()))
    out = extract(two_docs(), env)
    assert len(provider.requests) == 2
    assert out.warnings == ["no_findings"]
    assert out.documents_read == [9001, 9002]


def test_a_map_failure_is_carried_into_the_warnings() -> None:
    env, _, _ = make_env(reply("bad"), reply("bad"), reply(MAP_2), reply(final()))
    out = extract(two_docs(), env)
    assert "map_failed:9001:1-1" in out.warnings


def test_only_failed_maps_give_no_findings_with_their_warnings() -> None:
    env, _, _ = make_env(reply("bad"), reply("bad"), reply(part()))
    out = extract(two_docs(), env)
    assert out.warnings == ["map_failed:9001:1-1", "no_findings"]


def test_over_the_limit_reads_the_prefix_and_flags_review(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract_module, "EXTRACT_MAX_KEY_CHARS", len(PAGE_1) + 5)
    reduced = final(
        knockout_criteria=[knockout(citation=citation(document_id=9001, page=1, quote=PAGE_1))]
    )
    env, provider, log = make_env(reply(MAP_1), reply(reduced))
    out = extract(two_docs(), env)
    assert [r.stage for r in log.records] == ["extraction_map", "extraction_reduce"]
    assert out.documents_read == [9001] and out.documents_skipped == [9002]
    assert "token_budget_reached:9002" in out.warnings
    assert needs_review(out)
    assert PAGE_2 not in provider.sent_text()


def test_needs_review_uses_a_prefix_match() -> None:
    sel = select_documents(two_docs())
    assert needs_review(empty_output(sel, ["token_budget_reached"]))
    assert needs_review(empty_output(sel, ["token_budget_reached:9003,9002"]))
    assert not needs_review(empty_output(sel, ["token_budget_reachedX", "no_findings"]))


def test_only_scanned_key_documents_make_no_call() -> None:
    docs = FakeDocs([FakeDoc(9001, "guideline", extraction_status="scanned", page_texts=[""])])
    env, provider, _ = make_env()
    out = extract(docs, env)
    assert provider.requests == []
    assert "key_document_unreadable:9001:scanned" in out.warnings
    assert out.documents_read == [] and out.documents_skipped == [9001]


def test_is_empty() -> None:
    assert is_empty(ExtractionPartial(**part()))
    assert not is_empty(ExtractionPartial(**part(framework="single")))
    assert not is_empty(ExtractionPartial(**MAP_1))
    dates = part()
    dates["key_dates"]["tender_validity"] = {"text": "90 dagen", "citation": citation(quote=PAGE_1)}
    assert not is_empty(ExtractionPartial(**dates))


# --- citations -----------------------------------------------------------------


def run_finish(output: dict, results: list[MapResult], docs: FakeDocs | None = None):
    docs = docs or two_docs()
    from pipeline.inputs import page_lookup

    return finish(
        ExtractionOutput(**output),
        selection=select_documents(docs),
        results=results,
        pages=page_lookup(docs),
        redactor=Redactor(),
    )


def kept(findings: list[dict]) -> list[MapResult]:
    window = Window(9001, "guideline", "LEIDRAAD", (PageText(9001, 1, PAGE_1),))
    return [MapResult(window, ExtractionPartial(**part(knockout_criteria=findings)), None)]


def test_a_copied_citation_on_the_page_is_verified() -> None:
    out = run_finish(
        final(
            knockout_criteria=[knockout(citation=citation(document_id=9001, page=1, quote=PAGE_1))]
        ),
        kept([finding(PAGE_1)]),
    )
    assert out.knockout_criteria[0].citation.verified is True


def test_a_quote_on_the_page_but_in_no_partial_is_not_verified() -> None:
    other = "de inschrijver heeft een ISO 27001"
    out = run_finish(
        final(
            knockout_criteria=[knockout(citation=citation(document_id=9001, page=1, quote=other))]
        ),
        kept([finding(PAGE_1)]),
    )
    assert other in PAGE_1
    assert out.knockout_criteria[0].citation.verified is False


def test_a_partial_citation_not_on_the_page_is_not_verified() -> None:
    wrong = "Dit staat nergens op de pagina."
    out = run_finish(
        final(
            knockout_criteria=[knockout(citation=citation(document_id=9001, page=1, quote=wrong))]
        ),
        kept([finding(wrong)]),
    )
    assert out.knockout_criteria[0].citation.verified is False


# --- dates ---------------------------------------------------------------------


def dated(value: str, field: str = "submission_deadline") -> dict:
    return {
        "value": value,
        "citation": citation(document_id=9001, page=1, quote=PAGE_1),
    }


def test_naive_times_become_amsterdam_time() -> None:
    out = run_finish(final(), [])
    assert out.key_dates.submission_deadline is None
    reduced = final()
    reduced["key_dates"]["submission_deadline"] = dated("2027-03-12T12:00:00")
    out = run_finish(reduced, [])
    value = out.key_dates.submission_deadline.value  # type: ignore[union-attr]
    assert value.tzinfo is not None and value.utcoffset() == AMSTERDAM.utcoffset(
        value.replace(tzinfo=None)
    )
    assert (value.hour, value.minute) == (12, 0)
    assert not any(w.startswith("no_time") for w in out.warnings)


def test_midnight_is_flagged_and_aware_values_are_converted() -> None:
    reduced = final()
    reduced["key_dates"]["submission_deadline"] = dated("2027-03-12T00:00:00")
    reduced["key_dates"]["questions_deadline"] = dated("2027-03-01T11:00:00+00:00")
    out = run_finish(reduced, [])
    assert "no_time:submission_deadline" in out.warnings
    questions = out.key_dates.questions_deadline.value  # type: ignore[union-attr]
    assert questions == datetime(2027, 3, 1, 11, tzinfo=UTC)
    assert questions.hour == 12  # Amsterdam is UTC+1 in March


def test_warnings_are_merged_without_duplicates() -> None:
    window = Window(9001, "guideline", "LEIDRAAD", (PageText(9001, 1, PAGE_1),))
    out = run_finish(
        final(warnings=["model note", "map_failed:9001:1-1"]),
        [MapResult(window, None, "map_failed:9001:1-1")],
    )
    assert out.warnings == ["model note", "map_failed:9001:1-1"]


def test_ko_numbers_go_past_99() -> None:
    items = [
        knockout(requirement_id="KO-01", citation=citation(document_id=9001, page=1, quote=PAGE_1))
    ] * 101
    out = run_finish(final(knockout_criteria=items), [])
    assert out.knockout_criteria[98].requirement_id == "KO-99"
    assert out.knockout_criteria[99].requirement_id == "KO-100"


def test_a_provider_error_in_reduce_is_raised() -> None:
    env, _, _ = make_env(reply(MAP_1), reply(MAP_2), http_error(400))
    with pytest.raises(ProviderError):
        extract(two_docs(), env)


# --- the eval fixture tender ---------------------------------------------------


def test_fixture_tender_9001_keeps_contact_data_out() -> None:
    snapshot = open_snapshot(ROOT / "tests/fixtures/evals/snapshot")
    tender = load_tender(snapshot, 9001)
    quote = "PAGINAKANARIE Geschiktheidseisen."
    reduced = final(
        knockout_criteria=[knockout(citation=citation(document_id=1, page=2, quote=quote))]
    )
    env, provider, log = make_env(
        reply(part(knockout_criteria=[finding(quote, doc=1, page=2)])),
        reply(part()),
        reply(reduced),
        redactor=Redactor(tender.contact_names),
    )
    out = extract(tender.docs, env)
    assert [r.stage for r in log.records] == [
        "extraction_map",
        "extraction_map",
        "extraction_reduce",
    ]
    assert len(provider.requests) == 3
    sent = provider.sent_text()
    assert "Kanariepiet" not in sent and "inkoop@kanariestad.example" not in sent
    for canary in TRUTH_CANARIES:
        assert canary not in sent
    assert "PAGINAKANARIE" in sent
    assert out.knockout_criteria[0].citation.verified is True
    assert out.documents_read == [1, 2]


def test_reduce_uses_32000_output_tokens_and_so_streams() -> None:
    reduced = final(documents_read=[])
    env, provider, _ = make_env(reply(MAP_1), reply(MAP_2), reply(reduced))
    extract(two_docs(), env)
    assert extract_module.REDUCE_MAX_TOKENS == 32_000
    reduce_request = provider.requests[-1]
    assert reduce_request.max_tokens == 32_000
    assert reduce_request.stream is True  # above the 4,000-token streaming limit
    assert [r.max_tokens for r in provider.requests[:-1]] == [extract_module.MAP_MAX_TOKENS] * 2
