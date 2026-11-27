"""Hard filter and screening only, on every tender of the frozen snapshot (live run L1.1).

    .venv/bin/python scripts/screen_snapshot.py --max-cost-usd 1

For each tender, in manifest order: the hard filter (`pipeline/filter.py`), then screening with
the Stage 1 model and prompt `run_tender.py` uses, even when the filter failed. One run ID and
one hard cost cap (`CappedGateway`, as in run_tender) cover the whole run. Per tender it records
the filter outcome (pass, fail or unknown, with the failing or unknown rules), the screening
decision, and the pages: `key_pages` (pages of the readable key documents extraction would read
after `select_documents`, its cost driver), `all_pages` (pages of all readable documents) and
`key_chars`. Writes one JSON file, `screening_pass.json`, under `--out`, and prints a table.

The chosen tender is the one with the fewest `key_pages` whose filter is pass or unknown and
whose screening decision is `shortlist` or `unsure` (the schema's values; "relevant" in the
decision text means `shortlist`). Ties: fewer `key_chars`, then the lower id. "none" if no
tender qualifies.

Exit codes as run_tender: 0 finished, 1 a screening call failed for some tender (recorded, the
run went on), 2 usage or data error, 3 stopped by the cost cap (partial results are written),
4 stopped by an account error
(HTTP 401, 403 or no credit; partial results are written, the rest stay not_run).
Reads the snapshot; writes only under `--out`. Contact names are redacted from model input.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_tender as rt  # noqa: E402

from evals.budget import RunLog  # noqa: E402
from evals.snapshot import SnapshotError, as_of_date, load_tender, open_snapshot  # noqa: E402
from ingest.parsing import start_of_day  # noqa: E402
from llm.client import AccountError, CallContext, Gateway  # noqa: E402
from llm.log import CallLog, JsonlCallLog  # noqa: E402
from llm.prices import PRICES  # noqa: E402
from llm.prompts import PROMPTS_DIR  # noqa: E402
from llm.redact import Redactor  # noqa: E402
from pipeline.env import StepEnv  # noqa: E402
from pipeline.extract import key_chars, select_documents  # noqa: E402
from pipeline.filter import FilterResult, apply_hard_filter  # noqa: E402
from pipeline.inputs import is_readable  # noqa: E402
from pipeline.prompt_specs import prompt_refs  # noqa: E402
from pipeline.screen import screen  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "eval_memos" / "_screening"
OUT_FILE = "screening_pass.json"
EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_COST_CAP, EXIT_ACCOUNT = rt.EXIT_OK, 1, 2, 3, 4
CHOSEN_FILTER = ("pass", "unknown")
CHOSEN_DECISIONS = ("shortlist", "unsure")  # the schema's literals; shortlist is "relevant"
STATUS_OK, STATUS_NOT_RUN = "ok", "not_run"


def filter_outcome(result: FilterResult) -> str:
    outcomes = {rule.outcome for rule in result.rules.values()}
    return "fail" if "fail" in outcomes else "unknown" if "unknown" in outcomes else "pass"


def filter_rules(result: FilterResult) -> list[dict[str, str]]:
    return [
        {"rule": name, "outcome": rule.outcome, "reason": rule.reason}
        for name, rule in result.rules.items()
        if rule.outcome != "pass"
    ]


def choose(rows: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Fewest key_pages among filter pass/unknown and screening shortlist/unsure."""
    eligible = [
        r
        for r in rows
        if r["filter"] in CHOSEN_FILTER and r["screening_decision"] in CHOSEN_DECISIONS
    ]
    return min(eligible, key=lambda r: (r["key_pages"], r["key_chars"], r["id"]), default=None)


def table(rows: Sequence[dict[str, Any]]) -> list[str]:
    head = (
        f"{'id':>8}  {'filter':<8} {'screening':<10} {'key_pages':>9} {'all_pages':>9} "
        f"{'key_chars':>9}  title"
    )
    lines = [head]
    for r in rows:
        shown = r["screening_decision"] or r["screening_status"]
        title = (r["title"] or "")[:50]
        lines.append(
            f"{r['id']:>8}  {r['filter']:<8} {shown:<10.10} {r['key_pages']:>9} "
            f"{r['all_pages']:>9} {r['key_chars']:>9}  {title}"
        )
        for rule in r["filter_rules"]:
            lines.append(f"{'':>8}    {rule['outcome']}: {rule['rule']} - {rule['reason']}")
    return lines


def _default_gateway(log: CallLog) -> Gateway:
    return rt._default_gateway(log)


def screen_snapshot(
    *,
    max_cost_usd: Decimal,
    snapshot_dir: Path = rt.SNAPSHOT_DIR,
    out_dir: Path = OUT_DIR,
    model: str = "claude-haiku-5-5",
    prompts_dir: Path = PROMPTS_DIR,
    gateway_factory: Callable[[CallLog], Gateway] = _default_gateway,
    sink: CallLog | None = None,
    out: Callable[[str], None] = print,
) -> int:
    if model not in PRICES:
        raise rt.UsageError(f"no price row for model {model!r}; add one to llm/prices.py")
    snapshot = open_snapshot(snapshot_dir)
    prompts = prompt_refs()
    tenders = [load_tender(snapshot, pid) for pid in snapshot.tender_ids]

    rows: list[dict[str, Any]] = []
    filtered: dict[int, FilterResult] = {}
    for tender in tenders:  # no model call in this loop
        result = apply_hard_filter(
            tender.notice,
            sluitingsdatum=tender.sluitingsdatum,
            tenderned_matched=tender.tenderned is not None,
            now=start_of_day(as_of_date(tender.notice)),
        )
        filtered[tender.publication_id] = result
        selection = select_documents(tender.docs)
        rows.append(
            {
                "id": tender.publication_id,
                "title": tender.notice.title,
                "filter": filter_outcome(result),
                "filter_rules": filter_rules(result),
                "screening_decision": None,
                "screening_status": STATUS_NOT_RUN,
                "key_pages": sum(len(d.pages) for d in selection.read),
                "all_pages": sum(len(d.pages) for d in tender.docs.documents if is_readable(d)),
                "key_chars": key_chars(selection),
            }
        )

    run_log = RunLog(max_cost_usd, sink)
    gateway = rt.capped_gateway(gateway_factory, run_log, max_cost_usd, prompts_dir)
    run_id = CallContext.new_run().run_id  # one run ID for every call
    stop_reason: str | None = None
    code = EXIT_OK
    account_line: str | None = None

    for tender, row in zip(tenders, rows, strict=True):
        env = StepEnv(
            gateway=gateway,  # type: ignore[arg-type]
            model=model,
            prompts=prompts,
            context=CallContext(run_id=run_id, tender_id=tender.publication_id),
            redactor=Redactor(
                tender.contact_names,
                organisations=[b.name for b in tender.notice.buyers if b.name],
            ),
        )
        try:
            result = screen(tender.notice, filtered[tender.publication_id], env)
        except rt.CostCapReached:
            row["screening_status"] = "cost_cap"
            stop_reason, code = "cost_cap", EXIT_COST_CAP
            break
        except AccountError as exc:  # G7: no further call can work; the rest stay not_run
            row["screening_status"] = "account_error"
            stop_reason, code = f"account_error:{exc.status_code}", EXIT_ACCOUNT
            account_line = exc.summary
            break
        except Exception as exc:  # noqa: BLE001 - recorded by type only; text may hold tender text
            if gateway.tripped:
                row["screening_status"] = "cost_cap"
                stop_reason, code = "cost_cap", EXIT_COST_CAP
                break
            row["screening_status"] = f"error:{type(exc).__name__}"
            code = EXIT_FAILED
            continue
        row["screening_decision"] = result.decision
        row["screening_status"] = STATUS_OK

    chosen = choose(rows)
    stages = rt.cost_by_stage(run_log)
    report = {
        "snapshot_version": snapshot.version,
        "snapshot_sha256": snapshot.sha256,
        "model": model,
        "run_id": str(run_id),
        "max_cost_usd": str(max_cost_usd),
        "stop_reason": stop_reason,
        "tenders": rows,
        "chosen_id": chosen["id"] if chosen else None,
        "cost_by_stage": stages,
        "cost_usd": str(run_log.spent),
        "failed_send_estimate_usd": str(run_log.estimated),
        "cost_committed_usd": str(run_log.committed),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / OUT_FILE
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if account_line:
        out(account_line)
    out(f"run_id {run_id}")
    out(f"snapshot {snapshot.version}, model {model}, stop reason: {stop_reason}")
    for line in table(rows):
        out(line)
    for cost_line in rt.cost_lines(run_log, max_cost_usd):
        out(cost_line)
    out(f"chosen tender: {chosen['id'] if chosen else 'none'}")
    out(f"written: {target}")
    return code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scripts/screen_snapshot.py", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--max-cost-usd", type=rt._money, required=True, help="hard cost cap")
    parser.add_argument("--snapshot", type=Path, default=rt.SNAPSHOT_DIR)
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="folder for the JSON file")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    gateway_factory: Callable[[CallLog], Gateway] = _default_gateway,
    sink: CallLog | None = None,
    out: Callable[[str], None] = print,
) -> int:
    args = _parser().parse_args(argv)
    model = rt._parser().get_default("stage1_model")  # the model run_tender screens with
    try:
        return screen_snapshot(
            max_cost_usd=args.max_cost_usd,
            snapshot_dir=args.snapshot,
            out_dir=args.out,
            model=model,
            gateway_factory=gateway_factory,
            sink=JsonlCallLog() if sink is None and gateway_factory is _default_gateway else sink,
            out=out,
        )
    except (rt.UsageError, SnapshotError) as exc:
        out(f"screen_snapshot: {exc}")
        return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
