"""The real steps behind evals/targets.py, on the fixture snapshot, with scripted providers.

No model, no network: every provider here is a script. The KB is the synthetic one in
tests/fixtures/kb/, copied into a tmp_path snapshot (SD8).
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from evals.run import run_evals
from evals.snapshot import load_tender, open_snapshot
from evals.targets import Targets, default_targets
from llm.client import CallContext, Gateway
from llm.log import MemoryCallLog
from llm.providers.base import ProviderRequest, ProviderResponse, ToolCall
from llm.redact import Redactor
from pipeline.env import StepEnv
from pipeline.prompt_specs import prompt_refs
from rag.embed import EmbeddingUnavailable, FakeEmbedder
from tests.evals_stubs import (
    COMMIT,
    CONTACT_CANARY,
    DATASETS,
    EMAIL_CANARY,
    EXTRACTIONS,
    NOW,
    SNAPSHOT,
    STUBS,
    TRUTH_CANARIES,
    USAGE,
    copy_snapshot_with_kb,
    gateway_factory,
    make_config,
)
from tests.fakes import RUN_ID, SONNET, FakeProvider, reply
from tests.test_schemas import citation, kb_evidence, knockout, match, partial, screening

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
# A sentence of tender 9001, document 1, page 2.
PAGE_2 = "De inschrijver heeft een gemiddelde jaaromzet van ten minste het gevraagde bedrag."


class SchemaProvider(FakeProvider):
    """Answers by the output schema named in the system prompt; records every request."""

    def __init__(self, answers: dict[str, dict]) -> None:
        super().__init__()
        self.answers = answers

    def send(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        for name, answer in self.answers.items():
            if f'"title": "{name}"' in request.system:
                return reply(answer, usage=USAGE, model=request.model)
        raise AssertionError("no scripted answer for this request")


def run_real(tmp_path: Path, provider: FakeProvider, targets: Targets, **changes):
    out: list[str] = []
    config = make_config(tmp_path, **changes)
    code = run_evals(
        config,
        targets=targets,
        gateway_factory=gateway_factory(PROMPTS_DIR, provider),
        prompts_dir=PROMPTS_DIR,
        git=lambda: (COMMIT, False),
        now=lambda: NOW,
        out=out.append,
    )
    path = config.results_dir / f"{NOW.date().isoformat()}_{COMMIT}.json"
    return code, json.loads(path.read_text(encoding="utf-8"))["runs"][-1], out


# --- P12: the real screening and extraction steps, canned replies --------------------------------


def test_real_screening_and_extraction_steps_leak_no_truth_and_no_contact(tmp_path):
    finding = {k: v for k, v in knockout().items() if k != "requirement_id"}
    finding["citation"] = citation(document_id=1, page=2, quote=PAGE_2)
    provider = SchemaProvider(
        {
            "ScreeningOutput": screening(),
            "ExtractionPartial": partial(knockout_criteria=[finding]),
            "ExtractionOutput": EXTRACTIONS[9001],
        }
    )
    targets = default_targets(None, open_snapshot(SNAPSHOT), tmp_path / "cache")
    code, entry, _ = run_real(
        tmp_path, provider, targets, suites=("screening", "extraction"), datasets_dir=DATASETS
    )
    assert code == 0
    assert entry["suites"]["screening"]["status"] == "ok"
    assert entry["suites"]["extraction"]["status"] == "ok"
    assert entry["suites"]["extraction"]["metrics"]["errors"] == 0
    titles = [r.system for r in provider.requests]
    assert any('"title": "ScreeningOutput"' in t for t in titles)
    assert any('"title": "ExtractionPartial"' in t for t in titles)
    assert any('"title": "ExtractionOutput"' in t for t in titles)

    sent = provider.sent_text()
    assert CONTACT_CANARY not in sent and EMAIL_CANARY not in sent
    for canary in TRUTH_CANARIES:
        assert canary not in sent  # the ground truth reaches no call


# --- SD8: match, chat and memo over the snapshot KB ----------------------------------------------


class MatchProvider(FakeProvider):
    """Scripted match loops: one KB search, then a final answer. Other calls get an ack."""

    def send(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        if not request.tools:
            return reply({"ok": True}, usage=USAGE, model=request.model)
        if len(request.messages) == 1:
            call = ToolCall("k1", "search_company_kb", {"query": "ISO 27001 certificaten"})
            return reply("", tool_calls=(call,), usage=USAGE, model=request.model)
        answers = []
        for found in re.findall(r'"requirement_id":"(KO-\d+)"', request.messages[0].text):
            if found == "KO-02":
                answer = match(
                    requirement_id=found,
                    status="not_met",
                    gap="No comparable reference.",
                    company_evidence=[],
                )
            else:
                answer = match(requirement_id=found, status="met", company_evidence=[kb_evidence()])
            answers.append(answer)
        return reply({"matches": answers}, usage=USAGE, model=request.model)


def test_the_knockout_suite_with_the_real_match_target_computes_match_accuracy(tmp_path):
    snapshot = open_snapshot(copy_snapshot_with_kb(tmp_path))
    real = default_targets(None, snapshot, tmp_path / "cache")
    provider = MatchProvider()
    targets = Targets(extract=STUBS.extract, match=real.match, search_modes=real.search_modes)
    code, entry, _ = run_real(
        tmp_path, provider, targets, suites=("knockout",), snapshot_dir=snapshot.root
    )
    assert code == 0
    values = entry["suites"]["knockout"]["metrics"]
    # Three labelled statuses (9001-KO-01 met, 9001-KO-02 not_met, 9002-KO-01 met), all right.
    assert values["match_accuracy"]["value"] == 1.0
    assert values["false_met_rate"]["value"] == 0.0
    loops = [r for r in provider.requests if r.tools]
    assert len(loops) == 4  # four evidence knock-outs in two tenders: two loops, two steps each
    assert {"search_company_kb"} <= {t.name for t in loops[0].tools}
    results = [m.tool_results for r in loops for m in r.messages if m.tool_results]
    assert results and "kb-certificering" in results[0][0].content
    sent = provider.sent_text()
    assert CONTACT_CANARY not in sent and EMAIL_CANARY not in sent
    assert entry["params"]["search_mode"] == "lexical"
    assert entry["params"]["kb_version"] == snapshot.kb_version


def make_env(provider: FakeProvider, tender_id: int) -> StepEnv:
    gateway = Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None)
    tender = load_tender(open_snapshot(SNAPSHOT), tender_id)
    return StepEnv(
        gateway,
        SONNET,
        prompt_refs(),
        CallContext(run_id=RUN_ID, tender_id=tender_id),
        Redactor(tender.contact_names),
    )


def test_the_real_chat_target_answers_from_tender_pages_and_the_kb(tmp_path):
    snapshot = open_snapshot(copy_snapshot_with_kb(tmp_path))
    targets = default_targets(None, snapshot, tmp_path / "cache")
    tender = load_tender(snapshot, 9001)
    search = ToolCall("c1", "search_tender_docs", {"tender_id": 9001, "query": "jaaromzet"})
    kb = ToolCall("c2", "search_company_kb", {"query": "ISO 27001"})
    answer = {
        "answer": "A minimum turnover is required.",
        "citations": [
            {"document_id": 1, "page": 2, "quote": PAGE_2},
            {"document_id": 1, "page": 2, "quote": "Deze zin staat niet op de pagina."},
        ],
        "kb_evidence": [],
        "in_scope": True,
    }
    provider = FakeProvider(
        reply("", tool_calls=(search, kb), usage=USAGE),
        reply(answer, usage=USAGE),
    )
    result = targets.chat(
        tender.notice, tender.tenderned, tender.docs, "Welke omzeteis geldt er?",
        make_env(provider, 9001),
    )  # fmt: skip
    assert result is not None and result.in_scope
    assert [c.verified for c in result.citations] == [True, False]
    second = provider.requests[1].messages[-1].tool_results
    assert [r.is_error for r in second] == [False, False]
    assert "kb-certificering" in second[1].content
    assert EMAIL_CANARY not in provider.sent_text()


def test_the_real_memo_target_builds_a_notice_only_memo_for_unreadable_documents(tmp_path):
    snapshot = open_snapshot(copy_snapshot_with_kb(tmp_path))
    targets = default_targets(None, snapshot, tmp_path / "cache")
    tender = load_tender(snapshot, 9004)  # scanned documents only
    assert not tender.docs.readable
    provider = SchemaProvider({})
    memo = targets.memo(
        tender.notice, tender.sluitingsdatum, tender.tenderned, tender.docs, None, None,
        make_env(provider, 9004),
    )  # fmt: skip
    assert memo.tender_id == 9004 and memo.recommendation == "needs_review"
    assert "documents_missing" in memo.recommendation_reason_codes


# --- run.py: the embedder and the new params -----------------------------------------------------


def unavailable(key):
    raise EmbeddingUnavailable("install the embed extra")


@pytest.mark.parametrize(
    ("with_kb", "suites", "loads"),
    [
        (False, ("knockout",), False),  # no KB: nothing searches, nothing is loaded
        (False, ("retrieval",), True),
        (True, ("knockout",), True),
        (True, ("screening",), False),
    ],
)
def test_the_embedder_is_loaded_only_when_a_selected_suite_searches(
    tmp_path, with_kb, suites, loads
):
    from tests.evals_stubs import run

    calls: list[str] = []

    def loader(key):
        calls.append(key)
        return FakeEmbedder()

    changes = {"snapshot_dir": copy_snapshot_with_kb(tmp_path)} if with_kb else {}
    ran = run(
        tmp_path, targets=None, embedder_loader=loader, suites=suites,
        embed_cache_dir=tmp_path / "e", **changes,
    )  # fmt: skip
    assert bool(calls) is loads
    expected = "hybrid" if loads else "lexical"
    assert ran.last["params"]["search_mode"] == expected
    assert ran.last["params"]["kb_version"] == (
        open_snapshot(changes["snapshot_dir"]).kb_version if with_kb else None
    )


def test_an_unavailable_embedder_runs_lexical_only(tmp_path):
    from tests.evals_stubs import run

    ran = run(
        tmp_path, targets=None, embedder_loader=unavailable, suites=("retrieval",),
        embed_cache_dir=tmp_path / "e",
    )  # fmt: skip
    assert ran.last["params"]["search_mode"] == "lexical"
    assert Decimal(ran.last["cost"]["total_usd"]) == 0


def _memo_inputs_for(tmp_path, monkeypatch, tender_id):
    """What the memo adapter hands to `build_memo`, with `build_memo` replaced by a spy."""
    import evals.targets as targets_module

    seen = []

    class Done:
        memo = None

    monkeypatch.setattr(
        targets_module, "build_memo", lambda inputs, **_: seen.append(inputs) or Done
    )
    snapshot = open_snapshot(copy_snapshot_with_kb(tmp_path))
    targets = default_targets(None, snapshot, tmp_path / "cache")
    tender = load_tender(snapshot, tender_id)
    targets.memo(
        tender.notice, tender.sluitingsdatum, tender.tenderned, tender.docs, None, None,
        make_env(SchemaProvider({}), tender_id),
    )  # fmt: skip
    return seen[0], tender


def test_the_memo_adapter_maps_closing_buyer_type_and_value(tmp_path, monkeypatch):
    inputs, tender = _memo_inputs_for(tmp_path, monkeypatch, 9001)
    assert inputs.closing is not None and inputs.closing.has_time is True
    assert inputs.closing.moment.isoformat() == "2026-04-20T12:00:00+02:00"
    assert inputs.buyer_type == "la"
    assert inputs.estimated_value_eur == tender.notice.estimated_value == 417333
    assert inputs.tender_id == 9001 and inputs.docs is tender.docs


def test_the_memo_adapter_keeps_a_date_only_closing_and_a_missing_value(tmp_path, monkeypatch):
    inputs, _ = _memo_inputs_for(tmp_path, monkeypatch, 9004)
    assert inputs.closing is not None and inputs.closing.has_time is False
    assert inputs.closing.moment.date().isoformat() == "2026-06-15"
    assert inputs.estimated_value_eur is None
    assert inputs.buyer_type == "la"


def test_the_memo_adapter_lists_the_filter_rules_that_are_unknown(tmp_path, monkeypatch):
    inputs, _ = _memo_inputs_for(tmp_path, monkeypatch, 9004)
    assert isinstance(inputs.filter_unknown, tuple)
    assert "value" in inputs.filter_unknown  # no estimated value: the rule cannot decide
