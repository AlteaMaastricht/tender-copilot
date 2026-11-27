"""The cost cap and the dry-run estimate (docs/EVALS.md section 6).

`RunLog` is the call log an eval run hands to the gateway. It adds up what every call was
billed, failed calls included, so the runner can stop before the next case once the cap is
reached.

`estimate_run` counts the calls a run would make and prices them from `llm/prices.py`
without building a gateway, so no model can be called. Its token figures are listed in the
output. Extraction, matching and memo figures are measured on real runs (see the comments below);
the others are still first guesses.
"""

from __future__ import annotations

import contextlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, NamedTuple

from agent.loop import CHAT_MAX_STEPS, CHAT_TOKEN_BUDGET, MATCH_MAX_STEPS, MATCH_TOKEN_BUDGET
from evals.labels import Labels
from evals.metrics import FORMAL
from evals.snapshot import Snapshot, SnapshotTender, as_of_date, load_tender
from ingest.parsing import start_of_day
from llm.client import (
    DEFAULT_MAX_TOKENS,
    VALIDATION_RETRIES,
    BudgetExceeded,
    Gateway,
)
from llm.log import CallLog, LlmCallRecord
from llm.prices import PRICES, ModelPrice
from llm.prompts import PROMPTS_DIR, PromptRef, schema_json
from llm.providers.base import Usage
from pipeline.extract import MAP_WINDOW_CHARS
from pipeline.filter import apply_hard_filter
from pipeline.inputs import KEY_DOC_TYPES, READABLE
from pipeline.match import MATCH_BATCH_SIZE
from pipeline.prompt_specs import ALL, PromptSpec, company_sections

# --- cost cap ------------------------------------------------------------------


class RunLog:
    """A `CallLog` that keeps the run's records and the money spent so far."""

    def __init__(self, cap: Decimal | None = None, sink: CallLog | None = None) -> None:
        self.cap = cap
        self.records: list[LlmCallRecord] = []
        self.spent = Decimal(0)  # cost of the calls whose usage is known
        self.estimated = Decimal(0)  # worst case of failed sends, whose usage is not known
        self._sink = sink

    def write(self, record: LlmCallRecord) -> None:
        self.records.append(record)
        self.spent += record.cost_usd
        self.estimated += record.failed_send_estimate_usd
        if self._sink is not None:
            self._sink.write(record)

    @property
    def committed(self) -> Decimal:
        """Known cost plus the worst case of every failed send (DECISIONS.md G1)."""
        return self.spent + self.estimated

    @property
    def cap_reached(self) -> bool:
        return self.cap is not None and self.committed >= self.cap


# --- hard cap before every call (one implementation for run_tender and the eval runner) ---


class CostCapReached(BaseException):  # noqa: N818 - not an error; a stop signal
    """The next model call could pass `--max-cost-usd`. Raised before the call is made.

    A `BaseException` so that the `except Exception` handlers in pipeline steps and eval cases
    cannot swallow it: the run stops, and the eval runner drops the case it interrupted.
    """


CHARS_PER_TOKEN_LOW = Decimal("2.5")  # fewer chars per token than real text: over-estimates


def _text_chars(kwargs: Mapping[str, Any], prompts_dir: Path) -> int:
    """Characters one send holds, counted generously: prompt file, variables, schema, blocks."""
    chars = GATEWAY_BLOCK_CHARS
    with contextlib.suppress(OSError):  # a missing prompt fails in the gateway before any send
        chars += len((prompts_dir / kwargs["prompt"].filename).read_text(encoding="utf-8"))
    chars += sum(len(str(v)) for v in (kwargs.get("variables") or {}).values())
    if kwargs.get("schema") is not None:
        chars += len(schema_json(kwargs["schema"]))
    if kwargs.get("final_schema") is not None:
        chars += len(schema_json(kwargs["final_schema"]))
    chars += sum(len(item.label) + len(item.text) for item in kwargs.get("data", ()))
    for message in kwargs.get("history", ()):
        chars += len(message.text)
        chars += sum(len(result.content) for result in message.tool_results)
        chars += sum(
            len(json.dumps(call.arguments)) + len(call.name) for call in message.tool_calls
        )
        chars += len(json.dumps(message.raw, default=str)) if message.raw is not None else 0
    chars += sum(
        len(t.name) + len(t.description) + len(json.dumps(t.input_schema))
        for t in kwargs.get("tools", ())
    )
    return chars


def worst_case_cost(
    kwargs: Mapping[str, Any],
    prices: Mapping[str, ModelPrice] = PRICES,
    prompts_dir: Path = PROMPTS_DIR,
) -> Decimal:
    """The most one gateway call can bill: 1 + VALIDATION_RETRIES sends, each at its limits.

    Each send has input = estimated prompt tokens + max_tokens and output = max_tokens, priced
    with the model's own rates (the long-prompt rates above `long_prompt_over`).
    """
    price = prices[kwargs["model"]]
    limit = int(kwargs.get("max_tokens", DEFAULT_MAX_TOKENS))
    prompt = int(Decimal(_text_chars(kwargs, prompts_dir)) / CHARS_PER_TOKEN_LOW) + 1
    send = price.cost(Usage(input_tokens=prompt + limit, output_tokens=limit))
    return send * (1 + VALIDATION_RETRIES)


class CappedGateway:
    """Checks the running cost before every model call of the wrapped gateway.

    A call is refused when the money committed (logged cost plus the worst case of failed sends)
    plus its worst case would pass the cap, so the cap holds even when the call needs its
    validation retry. The before-call bound is the larger of that and the dearest earlier call
    (its cost plus its failed-send estimates). A retry the gateway refuses inside a call
    (`BudgetExceeded`) also sets `tripped` and becomes `CostCapReached`.
    """

    def __init__(
        self,
        inner: Gateway,
        log: RunLog,
        cap: Decimal,
        *,
        prices: Mapping[str, ModelPrice] = PRICES,
        prompts_dir: Path = PROMPTS_DIR,
    ) -> None:
        self._inner = inner
        self._log = log
        self._cap = cap
        self._prices = prices
        self._prompts_dir = prompts_dir
        self.tripped = False

    def _check(self, kwargs: Mapping[str, Any]) -> None:
        dearest = max(
            (r.cost_usd + r.failed_send_estimate_usd for r in self._log.records),
            default=Decimal(0),
        )
        bound = max(worst_case_cost(kwargs, self._prices, self._prompts_dir), dearest)
        if self._log.committed + bound > self._cap:
            self.tripped = True
            raise CostCapReached

    def call(self, **kwargs: Any) -> Any:
        self._check(kwargs)
        try:
            return self._inner.call(**kwargs)
        except BudgetExceeded:
            self.tripped = True
            raise CostCapReached from None

    def step(self, **kwargs: Any) -> Any:
        self._check(kwargs)
        try:
            return self._inner.step(**kwargs)
        except BudgetExceeded:
            self.tripped = True
            raise CostCapReached from None


def capped_gateway(
    gateway_factory: Callable[[CallLog], Gateway],
    run_log: RunLog,
    cap: Decimal,
    prompts_dir: Path = PROMPTS_DIR,
) -> CappedGateway:
    """The gateway wrapped in the hard cap, with the in-call retry budget wired (G1a)."""
    inner = gateway_factory(run_log)
    # Inside one call the gateway asks before each retry: the money already committed in the
    # log plus this call's booked cost and the retry's worst case must stay within the cap.
    inner.budget = lambda pending: run_log.committed + pending <= cap
    return CappedGateway(
        inner,  # type: ignore[arg-type]
        run_log,
        cap,
        prompts_dir=prompts_dir,
    )


# --- dry-run estimate ----------------------------------------------------------

CHARS_PER_TOKEN = 3  # conservative for Dutch text; no tokenizer dependency
GATEWAY_BLOCK_CHARS = 1_500  # the data rule and schema instructions around every prompt
SCREEN_NOTICE_ALLOWANCE_CHARS = 2_000  # description and CPV labels, not parsed yet
SCREEN_OUTPUT_TOKENS = 300
MAP_SECTION_CHARS = MAP_WINDOW_CHARS  # one definition, in pipeline/extract.py (PD1)
# Measured on 427081, 26 Nov 2026 (run 97405323, Sonnet): 7 map calls, mean output 6,686 tokens
# (max 12,341); mean input 14,107.
MAP_OUTPUT_TOKENS = 6_700
# Measured on 427081, 26 Nov 2026. Lower bound: truncated at 8,000 (the old max_tokens); the call
# now allows 32,000. Input was 33,214.
REDUCE_OUTPUT_TOKENS = 8_000
DEFAULT_KNOCKOUTS = 10  # per tender without knock-out labels
# Matching runs one loop per batch of up to MATCH_BATCH_SIZE evidence knock-outs (decision M1).
# Measured on run ebdd9e4d-fb55-4fc5-957c-18bb09a276a5 (L7, 427081, 27 Nov 2026, Sonnet), read
# from the local data/llm_calls.jsonl; no model call was made for these figures.
# Matching: 2 loops, 4 calls (2 steps per loop: one tool round, then the answer), so 2 expected
# steps per batch. Input tokens per call: step 0 7,933 and 7,815, step 1 11,189 and 10,566; mean
# 9,376, rounded to 9,400. Output tokens per call: 252, 2,085, 189 and 1,992; mean 1,130 (step 0
# about 220, final answer about 2,040). Both are means over the 4 calls, as the estimate prices
# every step alike. The upper bounds (MATCH_MAX_STEPS, MATCH_TOKEN_BUDGET) are unchanged: they are
# above the measured values.
# Memo: 2 calls, memo v1 (38,152 in, 12,595 out) and memo_reason v1 (13,135 in, 704 out); totals
# 51,287 in and 13,299 out, rounded to 51,300 and 13,300; cost USD 0.2356 (0.202254 + 0.033310).
# These were memo_v1 prompts. The memo_v2 prompts (step M2) are somewhat longer; no adjustment is
# made here, to be replaced by the first measured memo_v2 run.
MATCH_BATCH_EXPECTED_STEPS = 2
MATCH_STEP_INPUT_TOKENS = 9_400
MATCH_STEP_OUTPUT_TOKENS = 1_130
MEMO_CALLS = 2
MEMO_INPUT_TOKENS = 51_300  # per tender, over both calls
MEMO_OUTPUT_TOKENS = 13_300
JUDGE_INPUT_TOKENS = 8_000
JUDGE_OUTPUT_TOKENS = 500
CHAT_EXPECTED_STEPS = 3
CHAT_EXPECTED_TOKENS = 20_000
CHAT_OUTPUT_TOKENS = 500
RETRY_FACTOR = 2  # upper bound: every single call needs its one validation retry

ASSUMPTIONS: dict[str, Any] = {
    "chars_per_token": CHARS_PER_TOKEN,
    "screening": "1 call per tender that passes the hard filter; prompt = prompt file, "
    f"company sections, schema, notice titles + {SCREEN_NOTICE_ALLOWANCE_CHARS} chars; "
    f"output {SCREEN_OUTPUT_TOKENS} tokens",
    "extraction_map": f"1 call per {MAP_SECTION_CHARS} chars of guideline, requirements and "
    f"Q&A text; output {MAP_OUTPUT_TOKENS} tokens",
    "extraction_reduce": f"1 call per tender; input = the map outputs; output "
    f"{REDUCE_OUTPUT_TOKENS} tokens",
    "matching": f"per batch of {MATCH_BATCH_SIZE} evidence knock-outs (non-formal label count, "
    f"else {DEFAULT_KNOCKOUTS}; a count above the evidence count): expected "
    f"{MATCH_BATCH_EXPECTED_STEPS} steps of {MATCH_STEP_INPUT_TOKENS} prompt tokens and "
    f"{MATCH_STEP_OUTPUT_TOKENS} output tokens; upper bound {MATCH_MAX_STEPS} steps and "
    f"{MATCH_TOKEN_BUDGET} tokens per batch (a run can pass its budget by one step)",
    "memo": f"{MEMO_CALLS} calls per tender; {MEMO_INPUT_TOKENS} tokens in, "
    f"{MEMO_OUTPUT_TOKENS} out",
    "judge": f"1 call per memo, only with a rubric and a judge model; {JUDGE_INPUT_TOKENS} "
    f"tokens in, {JUDGE_OUTPUT_TOKENS} out",
    "chat": f"per question: expected {CHAT_EXPECTED_STEPS} steps and {CHAT_EXPECTED_TOKENS} "
    f"prompt tokens; upper bound {CHAT_MAX_STEPS} steps and {CHAT_TOKEN_BUDGET} tokens",
    "edge_cases": "every edge-case tender that passes the hard filter is screened and "
    "analysed in full",
    "upper_bound": "every single call needs its one validation retry, and every agent loop "
    "runs to its limits",
}

SPECS: dict[str, PromptSpec] = {spec.ref.name: spec for spec in ALL}


@dataclass(slots=True)
class StageEstimate:
    calls: int = 0
    cost: Decimal = Decimal(0)
    calls_upper: int = 0
    cost_upper: Decimal = Decimal(0)


@dataclass(slots=True)
class Estimate:
    prices: Mapping[str, ModelPrice]
    stages: dict[str, StageEstimate] = field(default_factory=dict)

    def add(
        self,
        stage: str,
        model: str,
        *,
        calls: int,
        tokens_in: int,
        tokens_out: int,
        upper_calls: int | None = None,
        upper_in: int | None = None,
    ) -> None:
        """Add calls of one size. The upper bound defaults to one retry of each call."""
        if calls <= 0:
            return
        price = self.prices[model]
        entry = self.stages.setdefault(stage, StageEstimate())
        entry.calls += calls
        entry.cost += calls * price.cost(Usage(input_tokens=tokens_in, output_tokens=tokens_out))
        more = upper_calls if upper_calls is not None else calls * RETRY_FACTOR
        entry.calls_upper += more
        entry.cost_upper += more * price.cost(
            Usage(
                input_tokens=upper_in if upper_in is not None else tokens_in,
                output_tokens=tokens_out,
            )
        )

    @property
    def expected_usd(self) -> Decimal:
        return sum((stage.cost for stage in self.stages.values()), Decimal(0))

    @property
    def upper_bound_usd(self) -> Decimal:
        return sum((stage.cost_upper for stage in self.stages.values()), Decimal(0))

    def to_json(self) -> dict[str, Any]:
        return {
            "expected_usd": str(self.expected_usd),
            "upper_bound_usd": str(self.upper_bound_usd),
            "by_stage": {
                name: {
                    "calls": stage.calls,
                    "expected_usd": str(stage.cost),
                    "calls_upper": stage.calls_upper,
                    "upper_bound_usd": str(stage.cost_upper),
                }
                for name, stage in sorted(self.stages.items())
            },
            "assumptions": ASSUMPTIONS,
        }


class MatchingEstimate(NamedTuple):
    loops: int
    calls: int  # expected model calls
    tokens_in: int  # per call
    tokens_out: int  # per call
    calls_upper: int
    tokens_in_upper: int  # per call


def matching_estimate(evidence_count: int) -> MatchingEstimate:
    """Matching for `evidence_count` evidence knock-outs: ceil(n / 5) loops (decision M1).

    Expected: MATCH_BATCH_EXPECTED_STEPS calls per loop. Upper bound: MATCH_MAX_STEPS calls per
    loop at MATCH_TOKEN_BUDGET / MATCH_MAX_STEPS prompt tokens each. One definition for the
    eval dry run and for scripts/run_tender.py.
    """
    loops = math.ceil(max(evidence_count, 0) / MATCH_BATCH_SIZE)
    return MatchingEstimate(
        loops=loops,
        calls=loops * MATCH_BATCH_EXPECTED_STEPS,
        tokens_in=MATCH_STEP_INPUT_TOKENS,
        tokens_out=MATCH_STEP_OUTPUT_TOKENS,
        calls_upper=loops * MATCH_MAX_STEPS,
        tokens_in_upper=MATCH_TOKEN_BUDGET // MATCH_MAX_STEPS,
    )


def add_matching(estimate: Estimate, model: str, evidence_count: int) -> MatchingEstimate:
    figures = matching_estimate(evidence_count)
    estimate.add(
        "matching",
        model,
        calls=figures.calls,
        tokens_in=figures.tokens_in,
        tokens_out=figures.tokens_out,
        upper_calls=figures.calls_upper,
        upper_in=figures.tokens_in_upper,
    )
    return figures


def tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN)


def prompt_chars(name: str, prompts: Mapping[str, PromptRef], prompts_dir: Path) -> int:
    """Size of one system prompt: the prompt file, its company sections, schema and blocks."""
    spec = SPECS[name]
    text = (prompts_dir / prompts[name].filename).read_text(encoding="utf-8")
    profile = company_sections(spec.company_sections) if spec.company_sections else ""
    return len(text) + len(profile) + len(schema_json(spec.schema)) + GATEWAY_BLOCK_CHARS


def knockout_tenders(labels: Labels) -> list[int]:
    """The tenders with knock-out labels, in file order. Also the memo eval's tenders."""
    return list(dict.fromkeys(row.publication_id for row in labels.knockout.rows))


def _key_document_chars(tender: SnapshotTender) -> int:
    return sum(
        len(page.text)
        for doc in tender.docs.documents
        if doc.doc_type in KEY_DOC_TYPES
        and doc.extraction_status == READABLE
        and (doc.is_current or doc.doc_type == "qa")
        for page in doc.pages
    )


def estimate_run(
    *,
    snapshot: Snapshot,
    labels: Labels,
    suites: Sequence[str],
    limit: int | None,
    stage1_model: str,
    stage2_model: str,
    judge_model: str | None,
    prompts: Mapping[str, PromptRef],
    prompts_dir: Path,
    prices: Mapping[str, ModelPrice] = PRICES,
) -> Estimate:
    """Count and price the model calls of a run. Calls no model."""
    estimate = Estimate(prices)
    cache: dict[int, SnapshotTender] = {}

    def tender(publication_id: int) -> SnapshotTender:
        if publication_id not in cache:
            cache[publication_id] = load_tender(snapshot, publication_id)
        return cache[publication_id]

    def first[T](rows: Sequence[T]) -> Sequence[T]:
        return rows[:limit] if limit is not None else rows

    def passes(publication_id: int, today: Any = None) -> bool:
        item = tender(publication_id)
        return apply_hard_filter(
            item.notice,
            sluitingsdatum=item.sluitingsdatum,
            tenderned_matched=item.tenderned is not None,
            now=start_of_day(today or as_of_date(item.notice)),
        ).passed

    screened: set[tuple[int, Any]] = set()
    extract: set[int] = set()
    match: set[int] = set()
    memo: set[int] = set()
    judged: set[int] = set()
    questions = 0

    if "screening" in suites:
        screened |= {
            (row.publication_id, None)
            for row in first(labels.screening.rows)
            if passes(row.publication_id)
        }
    if "extraction" in suites:
        extract |= {row.publication_id for row in first(labels.extraction.rows)}
    labelled = first(knockout_tenders(labels))
    if "knockout" in suites:
        extract |= set(labelled)
        match |= {
            row.publication_id
            for row in labels.knockout.rows
            if row.expected_status is not None and row.publication_id in labelled
        }
    if "memo" in suites:
        memo |= set(labelled)
        if labels.rubric is not None and judge_model is not None:
            judged |= set(labelled)
    if "edge_cases" in suites:
        for case in first(labels.edge_cases.rows):
            if case.question:
                questions += 1
            elif passes(case.publication_id, case.as_of):
                screened.add((case.publication_id, case.as_of))
                memo.add(case.publication_id)
    # A memo needs extraction and matching, where the documents can be read.
    readable = {pid for pid in memo if tender(pid).docs.readable}
    extract |= readable
    match |= readable

    screen_prompt = prompt_chars("screen", prompts, prompts_dir)
    for publication_id, _ in sorted(screened, key=str):
        notice = tender(publication_id).notice
        titles = len(notice.title or "") + sum(len(lot.title or "") for lot in notice.lots)
        estimate.add(
            "screening",
            stage1_model,
            calls=1,
            tokens_in=tokens(screen_prompt + titles + SCREEN_NOTICE_ALLOWANCE_CHARS),
            tokens_out=SCREEN_OUTPUT_TOKENS,
        )

    map_prompt = prompt_chars("extract_map", prompts, prompts_dir)
    reduce_prompt = prompt_chars("extract_reduce", prompts, prompts_dir)
    for publication_id in sorted(extract):
        sections = math.ceil(_key_document_chars(tender(publication_id)) / MAP_SECTION_CHARS)
        estimate.add(
            "extraction_map",
            stage2_model,
            calls=sections,
            tokens_in=tokens(map_prompt + MAP_SECTION_CHARS),
            tokens_out=MAP_OUTPUT_TOKENS,
        )
        estimate.add(
            "extraction_reduce",
            stage2_model,
            calls=1 if sections else 0,
            tokens_in=tokens(reduce_prompt) + sections * MAP_OUTPUT_TOKENS,
            tokens_out=REDUCE_OUTPUT_TOKENS,
        )

    for publication_id in sorted(match):
        counted = sum(
            row.publication_id == publication_id and row.kind != FORMAL
            for row in labels.knockout.rows
        )
        requirements = counted or DEFAULT_KNOCKOUTS
        add_matching(estimate, stage2_model, requirements)

    estimate.add(
        "memo",
        stage2_model,
        calls=len(memo) * MEMO_CALLS,
        tokens_in=MEMO_INPUT_TOKENS // MEMO_CALLS,
        tokens_out=MEMO_OUTPUT_TOKENS // MEMO_CALLS,
    )
    if judge_model is not None:
        estimate.add(
            "judge",
            judge_model,
            calls=len(judged),
            tokens_in=JUDGE_INPUT_TOKENS,
            tokens_out=JUDGE_OUTPUT_TOKENS,
        )
    estimate.add(
        "chat",
        stage2_model,
        calls=questions * CHAT_EXPECTED_STEPS,
        tokens_in=CHAT_EXPECTED_TOKENS // CHAT_EXPECTED_STEPS,
        tokens_out=CHAT_OUTPUT_TOKENS,
        upper_calls=questions * CHAT_MAX_STEPS,
        upper_in=CHAT_TOKEN_BUDGET // CHAT_MAX_STEPS,
    )
    return estimate
