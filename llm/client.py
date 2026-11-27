"""The LLM gateway: the single entry point for every model call.

One call does, in order: load the prompt file, wrap untrusted text as data, redact, send
(with network retries), check the stop reason, validate against the Pydantic schema (one
retry), clear every citation's `verified` flag, price, log, return. The gateway never
executes a tool and has no write path other than its own call log: tool calls are handed
back to the caller.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, TypeVar, get_args
from uuid import UUID, uuid4

from pydantic import BaseModel, ValidationError

from llm.env import read_key
from llm.log import CallLog, LlmCallRecord, PayloadStore, Status
from llm.prices import PRICES, ModelPrice
from llm.prompts import (
    GATEWAY_PROMPT_VERSION,
    PROMPTS_DIR,
    PromptRef,
    UntrustedText,
    data_tag,
    load_prompt,
    schema_json,
    wrap_untrusted,
)
from llm.providers.base import (
    Message,
    Provider,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
    ToolCall,
    ToolSpec,
    Usage,
)
from llm.redact import Redactor
from llm.verified import reset_verified

T = TypeVar("T", bound=BaseModel)

Stage = Literal[
    "screening",
    "extraction_map",
    "extraction_reduce",
    "matching",
    "memo",
    "chat",
    "judge",
    "doc_classify",
]

MAX_ATTEMPTS = 4  # one request plus at most three network retries
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0
RETRY_AFTER_CAP_SECONDS = 60.0
VALIDATION_RETRIES = 1
DEFAULT_MAX_TOKENS = 16000
# Calls that may write more than this many tokens are streamed (DECISIONS.md G1): one long
# non-streamed reply gives no sign of life for minutes and then times out as a whole.
STREAM_ABOVE_MAX_TOKENS = 4_000
# `timeout` is a per-read limit, the longest the provider may stay silent, not a total. A plain
# call is silent until the whole reply is ready, so it keeps the longer limit. A stream sends
# chunks once output starts, but thinking runs at the model default and can be silent before the
# first output, so the idle limit is generous (DECISIONS.md G1 amended). A timeout is still never
# retried and is booked at worst case.
DEFAULT_TIMEOUT_SECONDS = 120.0
STREAM_IDLE_TIMEOUT_SECONDS = 300.0
# Prompt size for the worst-case estimate of a failed send: fewer characters per token than real
# text, so the estimate is on the high side (the same figure as scripts/run_tender.py).
ESTIMATE_CHARS_PER_TOKEN = Decimal("2.5")

RETRY_SKIPPED = "retry skipped: run cost cap"

KEY_ENV_VARS = ("APP_ANTHROPIC_API_KEY", "MISTRAL_API_KEY", "OPENAI_API_KEY")
PAYLOAD_DIR_ENV = "LLM_PAYLOAD_DIR"
_KEY_SHAPE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")
_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```$", re.DOTALL)


class GatewayError(Exception):
    """Base class for errors raised by the gateway itself.

    `usage` and `cost_usd` hold what the failed call was billed (for example a truncated
    reply), so a caller that keeps a budget can count it.
    """

    usage: Usage = Usage()
    cost_usd: Decimal = Decimal(0)


class UnknownModelError(GatewayError):
    """The model has no price row or no configured provider. Nothing was sent."""


class BudgetExceeded(GatewayError):
    """A retry was skipped because the caller's budget refused it (the run cost cap).

    `kind` is the retry that was skipped; `previous` says why a retry was needed.
    """

    def __init__(self, kind: Literal["network", "validation"], previous: str) -> None:
        super().__init__(f"{previous}; {RETRY_SKIPPED}")
        self.kind = kind
        self.previous = previous


class ModelRefusal(GatewayError):
    """The model declined to answer. Not retried."""


class OutputTruncated(GatewayError):
    """The answer hit the token limit. Not retried: the same request would fail again."""


class SchemaValidationError(GatewayError):
    """The answer failed schema validation on the first try and on the one retry."""

    def __init__(self, errors: list[str], text: str = "") -> None:
        super().__init__(f"model output failed validation {len(errors)} times")
        self.errors = errors
        self.text = text  # the last reply, unvalidated: a caller may salvage the valid parts


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who is calling. Required on every call so that every call is logged."""

    run_id: UUID
    tender_id: int | None = None
    eval_run_id: int | None = None

    def __post_init__(self) -> None:
        # The tag around untrusted text is derived from the run ID, so the ID must be one a
        # document author cannot predict: a random UUID, never a date, counter or name.
        if not isinstance(self.run_id, UUID) or self.run_id.version != 4:
            raise ValueError("run_id must be a random UUID (uuid4)")

    @classmethod
    def new_run(cls, tender_id: int | None = None, eval_run_id: int | None = None) -> CallContext:
        """A context with a fresh random run ID."""
        return cls(run_id=uuid4(), tender_id=tender_id, eval_run_id=eval_run_id)


@dataclass(frozen=True, slots=True)
class Step[T: BaseModel]:
    """Result of one agent-loop step: tool calls to run, or the final answer."""

    output: T | None  # the validated final answer, when a schema was given
    text: str
    tool_calls: tuple[ToolCall, ...]
    assistant: Message  # append this to the history unchanged
    usage: Usage
    cost_usd: Decimal


@dataclass(slots=True)
class _Tally:
    usage: Usage = Usage()
    cost: Decimal = Decimal(0)
    latency_ms: int = 0  # time inside provider.send, over every attempt
    backoff_ms: int = 0  # time waited between attempts; never part of latency_ms
    network_retries: int = 0
    failed_sends: int = 0
    failed_estimate: Decimal = Decimal(0)  # worst case of the sends that gave no usage
    validation_retries: int = 0
    stop_reason: str | None = None


class AccountError(BaseException):  # noqa: N818 - a stop signal, like CostCapReached
    """The provider refused the account: bad key (401), no permission (403) or no credit (400).

    Retrying or going on cannot help, so every run stops at once (DECISIONS.md G7). A
    `BaseException` so that the `except Exception` handlers in matching, the agent loop, memo
    fallbacks and eval cases cannot swallow it. The gateway has already logged the call (status
    `provider_error`, booked at zero) when it raises this. `reason` is a fixed phrase: the
    provider's own text is not kept.
    """

    def __init__(self, provider: str, status_code: int, reason: str) -> None:
        self.provider = provider
        self.status_code = status_code
        self.reason = reason
        super().__init__(self.summary)

    @property
    def summary(self) -> str:
        """The one line a script prints. Holds no key."""
        return f"{self.provider.capitalize()} account error {self.status_code}: {self.reason}"


def _account_reason(exc: ProviderError) -> str | None:
    """Why the provider refused the account, or None when this is not an account error."""
    code = exc.status_code
    if code == 401:
        return "API key rejected"
    if code == 403:
        return "permission denied"
    if code == 400 and "credit balance" in str(exc).lower():
        return "credit balance too low"
    return None


def _bills_nothing(exc: ProviderError) -> bool:
    """An HTTP error reply came back before any output: nothing was billed (G1a, widened G7).

    No status (timeout, connection error) or a stream cut after a 200 stays at worst case.
    """
    code = exc.status_code
    return code is not None and code >= 300


def build_system_prompt(
    prompt: PromptRef,
    variables: Mapping[str, str],
    schema: type[BaseModel] | None,
    tag: str,
    prompts_dir: Path = PROMPTS_DIR,
) -> str:
    """The system prompt of one call: the task prompt, the data rule and the output schema.
    The one place it is built; the map cache (scripts/run_tender.py) hashes it for its key."""

    def gateway_prompt(name: str, values: Mapping[str, str]) -> str:
        return load_prompt(PromptRef(name, GATEWAY_PROMPT_VERSION), values, prompts_dir)

    parts = [
        load_prompt(prompt, variables, prompts_dir),
        gateway_prompt("gateway_data_rule", {"tag": tag}),
    ]
    if schema is not None:
        parts.append(gateway_prompt("gateway_schema", {"schema": schema_json(schema)}))
    return "\n\n".join(parts)


class Gateway:
    def __init__(
        self,
        providers: Mapping[str, Provider],
        log: CallLog,
        *,
        prices: Mapping[str, ModelPrice] = PRICES,
        prompts_dir: Path = PROMPTS_DIR,
        payload_store: PayloadStore | None = None,
        secrets: Iterable[str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] = random.random,
        budget: Callable[[Decimal], bool] | None = None,
    ) -> None:
        self._providers = dict(providers)
        self._log = log
        self._prices = prices
        self._prompts_dir = prompts_dir
        if payload_store is None and os.environ.get(PAYLOAD_DIR_ENV):
            payload_store = PayloadStore(Path(os.environ[PAYLOAD_DIR_ENV]))
        self._payloads = payload_store
        # Key values are held only so they can be removed from error text before logging.
        if secrets is None:
            secrets = (read_key(name) or "" for name in KEY_ENV_VARS)
        self._secrets = tuple(s for s in secrets if len(s) >= 8)
        self._sleep = sleep
        self._clock = clock
        self._jitter = jitter
        # Asked before every send except the first of a call, with the money this call would
        # have booked if that send also fails: False skips the send (BudgetExceeded). It may be
        # set after construction, because a caller builds the log the budget reads later.
        self.budget = budget

    # --- public entry points -------------------------------------------------------

    def call(
        self,
        *,
        task: Stage,
        prompt: PromptRef,
        data: Sequence[UntrustedText],
        schema: type[T],
        model: str,
        redactor: Redactor,
        context: CallContext,
        variables: Mapping[str, str] | None = None,
        effort: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout: float | None = None,
    ) -> T:
        """One model call. Returns the validated schema object."""
        step = self._run(
            task=task,
            prompt=prompt,
            variables=variables or {},
            data=data,
            history=(),
            tools=(),
            schema=schema,
            model=model,
            redactor=redactor,
            context=context,
            step_index=0,
            effort=effort,
            max_tokens=max_tokens,
            timeout=timeout,
        )
        assert step.output is not None
        return step.output

    def step(
        self,
        *,
        task: Stage,
        prompt: PromptRef,
        data: Sequence[UntrustedText],
        history: Sequence[Message],
        tools: Sequence[ToolSpec],
        model: str,
        redactor: Redactor,
        context: CallContext,
        step_index: int,
        final_schema: type[T] | None = None,
        variables: Mapping[str, str] | None = None,
        effort: str | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        timeout: float | None = None,
    ) -> Step[T]:
        """One step of an agent loop. The caller runs the tools; the gateway never does.

        `history` is every turn after the opening one: the `assistant` message of each
        earlier step, each followed by a user message holding the tool results.
        """
        return self._run(
            task=task,
            prompt=prompt,
            variables=variables or {},
            data=data,
            history=history,
            tools=tools,
            schema=final_schema,
            model=model,
            redactor=redactor,
            context=context,
            step_index=step_index,
            effort=effort,
            max_tokens=max_tokens,
            timeout=timeout,
        )

    # --- the one send path ---------------------------------------------------------

    def _run(
        self,
        *,
        task: str,
        prompt: PromptRef,
        variables: Mapping[str, str],
        data: Sequence[UntrustedText],
        history: Sequence[Message],
        tools: Sequence[ToolSpec],
        schema: type[T] | None,
        model: str,
        redactor: Redactor,
        context: CallContext,
        step_index: int,
        effort: str | None,
        max_tokens: int,
        timeout: float | None,
    ) -> Step[T]:
        if task not in get_args(Stage):
            raise ValueError(f"unknown task: {task!r}")
        if not data:
            raise ValueError("data must hold at least one UntrustedText")
        price = self._prices.get(model)
        if price is None:
            raise UnknownModelError(f"no price row for model {model!r}; add one to llm/prices.py")
        provider = self._providers.get(price.provider)
        if provider is None:
            raise UnknownModelError(f"no provider configured for {price.provider!r}")

        tag = data_tag(context.run_id)
        system = redactor.redact(self._system_prompt(prompt, variables, schema, tag))
        opening = Message("user", text=redactor.redact(wrap_untrusted(data, tag)))
        messages = [opening, *(self._outbound(m, redactor, tag) for m in history)]

        stream = max_tokens > STREAM_ABOVE_MAX_TOKENS
        if timeout is None:
            timeout = STREAM_IDLE_TIMEOUT_SECONDS if stream else DEFAULT_TIMEOUT_SECONDS
        tally = _Tally()
        status: Status = "ok"
        error: str | None = None
        errors: list[str] = []
        response: ProviderResponse | None = None
        exchanges: list[dict[str, Any]] = []
        try:
            while True:
                request = ProviderRequest(
                    model=model,
                    system=system,
                    messages=tuple(messages),
                    tools=tuple(tools),
                    max_tokens=max_tokens,
                    effort=effort,
                    timeout=timeout,
                    stream=stream,
                )
                response = self._send(provider, request, tally, price)
                tally.usage += response.usage
                tally.cost += price.cost(response.usage)
                tally.stop_reason = response.stop_reason
                exchanges.append(_exchange(request, response, redactor))

                if response.stop_reason == "refusal":
                    status = "refused"
                    raise ModelRefusal(f"{model} declined the request")
                if response.stop_reason == "max_tokens":
                    status = "truncated"
                    raise OutputTruncated(f"{model} hit the limit of {max_tokens} output tokens")

                assistant = Message(
                    "assistant",
                    text=response.text,
                    tool_calls=response.tool_calls,
                    raw=response.raw,
                    provider=provider.name,
                )
                if response.tool_calls or schema is None:
                    return self._step(None, response, assistant, tally)
                try:
                    # A `verified` flag belongs to code: whatever the model wrote is dropped.
                    output = reset_verified(schema.model_validate_json(_json_text(response.text)))
                except ValidationError as exc:
                    errors.append(_validation_errors(exc))
                    if tally.validation_retries >= VALIDATION_RETRIES:
                        status = "validation_failed"
                        raise SchemaValidationError(errors, response.text) from None
                    tally.validation_retries += 1
                    retry_text = self._gateway_prompt("gateway_retry", {"errors": errors[-1]})
                    messages += [assistant, Message("user", text=retry_text)]
                    continue
                return self._step(output, response, assistant, tally)
        except AccountError as exc:
            status = "provider_error"
            error = self._scrub(f"AccountError {exc.status_code}: {exc.reason}")
            raise
        except ProviderError as exc:
            status = "provider_error"
            code = f" {exc.status_code}" if exc.status_code is not None else ""
            error = self._scrub(f"{type(exc).__name__}{code}: {exc}")
            raise
        except GatewayError as exc:
            if isinstance(exc, BudgetExceeded):
                status = "provider_error" if exc.kind == "network" else "validation_failed"
                if exc.kind == "validation":
                    tally.validation_retries -= 1  # the retry was counted, but never sent
                head = self._scrub(f"{type(exc).__name__}: {exc.previous}")
                error = head[: 300 - len(RETRY_SKIPPED) - 2] + f"; {RETRY_SKIPPED}"
            else:
                error = self._scrub(f"{type(exc).__name__}: {exc}")
            exc.usage, exc.cost_usd = tally.usage, tally.cost
            raise
        except Exception as exc:  # e.g. a missing key: never log a failed call as "ok"
            status = "provider_error"
            error = self._scrub(f"{type(exc).__name__}: {exc}")
            raise
        finally:
            self._write_log(
                task, prompt, model, provider.name, context, step_index, tally, status, error,
                response, redactor, exchanges,
            )  # fmt: skip

    def _send(
        self, provider: Provider, request: ProviderRequest, tally: _Tally, price: ModelPrice
    ) -> ProviderResponse:
        """Send with network retries. Separate from, and not counted as, the validation retry.

        Only the sends are timed. The wait before a retry goes to `backoff_ms`, so latency
        measures the provider and not how long a rate limit told us to wait.

        A failed send reports no usage, so it is booked at its worst case, except one that got
        an HTTP error reply (status 300 or more), which produced no output and bills nothing
        (G1a, widened by G7): it is counted and booked at zero. An account error (401, 403, no
        credit) is booked, then raised as `AccountError` and never retried. A timeout is never
        retried (the provider may still be generating); other retryable errors are, at most
        three times.
        """
        if tally.validation_retries:
            self._check_budget(
                request, tally, price, "validation", "model output failed validation"
            )
        for attempt in range(MAX_ATTEMPTS):
            started = self._clock()
            try:
                return provider.send(request)
            except ProviderError as exc:
                tally.failed_sends += 1
                if not _bills_nothing(exc):
                    tally.failed_estimate += price.cost(
                        Usage(
                            input_tokens=_estimate_input_tokens(request),
                            output_tokens=request.max_tokens,
                        )
                    )
                if (reason := _account_reason(exc)) is not None:
                    assert exc.status_code is not None
                    raise AccountError(provider.name, exc.status_code, reason) from None
                if not exc.retryable or attempt == MAX_ATTEMPTS - 1:
                    raise
                error = exc
            finally:
                tally.latency_ms += round((self._clock() - started) * 1000)
            self._check_budget(request, tally, price, "network", f"ProviderError: {error}")
            tally.network_retries += 1
            if error.retry_after is not None:
                delay = min(max(error.retry_after, 0.0), RETRY_AFTER_CAP_SECONDS)
            else:
                ceiling = min(BACKOFF_BASE_SECONDS * 2**attempt, BACKOFF_CAP_SECONDS)
                delay = ceiling * (0.5 + self._jitter() / 2)
            tally.backoff_ms += round(delay * 1000)
            self._sleep(delay)
        raise AssertionError("unreachable")

    def _check_budget(
        self,
        request: ProviderRequest,
        tally: _Tally,
        price: ModelPrice,
        kind: Literal["network", "validation"],
        previous: str,
    ) -> None:
        """Refuse a retry unless the budget allows this call's booked cost plus its worst case."""
        if self.budget is None:
            return
        worst = price.cost(
            Usage(input_tokens=_estimate_input_tokens(request), output_tokens=request.max_tokens)
        )
        if not self.budget(tally.cost + tally.failed_estimate + worst):
            raise BudgetExceeded(kind, previous)

    # --- helpers -------------------------------------------------------------------

    def _gateway_prompt(self, name: str, variables: Mapping[str, str]) -> str:
        return load_prompt(PromptRef(name, GATEWAY_PROMPT_VERSION), variables, self._prompts_dir)

    def _system_prompt(
        self, prompt: PromptRef, variables: Mapping[str, str], schema: type[T] | None, tag: str
    ) -> str:
        return build_system_prompt(prompt, variables, schema, tag, self._prompts_dir)

    @staticmethod
    def _outbound(message: Message, redactor: Redactor, tag: str) -> Message:
        """Prepare one history turn for sending."""
        if message.role == "assistant":
            # Sent back unchanged: it was produced from redacted input, and providers reject
            # conversations whose earlier assistant turns were edited.
            return message
        results = tuple(
            replace(
                result,
                content=redactor.redact(
                    wrap_untrusted([UntrustedText(f"tool:{result.name}", result.content)], tag)
                ),
            )
            for result in message.tool_results
        )
        return replace(message, text=redactor.redact(message.text), tool_results=results)

    @staticmethod
    def _step(
        output: T | None, response: ProviderResponse, assistant: Message, tally: _Tally
    ) -> Step[T]:
        return Step(
            output=output,
            text=response.text,
            tool_calls=response.tool_calls,
            assistant=assistant,
            usage=tally.usage,
            cost_usd=tally.cost,
        )

    def _scrub(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, "[KEY]")
        return _KEY_SHAPE.sub("[KEY]", text)[:300]

    def _write_log(
        self,
        task: str,
        prompt: PromptRef,
        model: str,
        provider_name: str,
        context: CallContext,
        step_index: int,
        tally: _Tally,
        status: Status,
        error: str | None,
        response: ProviderResponse | None,
        redactor: Redactor,
        exchanges: list[dict[str, Any]],
    ) -> None:
        calls = response.tool_calls if response is not None and status == "ok" else ()
        payload_path = None
        if self._payloads is not None and exchanges:
            payload_path = self._payloads.write({"stage": task, "exchanges": exchanges})
        self._log.write(
            LlmCallRecord(
                run_id=context.run_id,
                eval_run_id=context.eval_run_id,
                tender_id=context.tender_id,
                stage=task,
                provider=provider_name,
                model=model,
                prompt_name=prompt.name,
                prompt_version=prompt.version,
                step_index=step_index,
                input_tokens=tally.usage.prompt_tokens,
                output_tokens=tally.usage.output_tokens,
                cached_tokens=tally.usage.cache_read_tokens,
                cost_usd=tally.cost,
                latency_ms=tally.latency_ms,
                backoff_ms=tally.backoff_ms,
                tool_calls=[_redacted_call(c, redactor) for c in calls],
                stop_reason=tally.stop_reason,
                validation_retries=tally.validation_retries,
                network_retries=tally.network_retries,
                failed_sends=tally.failed_sends,
                failed_send_estimate_usd=tally.failed_estimate,
                status=status,
                error=error,
                payload_path=payload_path,
            )
        )


def _estimate_input_tokens(request: ProviderRequest) -> int:
    """Prompt tokens of one request, estimated from its characters (no tokenizer)."""
    chars = len(request.system)
    for message in request.messages:
        chars += len(message.text)
        chars += sum(len(r.content) for r in message.tool_results)
        chars += sum(len(json.dumps(c.arguments)) + len(c.name) for c in message.tool_calls)
        if message.raw is not None:  # the provider's own blocks go back on the wire too
            chars += len(json.dumps(message.raw, default=str))
    chars += sum(
        len(t.name) + len(t.description) + len(json.dumps(t.input_schema)) for t in request.tools
    )
    return int(Decimal(chars) / ESTIMATE_CHARS_PER_TOKEN) + 1


def _json_text(text: str) -> str:
    """The JSON object in a reply: strip a code fence and anything around the braces."""
    text = text.strip()
    if fenced := _FENCE.match(text):
        text = fenced.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    return text[start : end + 1] if 0 <= start < end else text


def _validation_errors(exc: ValidationError) -> str:
    """Location, message and type only: the rejected values are not echoed back."""
    return json.dumps(
        exc.errors(include_url=False, include_input=False, include_context=False),
        ensure_ascii=False,
        default=str,
    )[:4000]


def _redacted_call(call: ToolCall, redactor: Redactor) -> dict[str, Any]:
    arguments = json.loads(redactor.redact(json.dumps(call.arguments, ensure_ascii=False)))
    return {"name": call.name, "arguments": arguments}


def _exchange(
    request: ProviderRequest, response: ProviderResponse, redactor: Redactor
) -> dict[str, Any]:
    """One request and response for the payload store. Everything in it is redacted text."""
    return {
        "model": request.model,
        "system": request.system,
        "messages": [
            {
                "role": m.role,
                "text": m.text,
                "tool_calls": [_redacted_call(c, redactor) for c in m.tool_calls],
                "tool_results": [
                    {"name": r.name, "content": r.content, "is_error": r.is_error}
                    for r in m.tool_results
                ],
            }
            for m in request.messages
        ],
        "response": {
            "text": redactor.redact(response.text),
            "tool_calls": [_redacted_call(c, redactor) for c in response.tool_calls],
            "stop_reason": response.stop_reason,
            "request_id": response.request_id,
        },
    }
