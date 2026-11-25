"""Extraction part 1: document selection with the budget, windows and the map calls."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import pytest

from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.providers.base import ProviderError
from llm.redact import Redactor
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.extract import (
    DOC_TYPE_OTHER_RANK,
    EXTRACT_MAX_KEY_CHARS,
    MAP_WINDOW_CHARS,
    MapResult,
    Selection,
    Window,
    key_chars,
    map_blocks,
    map_window,
    select_documents,
    windows,
)
from pipeline.prompt_specs import company_sections, prompt_refs
from tests.fakes import CONTEXT, FakeProvider, http_error, reply
from tests.test_schemas import partial


@dataclass
class FakeDoc:
    document_id: int
    doc_type: str
    chars: int = 100
    is_current: bool = True
    published_at: str | None = None
    extraction_status: str = "ok"
    filename: str = "f.pdf"
    page_kind: str | None = "text"
    language: str | None = "nl"
    page_texts: list[str] | None = None
    pages: tuple[PageText, ...] = field(init=False)

    def __post_init__(self) -> None:
        texts = self.page_texts if self.page_texts is not None else ["x" * self.chars]
        self.pages = tuple(PageText(self.document_id, n, t) for n, t in enumerate(texts, 1))


@dataclass
class FakeDocs:
    documents: list[FakeDoc]
    tender_id: int = 9001
    documents_access: str = "tenderned"


def select(*docs: FakeDoc, max_chars: int = 1_000) -> Selection:
    return select_documents(FakeDocs(list(docs)), max_chars)


def ids(selection: Selection) -> list[int]:
    return [d.document_id for d in selection.read]


# --- selection -----------------------------------------------------------------


def test_selection_reads_key_documents_in_reading_order() -> None:
    sel = select(
        FakeDoc(9006, "qa", published_at="2026-05-02"),
        FakeDoc(9005, "qa", published_at="2026-05-01", is_current=False),  # still read
        FakeDoc(9002, "requirements"),
        FakeDoc(9001, "guideline"),
        FakeDoc(9003, "guideline", is_current=False),  # superseded: neither read nor skipped
        FakeDoc(9004, "requirements", extraction_status="scanned", page_texts=[""]),
        FakeDoc(9007, "annex"),
        FakeDoc(9008, "notice"),
    )
    assert ids(sel) == [9001, 9002, 9005, 9006]
    assert sel.skipped == (9004,)
    assert sel.warnings == ("key_document_unreadable:9004:scanned",)


def test_qa_reading_order_is_oldest_first_with_ties_by_id() -> None:
    sel = select(
        FakeDoc(9004, "qa", published_at="2026-05-02"),
        FakeDoc(9003, "qa", published_at="2026-05-02"),
        FakeDoc(9002, "qa", published_at="2026-04-01"),
        FakeDoc(9001, "guideline"),
    )
    assert ids(sel) == [9001, 9002, 9003, 9004]


def test_no_guideline_warning() -> None:
    sel = select(FakeDoc(9002, "requirements"))
    assert sel.warnings == ("no_guideline",)
    assert select(FakeDoc(9001, "guideline")).warnings == ()


def test_everything_fits_so_no_budget_warning() -> None:
    sel = select(FakeDoc(9001, "guideline", 300), FakeDoc(9002, "requirements", 300))
    assert ids(sel) == [9001, 9002] and sel.skipped == () and sel.warnings == ()


def test_a_total_equal_to_the_limit_is_read() -> None:
    sel = select(FakeDoc(9001, "guideline", 600), FakeDoc(9002, "requirements", 400))
    assert ids(sel) == [9001, 9002] and sel.warnings == ()
    assert key_chars(sel) == 1_000


def test_the_cut_is_a_strict_prefix() -> None:
    sel = select(
        FakeDoc(9001, "guideline", 500),
        FakeDoc(9002, "requirements", 600),  # does not fit
        FakeDoc(9003, "qa", 10, published_at="2026-05-01"),  # would fit, but is later
    )
    assert ids(sel) == [9001]
    assert sel.skipped == (9002, 9003)
    assert sel.warnings == ("token_budget_reached:9002,9003",)
    assert key_chars(sel) <= 1_000


def test_qa_priority_is_newest_first_but_reading_is_oldest_first() -> None:
    sel = select(
        FakeDoc(9001, "guideline", 400),
        FakeDoc(9002, "qa", 400, published_at="2026-01-01"),
        FakeDoc(9003, "qa", 400, published_at="2026-03-01"),
        FakeDoc(9004, "qa", 400, published_at="2026-02-01"),
    )
    # The guideline and the newest answer fit; the older two are skipped in priority order.
    assert ids(sel) == [9001, 9003]
    assert sel.skipped == (9004, 9002)
    assert sel.warnings == ("token_budget_reached:9004,9002",)


def test_qa_without_dates_go_by_document_id_and_count_as_oldest() -> None:
    sel = select(
        FakeDoc(9001, "guideline", 100),
        FakeDoc(9002, "qa", 400),
        FakeDoc(9003, "qa", 400),
        FakeDoc(9004, "qa", 400, published_at="2025-01-01"),
        max_chars=900,
    )
    assert ids(sel) == [9001, 9003, 9004]  # read: 9004, 9003; reading order oldest first
    assert sel.skipped == (9002,)
    undated = select(
        FakeDoc(9002, "qa", 400),
        FakeDoc(9003, "qa", 400),
        FakeDoc(9004, "qa", 400),
        max_chars=900,
    )
    assert ids(undated) == [9003, 9004] and undated.skipped == (9002,)


def test_the_first_document_over_the_limit_is_read_alone() -> None:
    sel = select(
        FakeDoc(9001, "guideline", 5_000),
        FakeDoc(9002, "requirements", 10),
        FakeDoc(9003, "qa", 10),
    )
    assert ids(sel) == [9001]
    assert sel.skipped == (9002, 9003)
    assert sel.warnings == ("token_budget_reached:9002,9003",)
    assert key_chars(sel) > 1_000  # the only case over the limit


def test_an_unreadable_document_does_not_stop_the_walk() -> None:
    sel = select(
        FakeDoc(9001, "guideline", 400),
        FakeDoc(9002, "requirements", extraction_status="scanned", page_texts=[""]),
        FakeDoc(9003, "qa", 400, published_at="2026-01-01"),
        FakeDoc(9004, "qa", 400, published_at="2025-01-01"),
    )
    assert ids(sel) == [9001, 9003]
    assert sel.skipped == (9002, 9004)
    assert sel.warnings == (
        "key_document_unreadable:9002:scanned",
        "token_budget_reached:9004",
    )


def test_other_key_types_rank_after_qa(monkeypatch: pytest.MonkeyPatch) -> None:
    import pipeline.extract as extract

    monkeypatch.setattr(extract, "KEY_DOC_TYPES", frozenset({"guideline", "qa", "annex_key"}))
    assert DOC_TYPE_OTHER_RANK == 3
    sel = select(
        FakeDoc(9003, "annex_key", 400),
        FakeDoc(9002, "qa", 400, published_at="2026-01-01"),
        FakeDoc(9001, "guideline", 400),
    )
    assert ids(sel) == [9001, 9002] and sel.skipped == (9003,)


def test_the_default_limit_is_the_pd2_constant() -> None:
    assert EXTRACT_MAX_KEY_CHARS == 400_000 and MAP_WINDOW_CHARS == 12_000
    fits = FakeDocs([FakeDoc(9001, "guideline", 200_000), FakeDoc(9002, "requirements", 200_000)])
    sel = select_documents(fits)
    assert ids(sel) == [9001, 9002] and sel.warnings == ()
    cut = FakeDocs([FakeDoc(9001, "guideline", 200_000), FakeDoc(9002, "requirements", 200_001)])
    sel = select_documents(cut)
    assert ids(sel) == [9001] and sel.skipped == (9002,)
    assert sel.warnings == ("token_budget_reached:9002",)


def test_the_dry_run_estimate_uses_the_same_window_constant() -> None:
    from evals.budget import MAP_SECTION_CHARS

    assert MAP_SECTION_CHARS == MAP_WINDOW_CHARS


# --- windows and blocks --------------------------------------------------------


def sel_of(*docs: FakeDoc) -> Selection:
    return select(*docs, max_chars=10**9)


def test_windows_group_pages_up_to_the_limit() -> None:
    doc = FakeDoc(9001, "guideline", page_texts=["a" * 5_000, "b" * 5_000, "c" * 5_000])
    result = windows(sel_of(doc), {9001: "LEIDRAAD"})
    assert [[p.page_no for p in w.pages] for w in result] == [[1, 2], [3]]
    assert result[0].tag == "LEIDRAAD" and result[0].doc_type == "guideline"


def test_a_long_page_is_a_window_on_its_own() -> None:
    doc = FakeDoc(9001, "guideline", page_texts=["a" * 100, "b" * 20_000, "c" * 100])
    result = windows(sel_of(doc), {})
    assert [[p.page_no for p in w.pages] for w in result] == [[1], [2], [3]]


def test_a_window_never_spans_two_documents_and_skips_empty_pages() -> None:
    result = windows(
        sel_of(
            FakeDoc(9001, "guideline", page_texts=["a", "  ", "b"]),
            FakeDoc(9002, "requirements", page_texts=["c"]),
        ),
        {9001: "LEIDRAAD", 9002: "PvE"},
    )
    assert [(w.document_id, [p.page_no for p in w.pages]) for w in result] == [
        (9001, [1, 3]),
        (9002, [1]),
    ]


def test_map_blocks_labels_and_page_text_unchanged() -> None:
    text = "Eis 1:  tekst\n\twith   odd spacing"
    window = Window(9001, "guideline", "LEIDRAAD", (PageText(9001, 4, text),))
    blocks = map_blocks(window)
    assert [b.label for b in blocks] == ["document", "doc:9001 page:4"]
    assert blocks[0].text == '{"document_id":9001,"doc_type":"guideline","tag":"LEIDRAAD"}'
    assert json.loads(blocks[0].text)["tag"] == "LEIDRAAD"
    assert blocks[1].text == text


# --- map calls -----------------------------------------------------------------


def three_page_window() -> Window:
    pages = tuple(PageText(9001, n, f"page {n}") for n in (1, 2, 3))
    return Window(9001, "guideline", "LEIDRAAD", pages)


def run(*script, window: Window | None = None, redactor: Redactor | None = None):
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
    return map_window(window or three_page_window(), env), provider, log


def pages_of(result: MapResult) -> list[int]:
    return [p.page_no for p in result.window.pages]


def test_a_valid_reply_gives_one_result_and_no_company_profile() -> None:
    results, provider, log = run(reply(partial()))
    assert len(results) == 1 and results[0].partial is not None and results[0].warning is None
    record = log.records[0]
    assert (record.stage, record.prompt_name, record.prompt_version) == (
        "extraction_map",
        "extract_map",
        "v1",
    )
    system = provider.requests[0].system
    assert company_sections((2, 4, 5)) not in system
    assert not re.search(r"^## \d+\. ", system, re.MULTILINE)


def test_a_truncated_window_is_split_once() -> None:
    results, provider, _ = run(reply("", stop="max_tokens"), reply(partial()), reply(partial()))
    assert [pages_of(r) for r in results] == [[1, 2], [3]]
    assert all(r.partial is not None for r in results)
    assert len(provider.requests) == 3


def test_a_half_truncated_again_fails_and_the_other_succeeds() -> None:
    results, _, _ = run(
        reply("", stop="max_tokens"), reply("", stop="max_tokens"), reply(partial())
    )
    assert results[0].partial is None and results[0].warning == "map_failed:9001:1-2"
    assert results[1].partial is not None and results[1].warning is None


def test_a_single_page_window_truncated_fails_without_a_split() -> None:
    window = Window(9001, "guideline", "LEIDRAAD", (PageText(9001, 7, "x"),))
    results, provider, _ = run(reply("", stop="max_tokens"), window=window)
    assert len(results) == 1 and results[0].warning == "map_failed:9001:7-7"
    assert len(provider.requests) == 1


def test_invalid_json_twice_is_a_failed_result_not_an_exception() -> None:
    results, _, _ = run(reply("not json"), reply("still not json"))
    assert len(results) == 1 and results[0].partial is None
    assert results[0].warning == "map_failed:9001:1-3"


def test_a_refusal_is_a_failed_result() -> None:
    results, provider, _ = run(reply("", stop="refusal"))
    assert len(results) == 1 and results[0].partial is None
    assert results[0].warning == "map_failed:9001:1-3"
    assert len(provider.requests) == 1


def test_a_provider_error_is_raised() -> None:
    with pytest.raises(ProviderError):
        run(http_error(400))


def test_contact_data_is_redacted_before_it_is_sent() -> None:
    window = Window(
        9001,
        "guideline",
        "LEIDRAAD",
        (PageText(9001, 1, "Contact Kanariepiet Jansen, inkoop@kanariestad.example"),),
    )
    _, provider, _ = run(reply(partial()), window=window, redactor=Redactor(["Kanariepiet Jansen"]))
    sent = provider.sent_text()
    assert "Kanariepiet" not in sent and "inkoop@kanariestad.example" not in sent
    assert "[NAME]" in sent and "[EMAIL]" in sent
