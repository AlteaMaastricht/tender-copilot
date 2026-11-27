"""Long-output calls (DECISIONS.md G1): streaming, no timeout retry, failed-send estimates."""

from __future__ import annotations

import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from mistralai.client import models as mistral_models

from llm.client import (
    DEFAULT_TIMEOUT_SECONDS,
    STREAM_ABOVE_MAX_TOKENS,
    STREAM_IDLE_TIMEOUT_SECONDS,
    BudgetExceeded,
    _estimate_input_tokens,
)
from llm.prices import PRICES
from llm.prompts import PromptRef, UntrustedText
from llm.providers import anthropic as anthropic_adapter
from llm.providers import mistral as mistral_adapter
from llm.providers.base import Message, ProviderError, ProviderRequest, ToolCall, Usage
from llm.redact import Redactor
from pipeline.schemas import ScreeningOutput
from tests.fakes import CONTEXT, HAIKU, FakeProvider, http_error, make_gateway, reply
from tests.test_llm_providers import anthropic_message, request

TIMEOUT = ProviderError("timed out", timed_out=True)


def screen(gateway, **kwargs):
    return gateway.call(
        task="screening",
        prompt=PromptRef("screen", "v1"),
        variables={"company": "Datalink B.V."},
        data=[UntrustedText("notice", "Dataplatform voor een gemeente.")],
        schema=ScreeningOutput,
        model=HAIKU,
        redactor=Redactor(),
        context=CONTEXT,
        **kwargs,
    )


# --- streaming is chosen by max_tokens -------------------------------------------------


@pytest.mark.parametrize(
    ("max_tokens", "streamed", "timeout"),
    [
        (STREAM_ABOVE_MAX_TOKENS, False, 120.0),
        (STREAM_ABOVE_MAX_TOKENS + 1, True, STREAM_IDLE_TIMEOUT_SECONDS),
        (1_000, False, 120.0),
        (8_000, True, STREAM_IDLE_TIMEOUT_SECONDS),
    ],
)
def test_streaming_only_above_the_limit(tmp_path, max_tokens, streamed, timeout):
    provider = FakeProvider(reply())
    gateway, _ = make_gateway(tmp_path, provider)
    screen(gateway, max_tokens=max_tokens)
    assert (provider.requests[0].stream, provider.requests[0].timeout) == (streamed, timeout)


def test_the_default_max_tokens_streams_and_an_explicit_timeout_wins(tmp_path):
    provider = FakeProvider(reply())
    gateway, _ = make_gateway(tmp_path, provider)
    screen(gateway, timeout=15.0)
    assert (provider.requests[0].stream, provider.requests[0].timeout) == (True, 15.0)


def test_the_limit_is_4000():
    assert STREAM_ABOVE_MAX_TOKENS == 4_000


# --- Anthropic adapter ---------------------------------------------------------------


class FakeStream:
    def __init__(self, message):
        self.message = message

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_final_message(self):
        return self.message


class FakeMessages:
    def __init__(self, message, error=None):
        self.message, self.error, self.calls = message, error, []

    def create(self, **params):
        self.calls.append(("create", params))
        if self.error:
            raise self.error
        return self.message

    def stream(self, **params):
        self.calls.append(("stream", params))
        if self.error:
            raise self.error
        return FakeStream(self.message)


def anthropic_provider(message=None, error=None):
    provider = anthropic_adapter.AnthropicProvider()
    messages = FakeMessages(message, error)
    provider._client = SimpleNamespace(messages=messages)  # type: ignore[assignment]
    return provider, messages


def test_anthropic_streamed_message_equals_the_plain_result():
    message = anthropic_message()  # text, a thinking block and a tool_use block
    plain, plain_calls = anthropic_provider(message)
    streamed, stream_calls = anthropic_provider(message)
    expected = plain.send(request(max_tokens=2_000))
    got = streamed.send(request(max_tokens=8_000, stream=True))
    assert plain_calls.calls[0][0] == "create" and stream_calls.calls[0][0] == "stream"
    assert got == expected
    assert got.text == "Ik zoek het op."
    assert got.tool_calls == (ToolCall("tu_1", "get_company_facts", {"topics": ["x"]}),)
    assert (got.stop_reason, got.usage) == ("tool_use", Usage(100, 20, 900, 50))


def test_anthropic_stream_params_use_a_read_limit_and_no_stream_flag():
    params = anthropic_adapter.build_params(request(stream=True, timeout=60.0))
    timeout = params["timeout"]
    assert (timeout.read, timeout.connect) == (
        60.0,
        anthropic_adapter.STREAM_CONNECT_TIMEOUT_SECONDS,
    )
    assert "stream" not in params
    assert anthropic_adapter.build_params(request())["timeout"] == 120.0


def test_a_stream_timeout_becomes_a_non_retryable_provider_error():
    import anthropic
    import httpx2

    error = anthropic.APITimeoutError(httpx2.Request("POST", "https://example.invalid"))
    provider, _ = anthropic_provider(error=error)
    with pytest.raises(ProviderError) as caught:
        provider.send(request(stream=True))
    assert (caught.value.timed_out, caught.value.retryable) == (True, False)


# --- Mistral adapter -----------------------------------------------------------------


def chunk(delta, finish=None, usage=None):
    data = {
        "id": "cmpl-1",
        "model": "mistral-model",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage:
        data["usage"] = usage
    return mistral_models.CompletionEvent.model_validate({"data": data})


USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}


def test_mistral_stream_assembles_text_and_split_tool_arguments():
    events = [
        chunk({"role": "assistant", "content": "Ik zoek "}),
        chunk({"content": "het op."}),
        chunk(
            {
                "tool_calls": [
                    {
                        "id": "c1",
                        "index": 0,
                        "function": {"name": "get_company_facts", "arguments": '{"topics": '},
                    }
                ]
            }
        ),
        chunk({"tool_calls": [{"index": 0, "function": {"name": "", "arguments": '["x"]}'}}]}),
        chunk({}, finish="tool_calls", usage=USAGE),
    ]
    got = mistral_adapter.assemble_stream(events)
    plain = mistral_adapter.parse_response(
        mistral_models.ChatCompletionResponse.model_validate(
            {
                "id": "cmpl-1",
                "object": "chat.completion",
                "model": "mistral-model",
                "created": 1,
                "usage": USAGE,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "Ik zoek het op.",
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "function": {
                                        "name": "get_company_facts",
                                        "arguments": '{"topics": ["x"]}',
                                    },
                                }
                            ],
                        },
                    }
                ],
            }
        )
    )
    for field in ("text", "tool_calls", "stop_reason", "usage", "model", "request_id"):
        assert getattr(got, field) == getattr(plain, field)
    assert got.tool_calls == (ToolCall("c1", "get_company_facts", {"topics": ["x"]}),)
    assert got.raw.content == "Ik zoek het op."  # replayable assistant message


def test_mistral_stream_with_text_only_and_length_stop():
    events = [chunk({"content": "{"}), chunk({"content": "}"}, finish="length", usage=USAGE)]
    got = mistral_adapter.assemble_stream(events)
    assert (got.text, got.stop_reason, got.tool_calls) == ("{}", "max_tokens", ())


def test_a_mistral_stream_cut_short_is_a_non_retryable_error():
    with pytest.raises(ProviderError) as caught:
        mistral_adapter.assemble_stream([chunk({"content": "x"})])
    assert caught.value.retryable is False


def test_mistral_uses_chat_stream_only_when_asked():
    class Events:
        def __init__(self, events):
            self.events = events

        def __enter__(self):
            return iter(self.events)

        def __exit__(self, *exc):
            return False

    used = []

    class Chat:
        def stream(self, **params):
            used.append("stream")
            return Events([chunk({"content": "ok"}, finish="stop", usage=USAGE)])

        def complete(self, **params):
            used.append("complete")
            raise AssertionError("not expected")

    provider = mistral_adapter.MistralProvider()
    provider._client = SimpleNamespace(chat=Chat())  # type: ignore[assignment]
    assert provider.send(request(stream=True)).text == "ok"
    assert used == ["stream"]


# --- timeouts are never retried -------------------------------------------------------


def test_a_timeout_is_sent_once_and_not_retried(tmp_path):
    provider = FakeProvider(TIMEOUT, reply())
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway)
    assert len(provider.requests) == 1 and gateway.sleeps == []
    record = log.records[0]
    assert (record.status, record.network_retries, record.failed_sends) == ("provider_error", 0, 1)


def test_a_connection_error_is_still_retried(tmp_path):
    provider = FakeProvider(http_error(None), reply())
    gateway, log = make_gateway(tmp_path, provider)
    screen(gateway)
    assert len(provider.requests) == 2
    assert (log.records[0].status, log.records[0].network_retries) == ("ok", 1)


def test_a_timeout_after_a_retry_is_not_retried_either(tmp_path):
    provider = FakeProvider(http_error(503), TIMEOUT, reply())
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway)
    assert len(provider.requests) == 2
    assert (log.records[0].network_retries, log.records[0].failed_sends) == (1, 2)


# --- failed sends are logged with a worst-case estimate -------------------------------


def test_a_timed_out_send_is_logged_at_its_worst_case(tmp_path):
    provider = FakeProvider(TIMEOUT)
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    record = log.records[0]
    sent: ProviderRequest = provider.requests[0]
    prompt_tokens = _estimate_input_tokens(sent)
    assert prompt_tokens > len(sent.system) / 3  # chars per token of 2.5, not a tiny figure
    expected = PRICES[HAIKU].cost(Usage(input_tokens=prompt_tokens, output_tokens=8_000))
    assert record.failed_send_estimate_usd == expected > Decimal("0.004")  # 8,000 * 0.50 / 1M
    assert record.cost_usd == 0 and record.output_tokens == 0  # the known cost stays known
    assert record.to_json()["failed_send_estimate_usd"] == str(expected)


def test_every_failed_send_is_counted_and_a_good_call_has_no_estimate(tmp_path):
    provider = FakeProvider(http_error(None), http_error(None), reply())
    gateway, log = make_gateway(tmp_path, provider)
    screen(gateway, max_tokens=8_000)
    record = log.records[0]
    one = PRICES[HAIKU].cost(
        Usage(input_tokens=_estimate_input_tokens(provider.requests[0]), output_tokens=8_000)
    )
    assert (record.status, record.failed_sends) == ("ok", 2)
    assert record.failed_send_estimate_usd == one * 2
    (tmp_path / "clean").mkdir()
    clean, clean_log = make_gateway(tmp_path / "clean", FakeProvider(reply()))
    screen(clean)
    assert clean_log.records[0].failed_sends == 0
    assert clean_log.records[0].failed_send_estimate_usd == 0


def test_the_estimate_grows_with_the_prompt():
    short = request(Message("user", text="a" * 100))
    long = request(Message("user", text="a" * 10_000))
    assert _estimate_input_tokens(long) > _estimate_input_tokens(short) + 3_000
    assert json.dumps(_estimate_input_tokens(short))  # an int


# --- the budget check before a retry (G1a) -------------------------------------------


def per_send(provider: FakeProvider, max_tokens: int) -> Decimal:
    return PRICES[HAIKU].cost(
        Usage(input_tokens=_estimate_input_tokens(provider.requests[0]), output_tokens=max_tokens)
    )


def test_a_budget_that_allows_every_send_changes_nothing(tmp_path):
    asked = []

    def budget(pending):
        asked.append(pending)
        return True

    provider = FakeProvider(http_error(None), http_error(None), reply())
    gateway, log = make_gateway(tmp_path, provider, budget=budget)
    screen(gateway, max_tokens=8_000)
    record = log.records[0]
    one = per_send(provider, 8_000)
    assert (record.status, record.failed_sends, record.network_retries) == ("ok", 2, 2)
    assert record.failed_send_estimate_usd == one * 2
    assert len(asked) == 2 and asked[0] == one * 2 and asked[1] == one * 3  # first send not asked


def test_a_refused_network_retry_is_not_sent_and_is_logged(tmp_path):
    provider = FakeProvider(http_error(None), http_error(None), reply())
    gateway, log = make_gateway(tmp_path, provider)
    one = None

    def budget(pending):
        return pending < one * 3  # room for two sends in all

    gateway.budget = budget
    first = FakeProvider(TIMEOUT)
    (tmp_path / "probe").mkdir()
    probe, _ = make_gateway(tmp_path / "probe", first)
    with pytest.raises(ProviderError):
        screen(probe, max_tokens=8_000)
    one = per_send(first, 8_000)
    with pytest.raises(BudgetExceeded) as caught:
        screen(gateway, max_tokens=8_000)
    assert len(provider.requests) == 2 and len(gateway.sleeps) == 1  # no third send
    record = log.records[0]
    assert (record.status, record.failed_sends) == ("provider_error", 2)
    assert record.error.endswith("; retry skipped: run cost cap")
    assert record.failed_send_estimate_usd == one * 2 and record.network_retries == 1
    assert caught.value.cost_usd == 0


def test_a_refused_validation_retry_is_logged_as_validation_failed(tmp_path):
    bad = reply({"decision": "maybe"})
    provider = FakeProvider(bad, reply())
    gateway, log = make_gateway(tmp_path, provider, budget=lambda pending: False)
    with pytest.raises(BudgetExceeded) as caught:
        screen(gateway)
    assert len(provider.requests) == 1
    record = log.records[0]
    assert (record.status, record.validation_retries) == ("validation_failed", 0)
    assert record.error.endswith("; retry skipped: run cost cap")
    assert record.cost_usd > 0 and caught.value.cost_usd == record.cost_usd  # billed usage kept


def test_the_pending_amount_includes_the_billed_cost_of_the_first_send(tmp_path):
    seen = []
    provider = FakeProvider(reply({"decision": "maybe"}), reply())
    gateway, log = make_gateway(tmp_path, provider, budget=lambda p: seen.append(p) or True)
    screen(gateway)
    assert seen[0] > log.records[0].cost_usd / 2 and len(seen) == 1
    assert seen[0] > PRICES[HAIKU].cost(
        Usage(1000, 200)
    )  # billed first send plus the retry's worst case


def test_the_estimate_counts_the_providers_raw_blocks():
    plain = request(Message("assistant", text="x"))
    with_raw = request(Message("assistant", text="x", raw=[{"type": "thinking", "x": "a" * 5_000}]))
    assert _estimate_input_tokens(with_raw) > _estimate_input_tokens(plain) + 1_500


# --- replies that bill nothing are booked at zero (G1a) ---------------------------------


def test_a_429_then_ok_is_counted_but_booked_at_zero(tmp_path):
    provider = FakeProvider(http_error(429), reply())
    gateway, log = make_gateway(tmp_path, provider)
    screen(gateway, max_tokens=8_000)
    record = log.records[0]
    assert (record.status, record.failed_sends, record.network_retries) == ("ok", 1, 1)
    assert record.failed_send_estimate_usd == 0


def test_two_503s_then_ok_are_booked_at_zero(tmp_path):
    provider = FakeProvider(http_error(503), http_error(503), reply())
    gateway, log = make_gateway(tmp_path, provider)
    screen(gateway, max_tokens=8_000)
    record = log.records[0]
    assert (record.failed_sends, record.failed_send_estimate_usd) == (2, 0)


def test_a_503_that_ends_the_call_is_still_zero(tmp_path):
    provider = FakeProvider(http_error(503), http_error(503), http_error(503), http_error(503))
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert (log.records[0].failed_sends, log.records[0].failed_send_estimate_usd) == (4, 0)


@pytest.mark.parametrize("status", [400, 404, 413, 422])
def test_any_http_error_reply_is_booked_at_zero(tmp_path, status):  # G1a widened by G7
    provider = FakeProvider(http_error(status))
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert (log.records[0].failed_sends, log.records[0].failed_send_estimate_usd) == (1, 0)


def test_a_timeout_and_a_connection_error_stay_at_worst_case(tmp_path):
    provider = FakeProvider(http_error(None), TIMEOUT)
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert log.records[0].failed_send_estimate_usd == per_send(provider, 8_000) * 2


def test_a_stream_cut_after_a_200_stays_at_worst_case(tmp_path):
    cut = ProviderError("stream ended before its final chunk", status_code=200, retryable=False)
    provider = FakeProvider(cut)
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert log.records[0].failed_send_estimate_usd == per_send(provider, 8_000) > 0


def test_the_budget_still_reserves_the_worst_case_after_a_zero_booked_failure(tmp_path):
    asked = []
    provider = FakeProvider(http_error(503), reply())
    gateway, log = make_gateway(
        tmp_path, provider, budget=lambda pending: asked.append(pending) or True
    )
    screen(gateway, max_tokens=8_000)
    assert asked == [per_send(provider, 8_000)]  # the retry's worst case, nothing booked before


# --- a timeout in the middle of a stream -----------------------------------------------


def test_a_mid_stream_httpx_timeout_is_not_retried_by_the_gateway(tmp_path):
    import httpx2

    class Broken(FakeStream):
        def get_final_message(self):
            raise httpx2.ReadTimeout("silent", request=httpx2.Request("POST", "https://x.invalid"))

    provider, messages = anthropic_provider(anthropic_message())
    messages.stream = lambda **params: Broken(None)  # type: ignore[method-assign]
    with pytest.raises(ProviderError) as caught:
        provider.send(request(stream=True))
    assert (caught.value.timed_out, caught.value.retryable) == (True, False)
    gateway, log = make_gateway(tmp_path, provider)
    with pytest.raises(ProviderError):
        screen(gateway, max_tokens=8_000)
    assert (log.records[0].failed_sends, log.records[0].network_retries) == (1, 0)
    assert gateway.sleeps == []


def test_timeout_constants_are_pinned():
    assert STREAM_IDLE_TIMEOUT_SECONDS == 300.0
    assert DEFAULT_TIMEOUT_SECONDS == 120.0
