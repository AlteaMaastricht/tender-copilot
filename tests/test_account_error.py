"""Account errors (DECISIONS.md G7): 401, 403 and no credit stop every run at once."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from agent.fakes import FakeBackend
from llm.client import AccountError
from llm.prompts import PromptRef
from llm.providers.base import ProviderError
from llm.redact import Redactor
from pipeline.env import StepEnv
from pipeline.match import match_all
from pipeline.schemas import ExtractionOutput
from tests.evals_stubs import ack, run
from tests.fakes import CONTEXT, SONNET, FakeProvider, make_gateway, reply
from tests.test_llm_streaming import screen
from tests.test_match import SEARCH, tools
from tests.test_run_tender import TenderProvider, go, run_json
from tests.test_schemas import extraction, knockout, match
from tests.test_screen_snapshot import answers, by_id, load
from tests.test_screen_snapshot import go as go_screen

CREDIT = ProviderError(
    "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing.",
    status_code=400,
)


KEY = "sk-ant-api03-FAKEKEY0123456789"


def credit() -> ProviderError:
    return ProviderError(str(CREDIT), status_code=400)


# --- the gateway ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "summary"),
    [
        (credit(), "Anthropic account error 400: credit balance too low"),
        (
            ProviderError(f"invalid x-api-key {KEY}", status_code=401),
            "Anthropic account error 401: API key rejected",
        ),
        (
            ProviderError(f"forbidden {KEY}", status_code=403),
            "Anthropic account error 403: permission denied",
        ),
    ],
    ids=["credit-400", "401", "403"],
)
def test_an_account_error_is_raised_after_one_send_and_booked_at_zero(tmp_path, error, summary):
    provider = FakeProvider(error, reply())
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(AccountError) as caught:
        screen(gateway, max_tokens=8_000)
    assert caught.value.summary == summary
    assert len(provider.requests) == 1 and gateway.sleeps == []  # never retried
    (record,) = log.records
    assert record.status == "provider_error"
    assert (record.failed_sends, record.failed_send_estimate_usd) == (1, Decimal(0))
    assert record.cost_usd == 0 and record.network_retries == 0
    assert record.error == f"AccountError {error.status_code}: {caught.value.reason}"
    assert KEY not in record.error and KEY not in repr(record)
    assert "Plans & Billing" not in record.error  # the provider's own text is not logged


def test_an_account_error_is_not_an_exception_so_handlers_cannot_swallow_it():
    assert not issubclass(AccountError, Exception)


def test_a_plain_400_is_not_an_account_error_and_is_booked_at_zero(tmp_path):
    provider = FakeProvider(ProviderError("max_tokens is too large", status_code=400))
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert (log.records[0].failed_sends, log.records[0].failed_send_estimate_usd) == (1, 0)


def test_a_timeout_stays_at_worst_case(tmp_path):
    provider = FakeProvider(ProviderError("timed out", timed_out=True))
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert log.records[0].failed_send_estimate_usd > 0


# --- matching ------------------------------------------------------------------------------


def test_matching_makes_no_third_call_after_an_account_error_on_the_second(tmp_path):
    first = [match(requirement_id=f"KO-{i:02d}") for i in range(1, 6)]
    provider = FakeProvider(
        tools(SEARCH), reply({"matches": first}), credit(), reply({"matches": first})
    )
    gateway, _ = make_gateway(tmp_path, provider)
    env = StepEnv(
        gateway=gateway,
        model=SONNET,
        prompts={"match": PromptRef("match", "v1")},
        context=CONTEXT,
        redactor=Redactor(),
    )
    criteria = [knockout(requirement_id=f"KO-{i:02d}", kind="suitability") for i in range(1, 12)]
    # Batch 1 (five requirements) takes two calls; the credit error is the first call of batch 2.
    with pytest.raises(AccountError):
        match_all(
            ExtractionOutput.model_validate(extraction(knockout_criteria=criteria)),
            backend=FakeBackend(),
            env=env,
        )
    assert len(provider.requests) == 3  # nothing was sent for batch 3


# --- the scripts ---------------------------------------------------------------------------


def test_run_tender_exits_4_with_the_files_done_so_far(tmp_path):
    class Broke(TenderProvider):
        def send(self, request):
            if request.tools:  # the first matching call
                self.requests.append(request)
                raise ProviderError(f"{CREDIT} key {KEY}", status_code=400)
            return super().send(request)

    provider = Broke()
    code, out, folder = go(tmp_path, provider)
    report = run_json(folder)
    assert code == 4 and report["stop_reason"] == "account_error:400"
    assert report["stages_completed"] == ["filter", "screening", "extraction"]
    assert (folder / "extraction.json").exists() and not (folder / "matching.json").exists()
    assert sum(1 for r in provider.requests if r.tools) == 1  # no call after the error
    assert "Anthropic account error 400: credit balance too low" in out
    assert not any(KEY in line for line in out)
    assert KEY not in (folder / "run.json").read_text(encoding="utf-8")


def test_screen_snapshot_exits_4_with_partial_results(tmp_path):
    provider = FakeProvider(*answers("shortlist"), credit(), *answers("reject", "reject"))
    code, out, path = go_screen(tmp_path, provider)
    report = load(path)
    rows = by_id(report)
    assert code == 4 and report["stop_reason"] == "account_error:400"
    assert rows[9001]["screening_status"] == "ok"
    assert rows[9002]["screening_status"] == "account_error"
    assert rows[9003]["screening_status"] == rows[9004]["screening_status"] == "not_run"
    assert len(provider.requests) == 2
    assert "Anthropic account error 400: credit balance too low" in out


def test_an_eval_run_stops_with_exit_4_and_drops_the_case(tmp_path):
    provider = FakeProvider(ack(), credit(), ack())
    ran = run(tmp_path, provider=provider, suites=("screening",))
    assert ran.code == 4
    assert (ran.last["completed"], ran.last["stop_reason"]) == (False, "account_error")
    assert ran.suite("screening")["n"] == 1  # the interrupted case is dropped
    assert [row["suite"] for row in ran.cases()].count("screening") == 1
    assert any("Anthropic account error 400" in line for line in ran.out)
    assert ran.suite("screening")["status"] == "stopped_account_error"
    assert len(provider.requests) == 2
    assert json.dumps(ran.last).count("Plans & Billing") == 0
