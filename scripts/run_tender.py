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
The rendered Markdown's first line reports the KB version and how many of its files are
unreviewed drafts (decisions SD8, APD2).

Map cache (decision G3): each successful map answer is saved in data/eval_memos/<id>/map/, keyed
by map prompt version, model and a hash of the window text as the model sees it. A rerun reuses
it and calls the model only for windows without one; cached answers cost 0 and the up-front
estimate does not account for them. `--overwrite` keeps map/; `--no-map-cache` ignores it.

Extraction reuse (decision G6): `extraction_key.json` records the key of the reduce input next to
`extraction.json` (see `FileExtractionReuse`). When every window is a map cache hit and the key
is unchanged, a rerun reuses the saved extraction.json: no reduce call; citations are verified
again. run.json says `extraction_reused`. `--no-map-cache` switches reuse off too.

Resume (decision M1): without --overwrite a run refuses only if run.json, screening.json,
matching.json, memo.json or memo.md exist; map/, extraction.json and extraction_key.json may be
there, and are used. They are never deleted at the start; extraction.json and its key are
replaced only when a new extraction is written. The up-front estimate uses the real evidence
knock-out count, with map and reduce at zero, when the saved extraction's reuse key matches
(checked offline from the map cache); otherwise it assumes DEFAULT_KNOCKOUTS. After a fresh
extraction the run stops before matching (cost_cap, exit 3) if matching plus memo is expected
to cost more than the cap that is left.

Exit codes: 0 finished, 1 a step failed, 2 usage or data error, 3 stopped by the cost cap,
4 stopped by an account error (HTTP 401, 403 or no credit): the run ends at once, files so far kept.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.snapshot_backend import SnapshotToolBackend  # noqa: E402
from evals.budget import (  # noqa: E402
    DEFAULT_KNOCKOUTS,
    MAP_OUTPUT_TOKENS,
    MAP_SECTION_CHARS,
    MEMO_CALLS,
    MEMO_INPUT_TOKENS,
    MEMO_OUTPUT_TOKENS,
    REDUCE_OUTPUT_TOKENS,
    SCREEN_NOTICE_ALLOWANCE_CHARS,
    SCREEN_OUTPUT_TOKENS,
    CappedGateway,
    CostCapReached,
    Estimate,
    RunLog,
    _key_document_chars,
    add_matching,
    capped_gateway,
    prompt_chars,
    tokens,
    worst_case_cost,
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
    AccountError,
    CallContext,
    Gateway,
    build_system_prompt,
)
from llm.log import CallLog, JsonlCallLog  # noqa: E402
from llm.prices import PRICES  # noqa: E402
from llm.prompts import (  # noqa: E402
    PROMPTS_DIR,
    schema_json,
)
from llm.redact import Redactor  # noqa: E402
from llm.verified import VERIFIED_FIELD, map_models, reset_verified, set_verified  # noqa: E402
from pipeline.env import StepEnv  # noqa: E402
from pipeline.extract import (  # noqa: E402
    REDUCE_MAX_TOKENS,
    Window,
    extract,
    is_empty,
    map_window,
    reduce_blocks,
    select_documents,
    window_sha256,
    windows,
)
from pipeline.filter import apply_hard_filter  # noqa: E402
from pipeline.inputs import document_tags  # noqa: E402
from pipeline.match import match_all  # noqa: E402
from pipeline.memo_render import render_markdown  # noqa: E402
from pipeline.prompt_specs import prompt_refs  # noqa: E402
from pipeline.schemas import ExtractionOutput, ExtractionPartial, knockout_basis  # noqa: E402
from pipeline.screen import screen  # noqa: E402
from rag.embed import DEFAULT_MODEL, Embedder, EmbeddingUnavailable, load_embedder  # noqa: E402
from rag.kb import FileKb, KbError, load_kb  # noqa: E402
from rag.search import Searcher  # noqa: E402
from rag.snapshot_index import EMBED_CACHE_DIR, SnapshotChunkSource  # noqa: E402

# Moved to evals/budget.py (shared with the eval runner); kept here for callers and tests.
__all__ = ["CappedGateway", "worst_case_cost"]

ROOT = Path(__file__).resolve().parent.parent
SNAPSHOT_DIR = ROOT / "data" / "snapshot"
OUT_DIR = ROOT / "data" / "eval_memos"
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_COST_CAP, EXIT_ACCOUNT = 0, 1, 2, 3, 4
# The files of a finished run. Without --overwrite a run refuses if any of them exists; with it,
# they are deleted at the start. `extraction.json`, `extraction_key.json` and `map/` are not in
# this list: they are the resume state, replaced only when a new extraction is written (M1).
RUN_OUTPUTS = (
    "run.json",
    "screening.json",
    "matching.json",
    "memo.json",
    "memo.md",
)
DEFAULT_EVIDENCE_SOURCE = "assumed"


class UsageError(Exception):
    pass


class FileMapCache:
    """Map answers of one tender in `<folder>/map/<key>.json` (decision G3).

    The key is the map prompt version (e.g. `extract_map_v1`), the SHA-256 of the output schema
    and of the system prompt (map prompt file and gateway files, tag excluded), the model and
    the SHA-256 of the map blocks as the model sees them (`window_sha256`: labels and redacted
    text), so it changes whenever the model input would. Only answers of a real model call are
    put here: a failed window, a refusal or a provider error is never stored. The `verified`
    flag is not stored; citations of a cached answer go through the same checks as fresh ones.
    """

    def __init__(self, directory: Path, prompts_dir: Path = PROMPTS_DIR) -> None:
        self.dir = directory
        self.prompts_dir = prompts_dir
        self.hits = 0
        self.misses = 0

    def _system_sha256(self, ref: Any) -> str:
        """The system prompt of a map call as the gateway builds it (`build_system_prompt`),
        with a fixed stand-in for the per-run data tag."""
        text = build_system_prompt(ref, {}, ExtractionPartial, "TAG", self.prompts_dir)
        return hashlib.sha256(text.encode()).hexdigest()

    def _parts(self, window: Window, env: Any) -> dict[str, str]:
        ref = env.prompts["extract_map"]
        return {
            "prompt": f"{ref.name}_{ref.version}",
            "schema_sha256": hashlib.sha256(schema_json(ExtractionPartial).encode()).hexdigest(),
            "system_sha256": self._system_sha256(ref),
            "model": env.model,
            "window_sha256": window_sha256(window, env),
        }

    def key_name(self, window: Window, env: Any) -> str:
        """The file name stem of a window: the SHA-256 of all its key parts."""
        parts = self._parts(window, env)
        return hashlib.sha256("\n".join(parts.values()).encode()).hexdigest()

    def _path(self, window: Window, env: Any) -> Path:
        return self.dir / f"{self.key_name(window, env)}.json"

    def _load(self, window: Window, env: Any) -> ExtractionPartial | None:
        path = self._path(window, env)
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["key"] != self._parts(window, env):
                return None
            partial = ExtractionPartial.model_validate(saved["partial"])
        except (OSError, ValueError, KeyError, TypeError):
            return None  # missing or damaged: the window is sent again
        return map_models(
            partial, lambda m: set_verified(m, None) if hasattr(m, VERIFIED_FIELD) else m
        )

    def has(self, window: Window, env: Any) -> bool:
        return self._load(window, env) is not None

    def get(self, window: Window, env: Any) -> ExtractionPartial | None:
        partial = self._load(window, env)
        if partial is None:
            self.misses += 1
        else:
            self.hits += 1
        return partial

    def put(self, window: Window, env: Any, partial: ExtractionPartial) -> None:
        def strip(value: Any) -> Any:
            if isinstance(value, dict):
                return {k: strip(v) for k, v in value.items() if k != VERIFIED_FIELD}
            if isinstance(value, list):
                return [strip(v) for v in value]
            return value

        self.dir.mkdir(parents=True, exist_ok=True)
        _write_json(
            self._path(window, env),
            {
                "key": self._parts(window, env),
                "document_id": window.document_id,
                "pages": [page.page_no for page in window.pages],
                "partial": strip(_dump(partial)),
            },
        )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FileExtractionReuse:
    """Reuse of a saved `extraction.json` (decision G6), keyed in `extraction_key.json`.

    The key covers: the ordered map cache key of every window that was read (truncation halves
    included), the document selection (read and skipped ids, selection warnings), the reduce
    prompt version, the SHA-256 of the reduce system prompt (as the gateway builds it, fixed tag
    stand-in), the model, the SHA-256 of the `ExtractionOutput` schema, the reduce `max_tokens`
    and the SHA-256 of the reduce data blocks as sent (labels and redacted text). It changes
    whenever the reduce model input or the map inputs would change. The saved file is used only
    when the key is equal, every window was a map cache hit (no model call in the map step) and
    the file still has the SHA-256 recorded next to the key. The saved `verified` flags are
    dropped; the caller runs `finish`, which checks every citation against the page text again.

    Build it before the run starts: it reads both files then. They are not deleted by a run.
    """

    FILE = "extraction_key.json"

    def __init__(self, folder: Path, map_cache: FileMapCache, prompts_dir: Path = PROMPTS_DIR):
        self.map_cache = map_cache
        self.prompts_dir = prompts_dir
        self.key: dict[str, Any] | None = None  # the key of this run's reduce input
        self.reused = False
        self._saved_key: dict[str, Any] | None = None
        self._saved_output: str | None = None
        try:
            sidecar = json.loads((folder / self.FILE).read_text(encoding="utf-8"))
            text = (folder / "extraction.json").read_text(encoding="utf-8")
            if sidecar["extraction_sha256"] == _sha256(text):
                self._saved_key, self._saved_output = sidecar["key"], text
        except (OSError, ValueError, KeyError, TypeError):
            pass  # missing or damaged: the reduce runs

    def _key(
        self, selection: Any, results: Sequence[Any], blocks: Sequence[Any], env: Any
    ) -> dict[str, Any]:
        ref = env.prompts["extract_reduce"]
        system = build_system_prompt(ref, {}, ExtractionOutput, "TAG", self.prompts_dir)
        sent = json.dumps(
            [[b.label, env.redactor.redact(b.text)] for b in blocks],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return {
            "map_keys": [self.map_cache.key_name(r.window, env) for r in results],
            "documents_read": [d.document_id for d in selection.read],
            "documents_skipped": list(selection.skipped),
            "selection_warnings": list(selection.warnings),
            "prompt": f"{ref.name}_{ref.version}",
            "system_sha256": _sha256(system),
            "model": env.model,
            "schema_sha256": _sha256(schema_json(ExtractionOutput)),
            "max_tokens": REDUCE_MAX_TOKENS,
            "blocks_sha256": _sha256(sent),
        }

    def peek(
        self, selection: Any, results: Sequence[Any], blocks: Sequence[Any], env: Any
    ) -> ExtractionOutput | None:
        """The saved output when its key equals the one of this input. Changes nothing.

        The caller has checked that every window was a map cache hit."""
        if (
            self._saved_output is None
            or self._key(selection, results, blocks, env) != self._saved_key
        ):
            return None
        try:
            return ExtractionOutput.model_validate_json(self._saved_output)
        except ValueError:
            return None

    def lookup(
        self, selection: Any, results: Sequence[Any], blocks: Sequence[Any], env: Any
    ) -> ExtractionOutput | None:
        self.key = self._key(selection, results, blocks, env)
        if self.map_cache.misses:
            return None
        saved = self.peek(selection, results, blocks, env)
        if saved is None:
            return None
        self.reused = True
        return reset_verified(saved)

    def write(self, folder: Path) -> None:
        """Record the key next to the `extraction.json` just saved (only after a reduce step)."""
        sidecar = folder / self.FILE
        if self.key is None:
            sidecar.unlink(missing_ok=True)
            return
        text = (folder / "extraction.json").read_text(encoding="utf-8")
        _write_json(sidecar, {"key": self.key, "extraction_sha256": _sha256(text)})


class _Miss(Exception):
    """A window has no map cache entry: the extraction cannot be reused."""


class _NoCalls:
    """A gateway for the offline probe: any call means a cache miss."""

    def call(self, **_: Any) -> Any:
        raise _Miss

    step = call


class _ProbeCache:
    """A read-only view of the map cache that counts nothing and writes nothing."""

    def __init__(self, cache: FileMapCache) -> None:
        self._cache = cache

    def has(self, window: Window, env: Any) -> bool:
        return self._cache.has(window, env)

    def get(self, window: Window, env: Any) -> ExtractionPartial | None:
        return self._cache._load(window, env)

    def put(self, window: Window, env: Any, partial: ExtractionPartial) -> None:
        raise AssertionError("the offline probe never writes")


def saved_extraction(
    tender: SnapshotTender,
    reuse: FileExtractionReuse | None,
    map_cache: FileMapCache | None,
    env: StepEnv,
) -> ExtractionOutput | None:
    """The saved extraction a run would reuse, found offline: no model call, nothing written.

    Repeats the map step of `extract` against the map cache only. None unless every window is a
    cache hit and the reuse key of the resulting reduce input equals the saved one."""
    if reuse is None or map_cache is None:
        return None
    selection = select_documents(tender.docs)
    if not selection.read:
        return None
    tags = document_tags(tender.docs)
    results: list[Any] = []
    try:
        for window in windows(selection, tags):
            results.extend(map_window(window, env, _ProbeCache(map_cache)))  # type: ignore[arg-type]
    except _Miss:
        return None
    if any(r.partial is None for r in results):
        return None
    kept = [r for r in results if not is_empty(r.partial)]
    if not kept:
        return None
    return reuse.peek(selection, results, reduce_blocks(selection, tags, results), env)


def evidence_count(extraction: ExtractionOutput) -> int:
    return sum(knockout_basis(c) == "evidence" for c in extraction.knockout_criteria)


def after_extraction_estimate(model: str, evidence: int) -> Estimate:
    """What is still to be paid once the extraction exists: matching and the memo."""
    estimate = Estimate(PRICES)
    add_matching(estimate, model, evidence)
    estimate.add(
        "memo",
        model,
        calls=MEMO_CALLS,
        tokens_in=MEMO_INPUT_TOKENS // MEMO_CALLS,
        tokens_out=MEMO_OUTPUT_TOKENS // MEMO_CALLS,
    )
    return estimate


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
    saved_evidence: int | None = None,
) -> Estimate:
    """Estimated cost of one tender, from the figures and rules of `estimate_run`.

    With `saved_evidence` (the evidence knock-out count of a saved extraction whose reuse key
    matches) map and reduce are zero and matching uses that count. Without it the count is the
    assumed DEFAULT_KNOCKOUTS and map and reduce are priced."""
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
    if saved_evidence is not None:
        for stage in after_extraction_estimate(stage2_model, saved_evidence).stages.items():
            estimate.stages[stage[0]] = stage[1]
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
    for name, stage in after_extraction_estimate(stage2_model, DEFAULT_KNOCKOUTS).stages.items():
        estimate.stages[name] = stage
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
    use_map_cache: bool = True,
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
    finished = [name for name in RUN_OUTPUTS if (folder / name).exists()]
    if finished and not overwrite:
        raise UsageError(
            f"{folder} holds the outputs of a run ({', '.join(finished)}); "
            "use --overwrite to replace them"
        )

    # The resume state is read before anything is written: map/ and the saved extraction.
    map_cache = FileMapCache(folder / "map", prompts_dir) if use_map_cache else None
    reuse = FileExtractionReuse(folder, map_cache, prompts_dir) if map_cache is not None else None
    context = CallContext.new_run(tender_id=publication_id)  # one run ID for every call

    def env(model: str, gateway: Any = None) -> StepEnv:
        return StepEnv(
            gateway=gateway,
            model=model,
            prompts=prompts,
            context=context,
            redactor=Redactor(
                tender.contact_names,
                organisations=[b.name for b in tender.notice.buyers if b.name],
            ),
        )

    saved = saved_extraction(tender, reuse, map_cache, env(stage2_model, _NoCalls()))
    estimate = estimate_one(
        tender,
        stage1_model,
        stage2_model,
        prompts,
        prompts_dir,
        saved_evidence=None if saved is None else evidence_count(saved),
    )
    if saved is None:
        estimate_source = (
            f"estimate: matching assumes {DEFAULT_KNOCKOUTS} evidence knock-outs "
            "(no saved extraction with a matching key); map and reduce are priced"
        )
    else:
        estimate_source = (
            f"estimate: the saved extraction's key matches; matching uses its "
            f"{evidence_count(saved)} evidence knock-outs; map and reduce are 0"
        )
    out(estimate_source)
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

    def live(model: str) -> StepEnv:
        return env(model, gateway)

    folder.mkdir(parents=True, exist_ok=True)
    for (
        name
    ) in RUN_OUTPUTS:  # extraction.json and its key stay until a new extraction replaces them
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
        "estimate_source": estimate_source,
        "extraction_reused": False,  # G6: the saved extraction.json was used, no reduce call
        "knockout_basis": None,  # M1: requirement IDs by basis, set after the extraction
        "map_cache": {"hits": 0, "misses": 0, "dir": str(map_cache.dir) if map_cache else None},
        "files": [],
    }

    def save(name: str, value: Any) -> None:
        _write_json(folder / name, value)
        report["files"].append(name)

    def finish(code: int, reason: str | None) -> int:
        report["stop_reason"] = reason
        if map_cache is not None:
            report["map_cache"].update(hits=map_cache.hits, misses=map_cache.misses)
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
        if map_cache is not None:
            out(f"map cache: {map_cache.hits} hits, {map_cache.misses} misses ({map_cache.dir})")
        if map_cache is not None and "extraction" in report["stages_completed"]:
            out(f"extraction reused: {str(report['extraction_reused']).lower()}")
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
            report["filter_result"] = {  # APD5: a forced run shows the filter outcome per rule
                name: {"outcome": rule.outcome, "reason": rule.reason, "raw": rule.raw}
                for name, rule in filtered.rules.items()
            }
            report["forced_filter_failures"] = [
                {"rule": name, "reason": rule.reason, "raw": rule.raw}
                for name, rule in filtered.rules.items()
                if rule.outcome == "fail"
            ]
        screening = screen(tender.notice, filtered, live(stage1_model))
        report["screening_decision"] = screening.decision
        save("screening.json", _dump(screening))
        done("screening")
        if screening.decision == "reject":
            if not force:
                return finish(EXIT_OK, "screening_reject")
            force_past("forced_after_screening")
            report["filter_result"] = {
                name: {"outcome": rule.outcome, "reason": rule.reason, "raw": rule.raw}
                for name, rule in filtered.rules.items()
            }

        extraction = matching = None
        if tender.docs.readable:
            extraction = extract(tender.docs, live(stage2_model), map_cache=map_cache, reuse=reuse)
            save("extraction.json", _dump(extraction))
            if reuse is not None:
                reuse.write(folder)
                report["extraction_reused"] = reuse.reused
            else:  # the new extraction.json has no key: drop the old one
                (folder / FileExtractionReuse.FILE).unlink(missing_ok=True)
            done("extraction")
            basis: dict[str, list[str]] = {"evidence": [], "commitment": [], "formal": []}
            for criterion in extraction.knockout_criteria:
                basis[knockout_basis(criterion)].append(criterion.requirement_id)
            report["knockout_basis"] = basis
            if not report["extraction_reused"]:
                # The up-front estimate assumed a count; now the real one is known (M1).
                expected = after_extraction_estimate(stage2_model, len(basis["evidence"]))
                if expected.expected_usd > max_cost_usd - run_log.committed:
                    out(
                        f"matching and memo are expected to cost USD {expected.expected_usd:.2f}, "
                        f"over the USD {max_cost_usd - run_log.committed:.2f} left: stopping "
                        "before matching"
                    )
                    return finish(EXIT_COST_CAP, "cost_cap")
            backend = SnapshotToolBackend(tender, searcher, kb)
            matching = match_all(extraction, backend=backend, env=live(stage2_model))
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
            live(stage2_model),
        )
        if gateway.tripped:
            return finish(EXIT_COST_CAP, "cost_cap")
        if report["forced_codes"]:  # the one place forced runs are marked on the memo (SD9 b)
            forced_marks = [
                *report["forced_codes"],
                *(  # APD5: one limitation per failed rule
                    f"forced_filter_fail:{f['rule']}:{f['reason']}"
                    for f in report.get("forced_filter_failures", [])
                ),
            ]
            memo = memo.model_copy(
                update={
                    "limitations": [
                        *memo.limitations,
                        *(c for c in forced_marks if c not in memo.limitations),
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
    except AccountError as exc:  # G7: no further call can work
        out(exc.summary)
        return finish(EXIT_ACCOUNT, f"account_error:{exc.status_code}")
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
    parser.add_argument(
        "--no-map-cache",
        action="store_true",
        help="neither read nor write the map cache (data/eval_memos/<id>/map/)",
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
            use_map_cache=not args.no_map_cache,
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
