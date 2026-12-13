"""Run the evals on the frozen snapshot and append the result to `evals/results/`.

    python -m evals.run --stage1-model M1 --stage2-model M2 --max-cost-usd 5
    python -m evals.run --stage1-model M1 --stage2-model M2 --dry-run

The model is a run parameter and its provider follows from `llm/prices.py`, so the
three-provider comparison is this runner run three times. A live run needs a cost cap; a dry
run counts the calls and estimates the cost without building a gateway. Formulas, label
formats and the results file are described in docs/EVALS.md.

Exit codes: 0 finished, 2 usage, snapshot or label error, 3 stopped by the cost cap,
4 stopped by an account error (bad key, no credit).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

from evals import metrics
from evals.budget import RunLog, capped_gateway, estimate_run
from evals.labels import LabelError, LabelFile, Labels, load_all
from evals.report import (
    ResultsError,
    append_run,
    calls_summary,
    cost_summary,
    latency_summary,
    write_cases,
)
from evals.snapshot import Snapshot, SnapshotError, load_tender, open_snapshot
from evals.suites import SUITE_ORDER, Runner, SuiteResult, retrieval_mode, suite_score
from evals.targets import LEXICAL_MODES, WAITING_FOR, Targets, default_targets
from llm.client import Gateway
from llm.log import CallLog, JsonlCallLog
from llm.prices import PRICES, ModelPrice
from llm.prompts import PROMPTS_DIR, PromptError, PromptRef
from pipeline.prompt_specs import prompt_refs
from rag.embed import DEFAULT_MODEL as DEFAULT_EMBEDDING_MODEL
from rag.embed import MODELS, Embedder, EmbeddingUnavailable, load_embedder

ROOT = Path(__file__).resolve().parent.parent
EXIT_OK, EXIT_USAGE, EXIT_COST_CAP, EXIT_ACCOUNT = 0, 2, 3, 4
AS_OF_RULE = "published_plus_1_day"
SEARCHING_SUITES = frozenset({"knockout", "memo", "edge_cases"})  # steps that search the KB
SNAPSHOT_DIR = ROOT / "data" / "snapshot"
DATASETS_DIR = ROOT / "evals" / "datasets"
RESULTS_DIR = ROOT / "evals" / "results"
WEIGHTS_PATH = ROOT / "evals" / "weights.toml"
MEMO_DIR = ROOT / "data" / "eval_memos"  # git-ignored: memos hold tender text


class UsageError(Exception):
    """The run cannot start. Nothing was called and nothing was written."""


@dataclass(frozen=True, slots=True)
class RunConfig:
    stage1_model: str
    stage2_model: str
    judge_model: str | None = None
    max_cost_usd: Decimal | None = None
    dry_run: bool = False
    suites: tuple[str, ...] = SUITE_ORDER
    limit: int | None = None
    publication_ids: tuple[int, ...] | None = None  # only these tenders (P15)
    prompt_overrides: Mapping[str, str] = field(default_factory=dict)  # name -> version
    min_precision: float | None = None
    snapshot_dir: Path = SNAPSHOT_DIR
    datasets_dir: Path = DATASETS_DIR
    results_dir: Path = RESULTS_DIR
    weights_path: Path = WEIGHTS_PATH
    memo_dir: Path | None = None  # generated memos are saved only when this is given
    embedding_model: str = DEFAULT_EMBEDDING_MODEL
    embed_cache_dir: Path | None = None  # default data/embeddings


# --- inputs ---------------------------------------------------------------------


def git_state() -> tuple[str, bool]:
    """Short commit hash and whether the working tree has changes."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout.strip()  # fmt: skip
        status = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        env_commit = os.environ.get("APP_GIT_COMMIT", "")
        if env_commit and env_commit != "unknown":
            return env_commit[:7], False
        return "nogit", False
    return commit or "nogit", bool(status.strip())


def load_weights(path: Path) -> tuple[dict[str, float], float | None]:
    """The composite weights and the knock-out recall gate (None: not set)."""
    try:
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        weights = {name: float(value) for name, value in document["weights"].items()}
        minimum = document.get("gate", {}).get("min_knockout_recall")
    except (OSError, tomllib.TOMLDecodeError, KeyError, TypeError, ValueError):
        raise UsageError(f"{path.name} cannot be read as weights") from None
    if set(weights) != set(SUITE_ORDER):
        raise UsageError(f"{path.name} must give a weight for each of: {', '.join(SUITE_ORDER)}")
    if abs(sum(weights.values()) - 1) > 1e-9 or any(value < 0 for value in weights.values()):
        raise UsageError(f"the weights in {path.name} must be 0 or more and sum to 1")
    number = isinstance(minimum, int | float) and not isinstance(minimum, bool)
    if minimum is not None and not (number and 0 <= minimum <= 1):
        raise UsageError("min_knockout_recall must be a number between 0 and 1")
    return weights, None if minimum is None else float(minimum)


def resolve_prompts(overrides: Mapping[str, str], prompts_dir: Path) -> dict[str, PromptRef]:
    """Prompt name to the version this run uses. Every file must exist before any call."""
    try:
        prompts = prompt_refs(overrides)  # references are made only in the prompt registry
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    for ref in prompts.values():
        try:
            present = (prompts_dir / ref.filename).is_file()
        except PromptError as exc:
            raise UsageError(str(exc)) from None
        if not present:
            raise UsageError(f"prompt file not found: {ref.filename}")
    return prompts


def check_models(config: RunConfig, prices: Mapping[str, ModelPrice]) -> None:
    """A model without a price row cannot be called (llm/prices.py)."""
    for model in (config.stage1_model, config.stage2_model, config.judge_model):
        if model is not None and model not in prices:
            raise UsageError(f"no price row for model {model!r}; add one to llm/prices.py")


def check_labels(labels: Labels, snapshot: Snapshot) -> None:
    """Every label must point at a tender, and a document, that the snapshot holds."""
    for file in labels.files():
        for row in file.rows:
            if row.publication_id not in snapshot.tender_ids:
                raise UsageError(f"{file.name}: tender {row.publication_id} is not in the snapshot")
    wanted = [(r.publication_id, r.doc_key, labels.knockout.name) for r in labels.knockout.rows]
    wanted += [
        (row.publication_id, answer.doc_key, labels.retrieval.name)
        for row in labels.retrieval.rows
        for answer in row.answers
    ]
    docs = {pid: load_tender(snapshot, pid).docs for pid in {item[0] for item in wanted}}
    for publication_id, doc_key, name in wanted:
        if not docs[publication_id].has_doc_key(doc_key):
            raise UsageError(f"{name}: tender {publication_id} has no document {doc_key}")


def _label_files(labels: Labels) -> dict[str, LabelFile[Any]]:
    return {
        "retrieval": labels.retrieval,
        "screening": labels.screening,
        "extraction": labels.extraction,
        "knockout": labels.knockout,
        "memo": labels.knockout,
        "edge_cases": labels.edge_cases,
    }


def select_tenders(labels: Labels, suites: Sequence[str], ids: Sequence[int]) -> Labels:
    """Only the rows of the listed tenders. Every ID needs a row in every selected suite.

    A suite whose label file does not exist is skipped by the runner, so it is not checked.
    The files keep their sha256; their row counts are those of the selection.
    """
    wanted = set(ids)
    files = _label_files(labels)
    for name in SUITE_ORDER:
        file = files[name]
        if name not in suites or file.missing:
            continue
        found = {row.publication_id for row in file.rows}
        if absent := [pid for pid in dict.fromkeys(ids) if pid not in found]:
            raise UsageError(
                f"--ids: no label row in {file.name} (suite {name}) for tender "
                + ", ".join(str(pid) for pid in absent)
            )

    def keep[T](file: LabelFile[T]) -> LabelFile[T]:
        return replace(file, rows=tuple(r for r in file.rows if r.publication_id in wanted))  # type: ignore[attr-defined]

    return replace(
        labels,
        screening=keep(labels.screening),
        retrieval=keep(labels.retrieval),
        extraction=keep(labels.extraction),
        knockout=keep(labels.knockout),
        edge_cases=keep(labels.edge_cases),
    )


SUITE_STEPS: dict[str, tuple[str, ...]] = {
    "retrieval": ("search",),
    "screening": ("screen",),
    "extraction": ("extract",),
    "knockout": ("extract",),
    "memo": ("extract", "match", "memo"),
    "edge_cases": ("screen", "extract", "match", "memo"),  # plus chat when a case asks a question
}


def skipped_suites(suites: Sequence[str], labels: Labels, targets: Targets) -> dict[str, str]:
    """The suites a run would skip, with the reason the runner gives (no_labels, not_built)."""
    label_files = _label_files(labels)
    skipped: dict[str, str] = {}
    for name in SUITE_ORDER:
        if name not in suites:
            continue
        if label_files[name].missing:
            skipped[name] = "no_labels"
            continue
        needed = list(SUITE_STEPS[name])
        if name == "edge_cases" and any(case.question for case in labels.edge_cases.rows):
            needed.append("chat")
        if missing := targets.missing(needed):
            reasons = "; ".join(dict.fromkeys(WAITING_FOR[step] for step in missing))
            skipped[name] = f"not_built ({reasons})"
    return skipped


def list_docs(snapshot_dir: Path, publication_id: int, out: Callable[[str], None]) -> None:
    """Print the documents of one tender with their keys, for labelling."""
    tender = load_tender(open_snapshot(snapshot_dir), publication_id)
    out(f"tender {publication_id}: documents_access = {tender.docs.documents_access}")
    for doc in tender.docs.documents:
        out(
            f"  {doc.doc_key}  {doc.doc_type:<12} {doc.extraction_status:<11} "
            f"{len(doc.pages):>4} {doc.page_kind or 'page'}s  {doc.filename}"
        )


# --- the run --------------------------------------------------------------------


def _default_gateway(log: CallLog) -> Gateway:
    from llm.providers import default_providers  # the SDKs load only for a live run

    return Gateway(default_providers(), log)


def run_evals(
    config: RunConfig,
    *,
    targets: Targets | None = None,
    gateway_factory: Callable[[CallLog], Gateway] = _default_gateway,
    sink: CallLog | None = None,
    prices: Mapping[str, ModelPrice] = PRICES,
    prompts_dir: Path = PROMPTS_DIR,
    git: Callable[[], tuple[str, bool]] = git_state,
    now: Callable[[], datetime] = datetime.now,
    out: Callable[[str], None] = print,
    embedder_loader: Callable[[str], Embedder] = load_embedder,
) -> int:
    try:
        return _run(
            config,
            targets=targets,
            embedder_loader=embedder_loader,
            gateway_factory=gateway_factory,
            sink=sink,
            prices=prices,
            prompts_dir=prompts_dir,
            git=git,
            now=now,
            out=out,
        )
    except (UsageError, SnapshotError, LabelError, ResultsError) as exc:
        out(f"evals: {exc}")
        return EXIT_USAGE


def _run(
    config: RunConfig,
    *,
    targets: Targets | None,
    embedder_loader: Callable[[str], Embedder],
    gateway_factory: Callable[[CallLog], Gateway],
    sink: CallLog | None,
    prices: Mapping[str, ModelPrice],
    prompts_dir: Path,
    git: Callable[[], tuple[str, bool]],
    now: Callable[[], datetime],
    out: Callable[[str], None],
) -> int:
    if unknown := sorted(set(config.suites) - set(SUITE_ORDER)):
        raise UsageError(f"unknown suite(s): {', '.join(unknown)}")
    if not config.dry_run and config.max_cost_usd is None:
        raise UsageError("a live run needs --max-cost-usd; use --dry-run for an estimate")
    check_models(config, prices)
    if config.embedding_model not in MODELS:
        raise UsageError(
            f"unknown embedding model {config.embedding_model!r}; known: {', '.join(MODELS)}"
        )
    if config.publication_ids is not None and config.limit is not None:
        raise UsageError("--ids cannot be combined with --limit")
    if config.publication_ids is not None and not config.publication_ids:
        raise UsageError("--ids needs at least one tender")
    prompts = resolve_prompts(config.prompt_overrides, prompts_dir)
    weights, minimum_recall = load_weights(config.weights_path)
    snapshot = open_snapshot(config.snapshot_dir)
    labels = load_all(config.datasets_dir)
    check_labels(labels, snapshot)
    if config.publication_ids is not None:
        labels = select_tenders(labels, config.suites, config.publication_ids)

    def report_labels() -> None:
        for line in (*labels.describe(), *labels.stale_warnings()):
            out(line)

    if config.dry_run:
        out("dry run: no model is called and no results file is written")
        out(f"snapshot {snapshot.version}: {len(snapshot.tender_ids)} tenders")
        report_labels()
        skipped = skipped_suites(
            config.suites, labels, default_targets(None, snapshot, config.embed_cache_dir)
        )
        for name, reason in skipped.items():
            out(f"would skip {name}: {reason}")
        if not skipped:
            out("would skip no suite")
        estimate = estimate_run(
            snapshot=snapshot,
            labels=labels,
            suites=config.suites,
            limit=config.limit,
            stage1_model=config.stage1_model,
            stage2_model=config.stage2_model,
            judge_model=config.judge_model,
            prompts=prompts,
            prompts_dir=prompts_dir,
            prices=prices,
        )
        out(json.dumps(estimate.to_json(), indent=2))
        return EXIT_OK

    report_labels()
    retrieval_note: dict[str, Any] = {}
    if targets is None:
        embedder = None
        # The Searcher is used by retrieval, and by the KB-based steps when the snapshot has a KB.
        if "retrieval" in config.suites or (
            snapshot.kb_version is not None and set(config.suites) & SEARCHING_SUITES
        ):
            try:
                embedder = embedder_loader(config.embedding_model)  # never downloads
            except EmbeddingUnavailable as exc:
                retrieval_note = {"embedding_unavailable": str(exc), "retrieval_mode": "lexical"}
        targets = default_targets(embedder, snapshot, config.embed_cache_dir)
    retrieval_note["embedding_model"] = config.embedding_model

    started = now()
    run_id = uuid4()
    log = RunLog(config.max_cost_usd, sink)
    runner = Runner(
        snapshot=snapshot,
        labels=labels,
        targets=targets,
        # With a cap, the same check as run_tender.py runs before every send (G1a).
        gateway=(
            capped_gateway(gateway_factory, log, config.max_cost_usd, prompts_dir)
            if config.max_cost_usd is not None
            else gateway_factory(log)
        ),
        log=log,
        run_id=run_id,
        stage1_model=config.stage1_model,
        stage2_model=config.stage2_model,
        judge_model=config.judge_model,
        prompts=prompts,
        limit=config.limit,
        min_precision=config.min_precision,
        memo_dir=config.memo_dir,
    )
    results = runner.run(config.suites)
    commit, dirty = git()
    day = started.date().isoformat()

    scores = {name: suite_score(name, result) for name, result in results.items()}
    knockout = results.get("knockout")
    overall = metrics.composite(scores, weights) | {
        "weights": weights,
        "gate": metrics.gate(
            scores.get("knockout"), minimum_recall, knockout is not None and knockout.status == "ok"
        ),
        "min_knockout_recall": minimum_recall,
    }
    overall["retrieval_mode"] = (
        retrieval_mode(results["retrieval"])
        if "retrieval" in overall["suites_included"] and "retrieval" in results
        else None
    )
    entry: dict[str, Any] = {
        "run_id": str(run_id),
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": now().isoformat(timespec="seconds"),
        "completed": not runner.stopped,
        "stop_reason": (
            "account_error" if runner.account_error else "cost_cap" if runner.stopped else None
        ),
        "not_recommended": overall["gate"] == "fail",
        "git_dirty": dirty,
        "params": {
            "stage1_model": config.stage1_model,
            "stage1_provider": prices[config.stage1_model].provider,
            "stage2_model": config.stage2_model,
            "stage2_provider": prices[config.stage2_model].provider,
            "judge_model": config.judge_model,
            "max_cost_usd": str(config.max_cost_usd),
            "suites": [name for name in SUITE_ORDER if name in config.suites],
            "limit": config.limit,
            "publication_ids": (
                None if config.publication_ids is None else list(config.publication_ids)
            ),
            "min_precision": config.min_precision,
            "as_of_rule": AS_OF_RULE,
            "search_mode": "lexical" if targets.search_modes == LEXICAL_MODES else "hybrid",
            "kb_version": snapshot.kb_version,
            **retrieval_note,
        },
        "prompt_versions": {name: ref.version for name, ref in sorted(prompts.items())},
        "snapshot": snapshot.summary(),
        "labels": labels.summary(),
        "suites": {name: result.to_json() for name, result in results.items()},
        "overall": overall,
        "cost": cost_summary(
            log.records,
            screened=runner.screened,
            memo_tenders=runner.memo_tenders,
            memos_produced=runner.memos_produced,
        ),
        "latency_ms": latency_summary(log.records),
        "calls": calls_summary(log.records),
    }
    path = append_run(config.results_dir, day, commit, entry)
    write_cases(config.results_dir, day, commit, str(run_id), runner.cases)
    _print_summary(results, entry, path, out, runner.account_error)
    if runner.account_error:
        return EXIT_ACCOUNT
    return EXIT_COST_CAP if runner.stopped else EXIT_OK


def _print_summary(
    results: Mapping[str, SuiteResult],
    entry: Mapping[str, Any],
    path: Path,
    out: Callable[[str], None],
    account_error: str | None = None,
) -> None:
    for name, result in results.items():
        score = suite_score(name, result)
        shown = "" if score is None else f"  score {score:.3f}"
        detail = f"  ({result.detail})" if result.detail else ""
        out(f"{name:<11} {result.status:<17} n={result.n}{shown}{detail}")
    overall, cost = entry["overall"], entry["cost"]
    out(f"overall {overall['value']}  partial {overall['partial']}  gate {overall['gate']}")
    out(
        f"cost USD {cost['total_usd']}  per 100 screened {cost['per_100_screened_usd']}  "
        f"per memo {cost['per_memo_usd']}"
    )
    if entry["stop_reason"] == "account_error":
        out(f"stopped: {account_error}; the scores cover the finished cases only")
    elif entry["stop_reason"]:
        out("stopped: the cost cap was reached; the scores cover the finished cases only")
    out(f"results: {path}")


# --- command line ----------------------------------------------------------------


def _prompt_override(text: str) -> tuple[str, str]:
    name, _, version = text.partition("=")
    if not name or not version:
        raise argparse.ArgumentTypeError("use NAME=VERSION, for example extract_map=v2")
    return name, version


def _ids(text: str) -> tuple[int, ...]:
    try:
        found = tuple(dict.fromkeys(int(part) for part in text.split(",")))
    except ValueError:
        raise argparse.ArgumentTypeError("use publication IDs separated by commas") from None
    return found


def _money(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("not an amount") from None
    if not value.is_finite() or value <= 0:
        raise argparse.ArgumentTypeError("the cost cap must be above 0")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m evals.run", description=__doc__.split("\n")[0])
    parser.add_argument("--stage1-model", help="screening model")
    parser.add_argument("--stage2-model", help="extraction, matching, memo and chat model")
    parser.add_argument("--judge-model", help="memo judge; the same for every compared run")
    parser.add_argument("--max-cost-usd", type=_money, help="stop cleanly at this spend")
    parser.add_argument("--dry-run", action="store_true", help="count calls, estimate cost")
    parser.add_argument("--suites", help=f"comma-separated, from: {', '.join(SUITE_ORDER)}")
    parser.add_argument("--limit", type=int, help="first N cases of each suite")
    parser.add_argument(
        "--ids", type=_ids, help="only these tenders (publication IDs, comma-separated)"
    )
    parser.add_argument(
        "--prompt", action="append", type=_prompt_override, default=[], metavar="NAME=VERSION"
    )
    parser.add_argument("--min-precision", type=float, help="report recall at this precision")
    parser.add_argument("--snapshot", type=Path, default=SNAPSHOT_DIR)
    parser.add_argument("--datasets", type=Path, default=DATASETS_DIR)
    parser.add_argument("--results", type=Path, default=RESULTS_DIR)
    parser.add_argument(
        "--memo-dir", type=Path, default=MEMO_DIR, help="where generated memos are saved"
    )
    parser.add_argument(
        "--embedding-model",
        default=DEFAULT_EMBEDDING_MODEL,
        help="embedder for retrieval; without it the retrieval suite runs lexical only",
    )
    parser.add_argument("--list-docs", type=int, metavar="PUBLICATION_ID")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.list_docs is not None:
        try:
            list_docs(args.snapshot, args.list_docs, print)
        except SnapshotError as exc:
            print(f"evals: {exc}")
            return EXIT_USAGE
        return EXIT_OK
    if not args.stage1_model or not args.stage2_model:
        parser.error("--stage1-model and --stage2-model are required")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be 1 or more")
    config = RunConfig(
        stage1_model=args.stage1_model,
        stage2_model=args.stage2_model,
        judge_model=args.judge_model,
        max_cost_usd=args.max_cost_usd,
        dry_run=args.dry_run,
        suites=tuple(args.suites.split(",")) if args.suites else SUITE_ORDER,
        limit=args.limit,
        publication_ids=args.ids,
        prompt_overrides=dict(args.prompt),
        min_precision=args.min_precision,
        snapshot_dir=args.snapshot,
        datasets_dir=args.datasets,
        results_dir=args.results,
        memo_dir=args.memo_dir,
        embedding_model=args.embedding_model,
    )
    return run_evals(config, sink=None if config.dry_run else JsonlCallLog())


if __name__ == "__main__":
    sys.exit(main())
