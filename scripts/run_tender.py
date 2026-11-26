"""Run one snapshot tender through the pipeline and write its memo (not an eval).

    .venv/bin/python scripts/run_tender.py --id 410334 --kb kb --max-cost-usd 3

Steps: hard filter, screening, extraction, matching, memo. Every model call goes through the
gateway with the real prompts and is logged to `llm_calls`; the cost by stage is read back from
that log. Writes only under data/eval_memos/<id>/: `run.json`, `screening.json`,
`extraction.json`, `matching.json`, `memo.json` and `memo.md` (each only if its step finished).
Reads the snapshot (data/snapshot/) and the KB folder; writes nothing there.

`--kb` and `--max-cost-usd` are required. The cost cap is hard: before each model call its
worst case (1 + validation retries sends, each with the prompt estimate + max_tokens in and
max_tokens out) is added to the running cost, and the run stops when that would pass the cap.
The running cost is the logged cost plus the worst case of every failed or timed-out send
(estimated input tokens + max_tokens of output; decision G1), counted when it happens.
Inside a call, the gateway also asks before every network retry and the validation retry
(`Gateway.budget`): the committed cost plus this call's booked cost, including failed sends,
plus the retry's worst case must stay within the cap, or the retry is skipped and the run stops
(decision G1a). The up-front figures are estimates, not bounds. Contact names are redacted
from everything a model receives.
The KB folder holds unreviewed drafts (decision SD8); the Markdown says so in its first line.

Exit codes: 0 finished, 1 a step failed, 2 usage or data error, 3 stopped by the cost cap.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.loop import MATCH_MAX_STEPS, MATCH_TOKEN_BUDGET  # noqa: E402
from agent.snapshot_backend import SnapshotToolBackend  # noqa: E402
from evals.budget import (  # noqa: E402
    DEFAULT_KNOCKOUTS,
    GATEWAY_BLOCK_CHARS,
    MAP_OUTPUT_TOKENS,
    MAP_SECTION_CHARS,
    MATCH_EXPECTED_STEPS,
    MATCH_EXPECTED_TOKENS,
    MATCH_OUTPUT_TOKENS,
    MEMO_CALLS,
    MEMO_INPUT_TOKENS,
    MEMO_OUTPUT_TOKENS,
    REDUCE_OUTPUT_TOKENS,
    SCREEN_NOTICE_ALLOWANCE_CHARS,
    SCREEN_OUTPUT_TOKENS,
    Estimate,
    RunLog,
    _key_document_chars,
    prompt_chars,
    tokens,
)
from evals.snapshot import (  # noqa: E402
    SnapshotError,
    SnapshotTender,
    as_of_date,
    load_tender,
    open_snapshot,
)
from evals.targets import _memo_step  # noqa: E402
from ingest.parsing import start_of_day  # noqa: E402
from llm.client import (  # noqa: E402
    DEFAULT_MAX_TOKENS,
    VALIDATION_RETRIES,
    BudgetExceeded,
    CallContext,
    Gateway,
)
from llm.log import CallLog, JsonlCallLog  # noqa: E402
from llm.prices import PRICES, ModelPrice  # noqa: E402
from llm.prompts import PROMPTS_DIR, schema_json  # noqa: E402
from llm.providers.base import Usage  # noqa: E402
from llm.redact import Redactor  # noqa: E402
from pipeline.env import StepEnv  # noqa: E402
from pipeline.extract import extract  # noqa: E402
from pipeline.filter import apply_hard_filter  # noqa: E402
from pipeline.match import match_all  # noqa: E402
from pipeline.memo_render import render_markdown  # noqa: E402
from pipeline.prompt_specs import prompt_refs  # noqa: E402
from pipeline.screen import screen  # noqa: E402
from rag.embed import DEFAULT_MODEL, Embedder, EmbeddingUnavailable, load_embedder  # noqa: E402
from rag.kb import FileKb, KbError, load_kb  # noqa: E402
from rag.search import Searcher  # noqa: E402
from rag.snapshot_index import EMBED_CACHE_DIR, SnapshotChunkSource  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = ROOT / "data" / "snapshot"
OUT_DIR = ROOT / "data" / "eval_memos"
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_COST_CAP = 0, 1, 2, 3
KNOWN_OUTPUTS = (
    "run.json",
    "screening.json",
    "extraction.json",
    "matching.json",
    "memo.json",
    "memo.md",
)


class CostCapReached(Exception):
    """The next model call could pass `--max-cost-usd`. Raised before the call is made."""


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


class UsageError(Exception):
    pass


def _money(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("not an amount") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("the cost cap must be above 0")
    return value


def kb_counts(kb: FileKb) -> tuple[int, int]:
    """(files, files that are unreviewed drafts). A file is one `doc_slug`."""
    files: dict[str, bool] = {}
    for passage in kb.passages():
        files[passage.doc_slug] = files.get(passage.doc_slug, False) or passage.draft
    return len(files), sum(files.values())


def kb_line(kb_dir: Path, kb: FileKb, search_mode: str) -> str:
    files, drafts = kb_counts(kb)
    return (
        f"KB: {kb_dir} {kb.kb_version}, {drafts} of {files} files are unreviewed drafts; "
        f"search: {search_mode}."
    )


def cost_by_stage(log: RunLog) -> dict[str, dict[str, Any]]:
    stages: dict[str, dict[str, Any]] = {}
    for record in log.records:
        entry = stages.setdefault(
            record.stage, {"calls": 0, "usd": Decimal(0), "failed": 0, "est": Decimal(0)}
        )
        entry["calls"] += 1
        entry["usd"] += record.cost_usd
        entry["failed"] += record.failed_sends
        entry["est"] += record.failed_send_estimate_usd
    return {
        name: {
            "calls": e["calls"],
            "usd": str(e["usd"]),  # logged cost: usage known
            "failed_sends": e["failed"],
            "failed_send_estimate_usd": str(e["est"]),  # worst case, usage unknown
        }
        for name, e in sorted(stages.items())
    }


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


def cost_lines(run_log: RunLog, cap: Decimal) -> list[str]:
    """The cost printout: by stage, logged, failed-send estimates, total against the cap."""
    lines: list[str] = []
    for name, entry in cost_by_stage(run_log).items():
        lines.append(f"  {name:<18} {entry['calls']:>3} calls  USD {entry['usd']}")
        if entry["failed_sends"]:
            lines.append(
                f"  {'':<18} {entry['failed_sends']:>3} failed sends  "
                f"worst-case estimate USD {entry['failed_send_estimate_usd']}"
            )
    lines.append(f"  logged USD {run_log.spent}")
    lines.append(f"  failed-send estimates USD {run_log.estimated}")
    lines.append(f"  total USD {run_log.committed} of {cap}")
    return lines


def estimate_one(
    tender: SnapshotTender,
    stage1_model: str,
    stage2_model: str,
    prompts: Mapping[str, Any],
    prompts_dir: Path,
) -> Estimate:
    """Estimated cost of one tender, from the figures and rules of `estimate_run` (an estimate:
    the matching count is the default of 10 knock-outs, not the real one)."""
    estimate = Estimate(PRICES)
    titles = len(tender.notice.title or "") + sum(len(x.title or "") for x in tender.notice.lots)
    estimate.add(
        "screening",
        stage1_model,
        calls=1,
        tokens_in=tokens(
            prompt_chars("screen", prompts, prompts_dir) + titles + SCREEN_NOTICE_ALLOWANCE_CHARS
        ),
        tokens_out=SCREEN_OUTPUT_TOKENS,
    )
    if not tender.docs.readable:
        return estimate
    sections = -(-_key_document_chars(tender) // MAP_SECTION_CHARS)
    estimate.add(
        "extraction_map",
        stage2_model,
        calls=sections,
        tokens_in=tokens(prompt_chars("extract_map", prompts, prompts_dir) + MAP_SECTION_CHARS),
        tokens_out=MAP_OUTPUT_TOKENS,
    )
    estimate.add(
        "extraction_reduce",
        stage2_model,
        calls=1 if sections else 0,
        tokens_in=tokens(prompt_chars("extract_reduce", prompts, prompts_dir))
        + sections * MAP_OUTPUT_TOKENS,
        tokens_out=REDUCE_OUTPUT_TOKENS,
    )
    estimate.add(
        "matching",
        stage2_model,
        calls=DEFAULT_KNOCKOUTS * MATCH_EXPECTED_STEPS,
        tokens_in=MATCH_EXPECTED_TOKENS // MATCH_EXPECTED_STEPS,
        tokens_out=MATCH_OUTPUT_TOKENS,
        upper_calls=DEFAULT_KNOCKOUTS * MATCH_MAX_STEPS,
        upper_in=MATCH_TOKEN_BUDGET // MATCH_MAX_STEPS,
    )
    estimate.add(
        "memo",
        stage2_model,
        calls=MEMO_CALLS,
        tokens_in=MEMO_INPUT_TOKENS // MEMO_CALLS,
        tokens_out=MEMO_OUTPUT_TOKENS // MEMO_CALLS,
    )
    return estimate


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _dump(model: Any) -> Any:
    return json.loads(model.model_dump_json())


def _default_gateway(log: CallLog) -> Gateway:
    from llm.providers import default_providers  # the SDKs load only for a live run

    return Gateway(default_providers(), log)


def run_tender(
    *,
    publication_id: int,
    kb_dir: Path,
    max_cost_usd: Decimal,
    stage1_model: str,
    stage2_model: str,
    force: bool = False,
    overwrite: bool = False,
    snapshot_dir: Path = SNAPSHOT_DIR,
    out_dir: Path = OUT_DIR,
    cache_dir: Path = Path(EMBED_CACHE_DIR),
    prompts_dir: Path = PROMPTS_DIR,
    gateway_factory: Callable[[CallLog], Gateway] = _default_gateway,
    sink: CallLog | None = None,
    embedder_loader: Callable[[str], Embedder] = load_embedder,
    out: Callable[[str], None] = print,
) -> int:
    for model in (stage1_model, stage2_model):
        if model not in PRICES:
            raise UsageError(f"no price row for model {model!r}; add one to llm/prices.py")
    snapshot = open_snapshot(snapshot_dir)
    tender = load_tender(snapshot, publication_id)
    try:
        kb = load_kb(kb_dir)
    except KbError as exc:
        raise UsageError(str(exc)) from None
    prompts = prompt_refs()

    folder = out_dir / str(publication_id)
    existing = [p for p in folder.iterdir()] if folder.is_dir() else []
    if existing and not overwrite:
        raise UsageError(f"{folder} is not empty; use --overwrite to replace the files of a run")

    estimate = estimate_one(tender, stage1_model, stage2_model, prompts, prompts_dir)
    if estimate.expected_usd > max_cost_usd:
        raise UsageError(
            f"the expected cost USD {estimate.expected_usd:.2f} is over --max-cost-usd "
            f"{max_cost_usd}; nothing was called"
        )

    try:
        embedder: Embedder | None = embedder_loader(DEFAULT_MODEL)  # never downloads
    except EmbeddingUnavailable:
        embedder = None
    search_mode = "lexical" if embedder is None else "hybrid"
    source = SnapshotChunkSource(snapshot, embedder, kb, cache_dir)
    searcher = Searcher(source, embedder)

    run_log = RunLog(max_cost_usd, sink)
    gateway = capped_gateway(gateway_factory, run_log, max_cost_usd, prompts_dir)
    context = CallContext.new_run(tender_id=publication_id)  # one run ID for every call

    def env(model: str) -> StepEnv:
        return StepEnv(
            gateway=gateway,  # type: ignore[arg-type]
            model=model,
            prompts=prompts,
            context=context,
            redactor=Redactor(
                tender.contact_names,
                organisations=[b.name for b in tender.notice.buyers if b.name],
            ),
        )

    folder.mkdir(parents=True, exist_ok=True)
    for name in KNOWN_OUTPUTS:  # only the files a run writes; anything else stays
        (folder / name).unlink(missing_ok=True)
    files, drafts = kb_counts(kb)
    line = kb_line(kb_dir, kb, search_mode)
    report: dict[str, Any] = {
        "tender_id": publication_id,
        "snapshot_version": snapshot.version,
        "snapshot_sha256": snapshot.sha256,
        "kb_dir": str(kb_dir),
        "kb_version": kb.kb_version,
        "kb_files": files,
        "kb_draft_files": drafts,
        "search_mode": search_mode,
        "stage1_model": stage1_model,
        "stage2_model": stage2_model,
        "max_cost_usd": str(max_cost_usd),
        "run_id": str(context.run_id),
        "expected_cost_usd": str(estimate.expected_usd),
        "upper_bound_cost_usd": str(estimate.upper_bound_usd),
        "stages_completed": [],
        "stop_reason": None,
        "screening_decision": None,
        "forced": False,  # SD9 (b): the run went on only because of --force-after-screening
        "forced_codes": [],
        "recommendation": None,
        "files": [],
    }

    def save(name: str, value: Any) -> None:
        _write_json(folder / name, value)
        report["files"].append(name)

    def finish(code: int, reason: str | None) -> int:
        report["stop_reason"] = reason
        report["cost_by_stage"] = cost_by_stage(run_log)
        report["cost_usd"] = str(run_log.spent)
        report["failed_send_estimate_usd"] = str(run_log.estimated)
        report["cost_committed_usd"] = str(run_log.committed)
        _write_json(folder / "run.json", report)
        out(line)
        out(f"run_id {context.run_id}")
        out(
            f"estimate (not a bound): expected USD {estimate.expected_usd:.2f}, "
            f"upper bound USD {estimate.upper_bound_usd:.2f}"
        )
        out(f"tender {publication_id}: snapshot {snapshot.version}, stop reason: {reason}")
        for cost_line in cost_lines(run_log, max_cost_usd):
            out(cost_line)
        out(f"written: {folder}")
        return code

    def force_past(code: str) -> None:
        report["forced_codes"].append(code)
        report["forced"] = True

    def done(stage: str) -> None:
        report["stages_completed"].append(stage)

    try:
        filtered = apply_hard_filter(
            tender.notice,
            sluitingsdatum=tender.sluitingsdatum,
            tenderned_matched=tender.tenderned is not None,
            now=start_of_day(as_of_date(tender.notice)),
        )
        done("filter")
        if not filtered.passed:
            if not force:
                return finish(EXIT_OK, "filtered_out")
            force_past("forced_after_filter")
            report["forced_filter_failures"] = [
                {"rule": name, "reason": rule.reason, "raw": rule.raw}
                for name, rule in filtered.rules.items()
                if rule.outcome == "fail"
            ]
        screening = screen(tender.notice, filtered, env(stage1_model))
        report["screening_decision"] = screening.decision
        save("screening.json", _dump(screening))
        done("screening")
        if screening.decision == "reject":
            if not force:
                return finish(EXIT_OK, "screening_reject")
            force_past("forced_after_screening")

        extraction = matching = None
        if tender.docs.readable:
            extraction = extract(tender.docs, env(stage2_model))
            save("extraction.json", _dump(extraction))
            done("extraction")
            backend = SnapshotToolBackend(tender, searcher, kb)
            matching = match_all(extraction, backend=backend, env=env(stage2_model))
            if gateway.tripped:  # some loops were cut short: the result is not a full match
                return finish(EXIT_COST_CAP, "cost_cap")
            save("matching.json", _dump(matching))
            done("matching")
        memo = _memo_step(kb)(
            tender.notice,
            tender.sluitingsdatum,
            tender.tenderned,
            tender.docs,
            extraction,
            matching,
            env(stage2_model),
        )
        if gateway.tripped:
            return finish(EXIT_COST_CAP, "cost_cap")
        if report["forced_codes"]:  # the one place forced runs are marked on the memo (SD9 b)
            memo = memo.model_copy(
                update={
                    "limitations": [
                        *memo.limitations,
                        *(c for c in report["forced_codes"] if c not in memo.limitations),
                    ]
                }
            )
        kinds = {d.document_id: d.page_kind for d in tender.docs.documents if d.page_kind}
        save("memo.json", _dump(memo))
        (folder / "memo.md").write_text(
            f"{line}\n\n{render_markdown(memo, kinds)}", encoding="utf-8"
        )
        report["files"].append("memo.md")
        report["recommendation"] = memo.recommendation
        done("memo")
    except CostCapReached:
        return finish(EXIT_COST_CAP, "cost_cap")
    except Exception as exc:  # noqa: BLE001 - recorded by type only; its text may hold tender text
        if gateway.tripped:
            return finish(EXIT_COST_CAP, "cost_cap")
        return finish(EXIT_FAILED, f"failed:{type(exc).__name__}")
    return finish(EXIT_OK, None)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/run_tender.py", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--id", type=int, required=True, help="publication ID in the snapshot")
    parser.add_argument("--kb", type=Path, required=True, help="company KB folder (no default)")
    parser.add_argument("--max-cost-usd", type=_money, required=True, help="hard cost cap")
    parser.add_argument("--stage1-model", default="claude-haiku-5-5", help="screening model")
    parser.add_argument("--stage2-model", default="claude-sonnet-5-5", help="stage 2 model")
    parser.add_argument(
        "--force-after-screening",
        action="store_true",
        help="go on to extraction after a filter failure or a screening reject",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace the files of an earlier run in data/eval_memos/<id>/",
    )
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT_DIR)
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="folder for data/eval_memos")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    gateway_factory: Callable[[CallLog], Gateway] = _default_gateway,
    sink: CallLog | None = None,
    embedder_loader: Callable[[str], Embedder] = load_embedder,
    out: Callable[[str], None] = print,
    cache_dir: Path = Path(EMBED_CACHE_DIR),
) -> int:
    args = _parser().parse_args(argv)
    try:
        return run_tender(
            publication_id=args.id,
            kb_dir=args.kb,
            max_cost_usd=args.max_cost_usd,
            stage1_model=args.stage1_model,
            stage2_model=args.stage2_model,
            force=args.force_after_screening,
            overwrite=args.overwrite,
            snapshot_dir=args.snapshot,
            out_dir=args.out,
            cache_dir=cache_dir,
            gateway_factory=gateway_factory,
            sink=JsonlCallLog() if sink is None and gateway_factory is _default_gateway else sink,
            embedder_loader=embedder_loader,
            out=out,
        )
    except (UsageError, SnapshotError) as exc:
        out(f"run_tender: {exc}")
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
