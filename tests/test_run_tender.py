"""scripts/run_tender.py on the fixture snapshot and the synthetic KB. Scripted provider only."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from llm.providers.base import ProviderRequest, ProviderResponse, ToolCall, Usage
from rag.embed import EmbeddingUnavailable
from tests.evals_stubs import (
    CONTACT_CANARY,
    EMAIL_CANARY,
    EXTRACTIONS,
    KB_FIXTURE,
    SNAPSHOT,
    gateway_factory,
)
from tests.fakes import FakeProvider, reply
from tests.test_schemas import citation, kb_evidence, match, partial, screening

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("run_tender", ROOT / "scripts" / "run_tender.py")
rt = importlib.util.module_from_spec(_spec)
sys.modules["run_tender"] = rt
_spec.loader.exec_module(rt)

PAGE_2 = "De inschrijver heeft een gemiddelde jaaromzet van ten minste het gevraagde bedrag."
FIT = [
    {"name": n, "score": None, "rationale": None, "citation": None, "kb_evidence": []}
    for n in ("scope_match", "references", "capacity_timing", "contract_risk")
]
DRAFT = {
    "summary": "A municipality buys a data platform.",
    "target_lots": [],
    "fit": FIT,
    "price_quality_tradeoff": None,
    "award_positions": [],
    "risks": [],
    "questions_for_qa": [],
}
REASON = {
    "recommendation_reason": "A knock-out is not met.",
    "reasons": ["KO-02"],
    "conditions": [],
}


class TenderProvider(FakeProvider):
    """Answers each model call by the schema in the system prompt; match loops search the KB."""

    def __init__(
        self,
        decision: str = "shortlist",
        tokens: int = 1000,
        heavy: tuple[str, ...] = (),
        big: Usage | None = None,
    ) -> None:
        super().__init__()
        self.decision = decision
        self.usage = Usage(input_tokens=tokens, output_tokens=200)
        self.heavy = heavy  # "tools" or a schema title: those requests bill 1.4M input tokens
        self.big = big or Usage(input_tokens=1_400_000, output_tokens=200)

    def _usage_for(self, request: ProviderRequest) -> Usage:
        if "tools" in self.heavy and request.tools:
            return self.big
        if any(f'"title": "{name}"' in request.system for name in self.heavy):
            return self.big
        return self.usage

    def _answer(self, request: ProviderRequest) -> dict | ProviderResponse:
        if request.tools:
            if len(request.messages) == 1:
                call = ToolCall("k1", "search_company_kb", {"query": "ISO 27001 certificaten"})
                return reply(
                    "", tool_calls=(call,), usage=self._usage_for(request), model=request.model
                )
            answers = []
            for found in re.findall(r'"requirement_id":"(KO-\d+)"', request.messages[0].text):
                if found == "KO-02":
                    answers.append(
                        match(
                            requirement_id=found,
                            status="not_met",
                            gap="No comparable reference.",
                            company_evidence=[],
                        )
                    )
                else:
                    answers.append(
                        match(requirement_id=found, status="met", company_evidence=[kb_evidence()])
                    )
            return {"matches": answers}
        finding = {k: v for k, v in _knockout().items() if k != "requirement_id"}
        finding["citation"] = citation(document_id=1, page=2, quote=PAGE_2)
        answers = {
            "ScreeningOutput": screening(decision=self.decision),
            "ExtractionPartial": partial(knockout_criteria=[finding]),
            "ExtractionOutput": EXTRACTIONS[9001],
            "MemoDraft": DRAFT,
            "MemoReason": REASON,
        }
        for name, answer in answers.items():
            if f'"title": "{name}"' in request.system:
                return answer
        raise AssertionError("no scripted answer for this request")

    def send(self, request: ProviderRequest) -> ProviderResponse:
        self.requests.append(request)
        answer = self._answer(request)
        if isinstance(answer, ProviderResponse):
            return answer
        return reply(answer, usage=self._usage_for(request), model=request.model)


def _knockout() -> dict:
    from tests.test_schemas import knockout

    return knockout()


def unavailable(name):
    raise EmbeddingUnavailable("install the embed extra")


def kb_copy(tmp_path: Path) -> Path:
    folder = tmp_path / "kb"
    shutil.copytree(KB_FIXTURE, folder)
    return folder


def go(tmp_path, provider, *extra, tender="9001", cap="5", kb=None):
    out: list[str] = []
    factory = gateway_factory(ROOT / "prompts", provider)
    argv = [
        "--id", tender, "--kb", str(kb or kb_copy(tmp_path)), "--max-cost-usd", cap,
        "--snapshot", str(SNAPSHOT), "--out", str(tmp_path / "memos"), *extra,
    ]  # fmt: skip
    code = rt.main(
        argv,
        gateway_factory=factory,
        embedder_loader=unavailable,
        out=out.append,
        cache_dir=tmp_path / "cache",
    )
    return code, out, tmp_path / "memos" / tender


def run_json(folder: Path) -> dict:
    return json.loads((folder / "run.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("drop", ["--kb", "--max-cost-usd"])
def test_refuses_without_kb_or_cap(tmp_path, drop):
    argv = ["--id", "9001", "--kb", "kb", "--max-cost-usd", "3", "--snapshot", str(SNAPSHOT)]
    at = argv.index(drop)
    with pytest.raises(SystemExit) as exc:
        rt.main(argv[:at] + argv[at + 2 :], out=lambda _t: None)
    assert exc.value.code == 2


def test_full_run_writes_memo_run_json_and_cost_by_stage(tmp_path):
    provider = TenderProvider()
    code, out, folder = go(tmp_path, provider)
    assert code == 0
    report = run_json(folder)
    assert report["stop_reason"] is None
    assert report["stages_completed"] == [
        "filter", "screening", "extraction", "matching", "memo"
    ]  # fmt: skip
    assert report["snapshot_version"] == "test-fixture-1"
    assert (report["kb_files"], report["kb_draft_files"]) == (3, 2)
    assert report["search_mode"] == "lexical"
    assert report["kb_version"] and report["kb_dir"].endswith("kb")
    stages = report["cost_by_stage"]
    assert {"screening", "extraction_map", "extraction_reduce", "matching", "memo"} <= set(stages)
    assert stages["memo"]["calls"] == 2
    assert sum(float(v["usd"]) for v in stages.values()) == pytest.approx(float(report["cost_usd"]))
    assert {p.name for p in folder.iterdir()} == {
        "run.json", "screening.json", "extraction.json", "matching.json", "memo.json", "memo.md",
        "map", "extraction_key.json",
    }  # fmt: skip
    md = (folder / "memo.md").read_text(encoding="utf-8")
    first = md.splitlines()[0]
    assert first == (
        f"KB: {report['kb_dir']} {report['kb_version']}, 2 of 3 files are unreviewed drafts; "
        "search: lexical."
    )
    assert "## 1. Summary" in md and "## 8. Recommendation and citations" in md
    assert (
        report["recommendation"] == json.loads((folder / "memo.json").read_text())["recommendation"]
    )
    printed = "\n".join(out)
    assert first in printed and "total USD" in printed
    sent = provider.sent_text()
    assert CONTACT_CANARY not in sent and EMAIL_CANARY not in sent


def test_the_kb_draft_count_follows_the_files(tmp_path):
    kb = kb_copy(tmp_path)
    for path in kb.glob("*.md"):
        path.write_text(path.read_text().replace("draft = true\n", ""))
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    assert run_json(folder)["kb_draft_files"] == 0
    assert "0 of 3 files are unreviewed drafts" in (folder / "memo.md").read_text()


def test_a_screening_reject_stops_before_extraction_unless_forced(tmp_path):
    provider = TenderProvider(decision="reject")
    code, _, folder = go(tmp_path, provider)
    report = run_json(folder)
    assert code == 0 and report["stop_reason"] == "screening_reject"
    assert report["screening_decision"] == "reject"
    assert (folder / "screening.json").exists() and not (folder / "extraction.json").exists()
    assert len(provider.requests) == 1

    forced = TenderProvider(decision="reject")
    code, _, folder = go(tmp_path / "again", forced, "--force-after-screening")
    assert code == 0 and run_json(folder)["stop_reason"] is None
    assert (folder / "memo.md").exists()


def test_unreadable_documents_give_a_notice_only_memo(tmp_path):
    provider = TenderProvider(decision="unsure")
    code, _, folder = go(tmp_path, provider, tender="9004")
    report = run_json(folder)
    assert code == 0 and report["recommendation"] == "needs_review"
    assert "extraction" not in report["stages_completed"] and "memo" in report["stages_completed"]
    assert not (folder / "extraction.json").exists()


def test_the_cost_cap_stops_before_the_next_call_and_keeps_what_exists(tmp_path):
    provider = TenderProvider(tokens=1_200_000)  # one screening call costs about USD 0.60
    code, out, folder = go(tmp_path, provider, cap="1")
    report = run_json(folder)
    assert code == 3 and report["stop_reason"] == "cost_cap"
    assert len(provider.requests) == 1  # the next call was refused before it was made
    assert report["stages_completed"] == ["filter", "screening"]
    assert (folder / "screening.json").exists()
    assert not (folder / "memo.md").exists() and not (folder / "memo.json").exists()
    assert float(report["cost_usd"]) < 1 and report["cost_by_stage"]["screening"]["calls"] == 1


def test_a_cap_below_the_expected_cost_is_refused_up_front(tmp_path):
    provider = TenderProvider()
    code, out, folder = go(tmp_path, provider, cap="0.0001")
    assert code == 2 and provider.requests == []
    assert "over --max-cost-usd" in "\n".join(out)
    assert not folder.exists()


def test_an_unknown_tender_and_a_missing_kb_are_usage_errors(tmp_path):
    code, out, _ = go(tmp_path, TenderProvider(), tender="4242")
    assert code == 2 and "4242" in "\n".join(out)
    code, out, _ = go(tmp_path, TenderProvider(), kb=tmp_path / "nokb")
    assert code == 2 and "KB folder not found" in "\n".join(out)


def test_the_script_writes_only_under_its_output_folder(tmp_path):
    before = sorted(p.relative_to(SNAPSHOT) for p in SNAPSHOT.rglob("*"))
    go(tmp_path, TenderProvider())
    assert sorted(p.relative_to(SNAPSHOT) for p in SNAPSHOT.rglob("*")) == before
    assert {p.name for p in (tmp_path / "memos").iterdir()} == {"9001"}


def test_one_run_id_covers_every_call_and_is_in_run_json(tmp_path):
    seen: list[str] = []

    class Spy:
        def __init__(self, sink):
            self.sink = sink

        def write(self, record):
            seen.append(str(record.run_id))
            self.sink.write(record)

    provider = TenderProvider()
    inner = gateway_factory(ROOT / "prompts", provider)
    out: list[str] = []
    code = rt.main(
        ["--id", "9001", "--kb", str(kb_copy(tmp_path)), "--max-cost-usd", "5",
         "--snapshot", str(SNAPSHOT), "--out", str(tmp_path / "m")],
        gateway_factory=lambda log: inner(Spy(log)),
        embedder_loader=unavailable,
        out=out.append,
        cache_dir=tmp_path / "cache",
    )  # fmt: skip
    report = run_json(tmp_path / "m" / "9001")
    assert code == 0 and len(seen) > 5
    assert set(seen) == {report["run_id"]}
    assert f"run_id {report['run_id']}" in "\n".join(out)
    assert float(report["upper_bound_cost_usd"]) >= float(report["expected_cost_usd"]) > 0
    assert "estimate (not a bound)" in "\n".join(out)


def test_a_non_empty_folder_is_refused_unless_overwrite(tmp_path):
    kb = kb_copy(tmp_path)
    code, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    assert code == 0
    (folder / "notes.txt").write_text("mine")
    provider = TenderProvider()
    code, out, _ = go(tmp_path, provider, kb=kb)
    assert code == 2 and provider.requests == [] and "--overwrite" in "\n".join(out)
    code, _, _ = go(tmp_path, TenderProvider(decision="reject"), "--overwrite", kb=kb)
    assert code == 0
    assert (folder / "notes.txt").exists() and not (folder / "memo.md").exists()  # old output gone
    assert run_json(folder)["stop_reason"] == "screening_reject"


def _call_kwargs(**changes):
    from llm.prompts import PromptRef, UntrustedText
    from pipeline.schemas import ExtractionOutput

    values = {
        "task": "extraction_reduce",
        "prompt": PromptRef("extract_reduce", "v1"),
        "data": [UntrustedText("doc", "tekst " * 2000)],
        "schema": ExtractionOutput,
        "model": "claude-sonnet-5-5",
        "variables": {},
    }
    return values | changes


def test_the_worst_case_bound_refuses_a_call_the_dearest_call_rule_would_allow(tmp_path):
    from decimal import Decimal

    from evals.budget import RunLog
    from llm.log import MemoryCallLog

    kwargs = _call_kwargs()
    bound = rt.worst_case_cost(kwargs)
    assert bound > Decimal("0.3")  # two sends at the default 16000 output tokens
    log = RunLog(Decimal("0.3"), MemoryCallLog())  # nothing spent: the old rule saw 0 + 0 <= cap
    provider = TenderProvider()
    gateway = rt.CappedGateway(
        gateway_factory(ROOT / "prompts", provider)(log), log, Decimal("0.3")
    )
    with pytest.raises(rt.CostCapReached):
        gateway.call(**kwargs)
    assert gateway.tripped and provider.requests == []


def test_the_bound_uses_max_tokens_the_model_and_long_rates():
    small = rt.worst_case_cost(_call_kwargs(max_tokens=1000))
    assert small < rt.worst_case_cost(_call_kwargs())
    assert rt.worst_case_cost(_call_kwargs(model="claude-haiku-5-5")) < rt.worst_case_cost(
        _call_kwargs()
    )
    huge = _call_kwargs(model="claude-haiku-5-5", max_tokens=120_000)
    normal = _call_kwargs(model="claude-haiku-5-5", max_tokens=60_000)
    # above 100,000 prompt tokens the whole request uses the long rates
    from dataclasses import replace

    from llm.prices import PRICES

    flat = {
        "claude-haiku-5-5": replace(
            PRICES["claude-haiku-5-5"], long_prompt_over=None, long_rates=None
        )
    }
    assert rt.worst_case_cost(huge) > rt.worst_case_cost(huge, flat)
    assert rt.worst_case_cost(normal) == rt.worst_case_cost(normal, flat)


def test_the_cap_trips_inside_the_matching_loop(tmp_path):
    # A matching step bills 140,000 output tokens: below the loop's token budget of 150,000, so
    # the loop goes on to a second step, which the cap refuses.
    big = Usage(input_tokens=1_000, output_tokens=140_000)
    provider = TenderProvider(heavy=("tools",), big=big)
    code, _, folder = go(tmp_path, provider, cap="2.5")
    report = run_json(folder)
    assert code == 3 and report["stop_reason"] == "cost_cap"
    assert sum(1 for r in provider.requests if r.tools) == 1  # no request after the trip
    assert (folder / "extraction.json").exists()
    assert not (folder / "matching.json").exists()
    assert not (folder / "memo.json").exists() and not (folder / "memo.md").exists()
    assert report["stages_completed"] == ["filter", "screening", "extraction"]


def test_the_cap_trips_at_the_memo_reason_call_and_no_memo_is_written(tmp_path):
    provider = TenderProvider(
        heavy=("MemoDraft",)
    )  # the draft bills USD 2.80; the reason is refused
    code, _, folder = go(tmp_path, provider, cap="3")
    report = run_json(folder)
    assert code == 3 and report["stop_reason"] == "cost_cap"
    assert not any('"title": "MemoReason"' in r.system for r in provider.requests)
    assert (folder / "matching.json").exists()
    assert not (folder / "memo.json").exists() and not (folder / "memo.md").exists()
    assert "memo" not in report["stages_completed"]


# --- failed-send estimates count toward the cap (DECISIONS.md G1) ----------------------


def _failed_record(estimate, *, cost="0"):
    from decimal import Decimal
    from uuid import uuid4

    from llm.log import LlmCallRecord

    return LlmCallRecord(
        run_id=uuid4(),
        stage="extraction_reduce",
        provider="anthropic",
        model="claude-sonnet-5-5",
        prompt_name="extract_reduce",
        prompt_version="v1",
        status="provider_error",
        cost_usd=Decimal(cost),
        failed_sends=1,
        failed_send_estimate_usd=Decimal(estimate),
    )


def test_the_capped_gateway_counts_failed_send_estimates_and_trips():
    from decimal import Decimal

    from evals.budget import RunLog
    from llm.log import MemoryCallLog

    kwargs = _call_kwargs(max_tokens=1000)
    bound = rt.worst_case_cost(kwargs)
    cap = bound + Decimal("0.01")
    log = RunLog(cap, MemoryCallLog())
    provider = TenderProvider()
    gateway = rt.CappedGateway(gateway_factory(ROOT / "prompts", provider)(log), log, cap)
    gateway._check(kwargs)  # nothing committed: room for the call
    log.write(_failed_record("0.02"))  # a timed out send: no cost known, worst case 0.02
    assert log.spent == 0 and log.estimated == Decimal("0.02")
    assert log.committed == Decimal("0.02") and log.cap_reached is False
    with pytest.raises(rt.CostCapReached):
        gateway.call(**kwargs)
    assert gateway.tripped and provider.requests == []


def test_cost_by_stage_and_run_json_show_logged_cost_and_estimates_apart(tmp_path):
    from evals.budget import RunLog

    log = RunLog(None)
    log.write(_failed_record("1.5", cost="0.25"))
    stage = rt.cost_by_stage(log)["extraction_reduce"]
    assert stage == {
        "calls": 1,
        "usd": "0.25",
        "failed_sends": 1,
        "failed_send_estimate_usd": "1.5",
    }
    code, out, folder = go(tmp_path, TenderProvider())
    report = run_json(folder)
    assert code == 0 and report["failed_send_estimate_usd"] == "0"
    assert report["cost_committed_usd"] == report["cost_usd"]
    assert any("failed-send estimates USD 0" in line for line in out)


# --- the budget inside one call (G1a) --------------------------------------------------


def _capped(tmp_path, provider, cap):
    from evals.budget import RunLog
    from llm.client import Gateway
    from llm.log import MemoryCallLog
    from llm.prompts import PromptRef, UntrustedText
    from llm.redact import Redactor
    from pipeline.schemas import ScreeningOutput
    from tests.fakes import CONTEXT, make_prompts_dir

    prompts_dir = make_prompts_dir(tmp_path)
    log = RunLog(cap, MemoryCallLog())
    inner = Gateway(
        {"anthropic": provider},
        log,
        prompts_dir=prompts_dir,
        secrets=(),
        sleep=lambda s: None,
    )
    inner.budget = lambda pending: log.committed + pending <= cap
    gateway = rt.CappedGateway(inner, log, cap, prompts_dir=prompts_dir)
    kwargs = {
        "task": "screening",
        "prompt": PromptRef("screen", "v1"),
        "variables": {"company": "Datalink B.V."},
        "data": [UntrustedText("notice", "Dataplatform voor een gemeente.")],
        "schema": ScreeningOutput,
        "model": "claude-haiku-5-5",
        "redactor": Redactor(),
        "context": CONTEXT,
        "max_tokens": 50_000,
    }
    return gateway, log, kwargs


def _send_figures(tmp_path):
    """(worst case the pre-call check uses, one failed send as the gateway books it)."""
    from decimal import Decimal  # noqa: F401

    from llm.client import _estimate_input_tokens
    from llm.prices import PRICES
    from llm.providers.base import Usage
    from tests.fakes import http_error

    probe = FakeProvider(http_error(None))
    gateway, log, kwargs = _capped(tmp_path, probe, Decimal(100))
    with pytest.raises(Exception):  # noqa: B017
        gateway.call(**kwargs)
    one = PRICES["claude-haiku-5-5"].cost(
        Usage(input_tokens=_estimate_input_tokens(probe.requests[0]), output_tokens=50_000)
    )
    return rt.worst_case_cost(kwargs, prompts_dir=gateway._prompts_dir), one


@pytest.mark.parametrize("sends_allowed", [3, 2])
def test_the_cap_holds_inside_one_call_with_two_failed_sends(tmp_path, sends_allowed):
    from decimal import Decimal

    from tests.fakes import http_error

    (tmp_path / "probe").mkdir()
    bound, one = _send_figures(tmp_path / "probe")
    assert 3 * one > bound or sends_allowed == 3
    cap = max(bound, one * sends_allowed) + (Decimal("0.0000001") if sends_allowed == 3 else 0)
    if sends_allowed == 2:
        cap = max(bound, one * 2)
        assert cap < one * 3  # room for exactly two sends
    # Connection errors: a 429 or 5xx reply is booked at zero (G1a) and would never trip the cap.
    provider = FakeProvider(http_error(None), http_error(None), reply())
    gateway, log, kwargs = _capped(tmp_path, provider, cap)
    if sends_allowed == 3:
        gateway.call(**kwargs)
        assert len(provider.requests) == 3 and gateway.tripped is False
        assert log.records[0].failed_sends == 2
    else:
        with pytest.raises(rt.CostCapReached):
            gateway.call(**kwargs)
        assert len(provider.requests) == 2 and gateway.tripped is True
        assert log.records[0].error.endswith("; retry skipped: run cost cap")
    assert log.committed <= cap


def test_dearest_includes_the_failed_send_estimate():
    from decimal import Decimal

    from evals.budget import RunLog
    from llm.log import MemoryCallLog

    kwargs = _call_kwargs(max_tokens=1000)
    bound = rt.worst_case_cost(kwargs)
    log = RunLog(None, MemoryCallLog())
    log.write(_failed_record("1.0"))  # no cost known, estimate USD 1.00
    cap = log.committed + bound + Decimal("0.01")  # room for the call, but not for a dearer one
    gateway = rt.CappedGateway(gateway_factory(ROOT / "prompts", TenderProvider())(log), log, cap)
    with pytest.raises(rt.CostCapReached):
        gateway._check(kwargs)  # bound becomes the dearest earlier call: 1.00


# --- forced runs (SD9 b) ------------------------------------------------------


def fail_the_filter(monkeypatch) -> None:
    """Make the hard filter fail on the value rule, whatever the fixture tender is."""
    from dataclasses import replace

    from pipeline.filter import RuleResult

    real = rt.apply_hard_filter

    def failing(*args, **kwargs):
        result = real(*args, **kwargs)
        rules = {**result.rules, "value": RuleResult("fail", "below_50k", "LOT-1=1000")}
        return replace(result, passed=False, rules=rules)

    monkeypatch.setattr(rt, "apply_hard_filter", failing)


def test_a_non_forced_run_records_forced_false_and_no_codes(tmp_path):
    code, _, folder = go(tmp_path, TenderProvider())
    report = run_json(folder)
    assert code == 0 and report["forced"] is False and report["forced_codes"] == []
    memo = json.loads((folder / "memo.json").read_text(encoding="utf-8"))
    assert not [c for c in memo["limitations"] if c.startswith("forced_")]


def test_forcing_on_a_run_that_needed_no_force_marks_nothing(tmp_path):
    code, _, folder = go(tmp_path, TenderProvider(), "--force-after-screening")
    report = run_json(folder)
    assert code == 0 and report["forced"] is False and report["forced_codes"] == []


def test_forced_past_a_screening_reject_marks_only_forced_after_screening(tmp_path):
    code, _, folder = go(tmp_path, TenderProvider(decision="reject"), "--force-after-screening")
    report = run_json(folder)
    assert code == 0 and report["forced"] is True
    assert report["forced_codes"] == ["forced_after_screening"]
    assert "forced_filter_failures" not in report
    memo = json.loads((folder / "memo.json").read_text(encoding="utf-8"))
    assert "forced_after_screening" in memo["limitations"]
    assert "forced_after_filter" not in memo["limitations"]
    assert "went on although screening said reject" in (folder / "memo.md").read_text("utf-8")


def test_forced_past_the_filter_records_the_failed_rules(tmp_path, monkeypatch):
    fail_the_filter(monkeypatch)
    code, _, folder = go(tmp_path, TenderProvider(), "--force-after-screening")
    report = run_json(folder)
    assert code == 0 and report["forced"] is True
    assert report["forced_codes"] == ["forced_after_filter"]
    assert report["forced_filter_failures"] == [
        {"rule": "value", "reason": "below_50k", "raw": "LOT-1=1000"}
    ]
    memo = json.loads((folder / "memo.json").read_text(encoding="utf-8"))
    assert memo["limitations"].count("forced_after_filter") == 1
    assert "hard filter failed" in (folder / "memo.md").read_text("utf-8")


def test_both_codes_when_the_filter_failed_and_screening_rejected(tmp_path, monkeypatch):
    fail_the_filter(monkeypatch)
    code, _, folder = go(tmp_path, TenderProvider(decision="reject"), "--force-after-screening")
    report = run_json(folder)
    assert code == 0
    assert report["forced_codes"] == ["forced_after_filter", "forced_after_screening"]
    memo = json.loads((folder / "memo.json").read_text(encoding="utf-8"))
    assert {"forced_after_filter", "forced_after_screening"} <= set(memo["limitations"])


def test_a_forced_run_that_fails_before_the_memo_still_records_the_force(tmp_path, monkeypatch):
    fail_the_filter(monkeypatch)
    provider = TenderProvider(tokens=1_200_000)
    code, _, folder = go(tmp_path, provider, "--force-after-screening", cap="1")
    report = run_json(folder)
    assert code == 3 and not (folder / "memo.json").exists()
    assert report["forced"] is True and report["forced_codes"] == ["forced_after_filter"]
    assert report["forced_filter_failures"][0]["rule"] == "value"
    assert report["filter_result"]["value"]["reason"] == "below_50k"


def test_a_filtered_out_run_without_force_is_not_forced(tmp_path, monkeypatch):
    fail_the_filter(monkeypatch)
    code, _, folder = go(tmp_path, TenderProvider())
    report = run_json(folder)
    assert report["stop_reason"] == "filtered_out"
    assert report["forced"] is False and report["forced_codes"] == []


def test_a_forced_run_records_the_filter_result_and_one_limitation_per_failed_rule(
    tmp_path, monkeypatch
):
    fail_the_filter(monkeypatch)
    code, _, folder = go(tmp_path, TenderProvider(), "--force-after-screening")
    report = run_json(folder)
    assert code == 0 and report["forced"] is True
    assert report["filter_result"]["value"] == {
        "outcome": "fail",
        "reason": "below_50k",
        "raw": "LOT-1=1000",
    }
    assert all(set(r) == {"outcome", "reason", "raw"} for r in report["filter_result"].values())
    memo = json.loads((folder / "memo.json").read_text(encoding="utf-8"))
    assert memo["limitations"].count("forced_filter_fail:value:below_50k") == 1
    assert "forced diagnostic run, not a passing filter" in (folder / "memo.md").read_text("utf-8")
    assert memo["limitations"].count("forced_after_filter") == 1


def test_a_forced_screening_only_run_has_filter_result_but_no_filter_fail_limitation(tmp_path):
    code, _, folder = go(tmp_path, TenderProvider(decision="reject"), "--force-after-screening")
    report = run_json(folder)
    assert code == 0 and "filter_result" in report
    memo = json.loads((folder / "memo.json").read_text(encoding="utf-8"))
    assert not [c for c in memo["limitations"] if c.startswith("forced_filter_fail")]


def test_a_run_that_was_not_forced_has_no_filter_result(tmp_path):
    _, _, folder = go(tmp_path, TenderProvider())
    assert "filter_result" not in run_json(folder)
