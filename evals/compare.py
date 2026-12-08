"""Compare two eval runs of the extraction step on the same tenders (P15, decision APD17).

    python -m evals.compare --baseline evals/results/2026-12-07_100239b.json:f5cc9e3d \\
        --candidate evals/results/<file>.json:<run id> --ids 409819,410334,413504,427033,427081 \\
        --out evals/results/comparisons/<date>_extract_map_v2.json

It reads the two results files, their cases files and `data/llm_calls.jsonl`, and calls no
model. The verdict is `keep`, `drop` or `inconclusive`:

- inconclusive: the runs are not comparable (snapshot, KB, search mode, stage-2 model, label
  files or any prompt version other than `extract_map` differ), a candidate map call is not at
  the candidate prompt version, or the candidate run is not complete.
- keep: the pooled knock-out recall of the candidate is at least the lower bound of the Wilson
  95% interval of the baseline, and the candidate's extraction cost (map and reduce, cost_usd
  plus failed_send_estimate_usd) is lower than the baseline's.
- drop: otherwise.

Exit codes: 0 keep or drop, 1 inconclusive, 2 an input cannot be read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from evals.metrics import GRADED_FIELDS, field_summary, mean, proportion, wilson
from llm.prompts import PROMPTS_DIR

ROOT = Path(__file__).resolve().parent.parent
CALLS_PATH = ROOT / "data" / "llm_calls.jsonl"
STAGES = ("extraction_map", "extraction_reduce")
CHANGED_PROMPT = "extract_map"
EXIT_OK, EXIT_INCONCLUSIVE, EXIT_USAGE = 0, 1, 2
_MICRO = Decimal("0.000001")


class CompareError(Exception):
    """An input cannot be read. Nothing is written."""


# --- reading ----------------------------------------------------------------------


def split_spec(text: str) -> tuple[Path, str]:
    path, _, run_id = text.rpartition(":")
    if not path or not run_id:
        raise CompareError(f"use FILE:RUN_ID, got {text!r}")
    return Path(path), run_id


def load_run(spec: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The run entry (the run ID may be a prefix) and the rows of its cases file."""
    path, wanted = split_spec(spec)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        runs = [run for run in document["runs"] if run["run_id"].startswith(wanted)]
    except (OSError, json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise CompareError(
            f"{path}: cannot be read as a results file ({type(exc).__name__})"
        ) from None
    if len(runs) != 1:
        raise CompareError(f"{path}: {len(runs)} runs start with {wanted!r}; need exactly one")
    entry = runs[0]
    cases_path = path.with_name(f"{path.stem}_cases") / f"{entry['run_id']}.jsonl"
    try:
        lines = cases_path.read_text(encoding="utf-8").splitlines()
        cases = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError) as exc:
        raise CompareError(f"{cases_path}: cannot be read ({type(exc).__name__})") from None
    return entry, cases


def load_calls(path: Path, run_id: str, ids: Sequence[int]) -> list[dict[str, Any]]:
    """The extraction call records of one run and the listed tenders."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        rows = [json.loads(line) for line in lines if line.strip()]
    except (OSError, json.JSONDecodeError) as exc:
        raise CompareError(f"{path}: cannot be read ({type(exc).__name__})") from None
    return [
        row
        for row in rows
        if row.get("run_id") == run_id
        and row.get("tender_id") in ids
        and row.get("stage") in STAGES
    ]


def _money(value: Any) -> Decimal:
    try:
        return Decimal(str(value if value is not None else 0))
    except InvalidOperation:
        raise CompareError(f"not an amount: {value!r}") from None


def _usd(value: Decimal) -> str:
    return str(value.quantize(_MICRO, rounding=ROUND_HALF_UP))


def file_sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


# --- numbers ----------------------------------------------------------------------


def call_stats(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Calls, tokens, cost and trouble by stage. Cost counts the failed-send estimate."""
    by_stage: dict[str, dict[str, Any]] = {}
    total = Decimal(0)
    for stage in STAGES:
        rows = [row for row in records if row["stage"] == stage]
        cost = sum((_money(r.get("cost_usd")) for r in rows), Decimal(0))
        estimate = sum((_money(r.get("failed_send_estimate_usd")) for r in rows), Decimal(0))
        total += cost + estimate
        by_stage[stage] = {
            "calls": len(rows),
            "tokens_in": sum(int(r.get("input_tokens") or 0) for r in rows),
            "tokens_out": sum(int(r.get("output_tokens") or 0) for r in rows),
            "cost_usd": _usd(cost),
            "failed_sends": sum(int(r.get("failed_sends") or 0) for r in rows),
            "failed_send_estimate_usd": _usd(estimate),
            "truncated": sum(1 for r in rows if r.get("status") == "truncated"),
            "validation_retries": sum(int(r.get("validation_retries") or 0) for r in rows),
        }
    return {"by_stage": by_stage, "extraction_cost_usd": _usd(total), "_cost": total}


def knockout_numbers(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    labels = sum(int(r["labels"]) for r in rows)
    matched = sum(int(r["matched"]) for r in rows)
    predictions = sum(int(r["predictions"]) for r in rows)
    with_labels = [r for r in rows if r["labels"]]
    return {
        "labels": labels,
        "matched": matched,
        "predictions": predictions,
        "recall": proportion(matched, labels),
        "recall_macro": mean([r["matched"] / r["labels"] for r in with_labels]),
        "precision": proportion(matched, predictions),
        "tenders_all_found": proportion(
            sum(r["matched"] == r["labels"] for r in with_labels), len(with_labels)
        ),
        "errors": sum(1 for r in rows if r.get("error")),
    }


def extraction_numbers(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    per_field = {
        name: [list(r.get("units", {}).get(name, [])) for r in rows] for name in GRADED_FIELDS
    }
    return {
        "fields": {name: field_summary(units, len(rows)) for name, units in per_field.items()},
        "errors": sum(1 for r in rows if r.get("error")),
    }


def summarise(
    cases: Sequence[Mapping[str, Any]], calls: Sequence[Mapping[str, Any]], ids: Sequence[int]
) -> tuple[dict[str, Any], list[int]]:
    """Pooled and per-tender numbers of one run, and the IDs it did not grade."""
    knockout = {r["publication_id"]: r for r in cases if r["suite"] == "knockout"}
    extraction = {r["publication_id"]: r for r in cases if r["suite"] == "extraction"}
    graded = [pid for pid in ids if pid in knockout and pid in extraction]
    missing = [pid for pid in ids if pid not in graded]
    pooled = call_stats(calls)
    per_tender: dict[str, Any] = {}
    for pid in graded:
        stats = call_stats([c for c in calls if c["tender_id"] == pid])
        per_tender[str(pid)] = {
            "knockout": knockout_numbers([knockout[pid]]),
            "extraction": extraction_numbers([extraction[pid]]),
            "calls": {k: v for k, v in stats.items() if k != "_cost"},
        }
    summary = {
        "knockout": knockout_numbers([knockout[pid] for pid in graded]),
        "extraction": extraction_numbers([extraction[pid] for pid in graded]),
        "calls": {k: v for k, v in pooled.items() if k != "_cost"},
        "per_tender": per_tender,
    }
    return summary, missing


# --- checks and verdict -----------------------------------------------------------


def comparability(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    candidate_calls: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Why the two runs cannot be compared. An empty list means they can."""
    problems: list[str] = []

    def differ(name: str, first: Any, second: Any) -> None:
        if first is None or first != second:
            problems.append(f"{name} differs or is missing: {first!r} / {second!r}")

    b, c = baseline, candidate
    differ("snapshot sha256", b["snapshot"]["sha256"], c["snapshot"]["sha256"])
    for key in ("kb_version", "search_mode", "stage2_model"):
        differ(key, b["params"].get(key), c["params"].get(key))
    for name in ("knockout.jsonl", "extraction.jsonl"):
        first, second = (r["labels"].get(name) for r in (b, c))
        differ(f"{name} sha256", first and first.get("sha256"), second and second.get("sha256"))
    first, second = b["prompt_versions"], c["prompt_versions"]
    for name in sorted(set(first) | set(second)):
        if name != CHANGED_PROMPT:
            differ(f"prompt version {name}", first.get(name), second.get(name))
    version = c["prompt_versions"].get(CHANGED_PROMPT)
    maps = [r for r in candidate_calls if r["stage"] == "extraction_map"]
    if version is None or version == b["prompt_versions"].get(CHANGED_PROMPT):
        problems.append(f"the candidate run does not use another {CHANGED_PROMPT} version")
    if not maps:
        problems.append("the candidate run has no extraction_map call records")
    stray = sorted({r.get("prompt_version") for r in maps} - {version})
    if stray:
        problems.append(f"candidate extraction_map records at other versions: {stray}")
    return problems


def completeness(candidate: Mapping[str, Any], missing: Sequence[int]) -> list[str]:
    problems = []
    if candidate.get("completed") is not True:
        problems.append("the candidate run is not complete (completed is not true)")
    if candidate.get("stop_reason") is not None:
        problems.append(f"the candidate run stopped: {candidate['stop_reason']}")
    if missing:
        problems.append(f"the candidate run did not grade tender(s) {list(missing)}")
    return problems


def decide(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
    base_cost: Decimal,
    cand_cost: Decimal,
) -> dict[str, Any]:
    """The APD17 rule on the numbers: recall at or above the baseline's lower bound, cost lower."""
    matched, labels = baseline["knockout"]["matched"], baseline["knockout"]["labels"]
    interval = wilson(matched, labels)
    lower = interval[0] if interval else None
    recall = candidate["knockout"]["matched"] / candidate["knockout"]["labels"]
    recall_ok = lower is not None and recall >= lower
    cost_ok = cand_cost < base_cost
    return {
        "baseline_matched": matched,
        "baseline_labels": labels,
        "baseline_wilson_lower": lower,
        "candidate_recall": recall,
        "recall_at_or_above_lower_bound": recall_ok,
        "baseline_extraction_cost_usd": _usd(base_cost),
        "candidate_extraction_cost_usd": _usd(cand_cost),
        "cost_lower": cost_ok,
        "verdict": "keep" if recall_ok and cost_ok else "drop",
    }


def compare(
    *,
    baseline_spec: str,
    candidate_spec: str,
    ids: Sequence[int],
    calls_path: Path = CALLS_PATH,
    prompts_dir: Path = PROMPTS_DIR,
) -> dict[str, Any]:
    ids = list(dict.fromkeys(ids))
    base_entry, base_cases = load_run(baseline_spec)
    cand_entry, cand_cases = load_run(candidate_spec)
    base_calls = load_calls(calls_path, base_entry["run_id"], ids)
    cand_calls = load_calls(calls_path, cand_entry["run_id"], ids)
    base, base_missing = summarise(base_cases, base_calls, ids)
    cand, cand_missing = summarise(cand_cases, cand_calls, ids)

    try:
        problems = comparability(base_entry, cand_entry, cand_calls)
    except (KeyError, AttributeError, TypeError) as exc:
        raise CompareError(f"a results file lacks a field the comparison needs ({exc})") from None
    problems += completeness(cand_entry, cand_missing)
    if base_missing:
        problems.append(f"the baseline run did not grade tender(s) {base_missing}")

    prompts = {}
    for label, entry in (("baseline", base_entry), ("candidate", cand_entry)):
        version = entry["prompt_versions"].get(CHANGED_PROMPT)
        name = f"{CHANGED_PROMPT}_{version}.md"
        prompts[label] = {"file": name, "sha256": file_sha256(prompts_dir / name)}

    base_cost = call_stats(base_calls)["_cost"]
    cand_cost = call_stats(cand_calls)["_cost"]
    document: dict[str, Any] = {
        "ids": ids,
        "baseline": {"run_id": base_entry["run_id"], **base},
        "candidate": {"run_id": cand_entry["run_id"], **cand},
        "prompt_files": prompts,
        "limit": "one run per version; the interval covers label sampling, not model variation",
    }
    if problems:
        document["verdict"] = "inconclusive"
        document["problems"] = problems
    else:
        document["rule"] = decide(base, cand, base_cost, cand_cost)
        document["verdict"] = document["rule"]["verdict"]
    return document


# --- output -----------------------------------------------------------------------


def lines(document: Mapping[str, Any]) -> list[str]:
    out = [f"ids: {', '.join(str(i) for i in document['ids'])}"]
    for side in ("baseline", "candidate"):
        part = document[side]
        k, calls = part["knockout"], part["calls"]
        recall = k["recall"]
        out.append(
            f"{side} {part['run_id'][:8]}: recall {k['matched']}/{k['labels']} = {recall['value']} "
            f"ci95 {recall['ci95']}  macro {k['recall_macro']}  "
            f"precision {k['precision']['value']} ({k['predictions']} predictions)  "
            f"all found {k['tenders_all_found']['value']}  errors {k['errors']}"
        )
        for stage, stats in calls["by_stage"].items():
            out.append(f"  {stage}: " + "  ".join(f"{key} {value}" for key, value in stats.items()))
        out.append(f"  extraction cost USD {calls['extraction_cost_usd']}")
        for name, value in part["extraction"]["fields"].items():
            out.append(f"  field {name}: accuracy {value['accuracy']} n {value['n']}")
        for pid, item in part["per_tender"].items():
            tender = item["knockout"]
            out.append(
                f"  tender {pid}: recall {tender['matched']}/{tender['labels']} "
                f"= {tender['recall']['value']}  cost USD {item['calls']['extraction_cost_usd']}"
            )
    for label, value in document["prompt_files"].items():
        out.append(f"prompt {label}: {value['file']} sha256 {value['sha256']}")
    if rule := document.get("rule"):
        out.append(
            f"rule: candidate recall {rule['candidate_recall']} >= lower bound "
            f"{rule['baseline_wilson_lower']} (baseline {rule['baseline_matched']}/"
            f"{rule['baseline_labels']}): {rule['recall_at_or_above_lower_bound']}"
        )
        out.append(
            f"rule: candidate cost USD {rule['candidate_extraction_cost_usd']} < baseline "
            f"{rule['baseline_extraction_cost_usd']}: {rule['cost_lower']}"
        )
    for problem in document.get("problems", []):
        out.append(f"problem: {problem}")
    out.append(document["limit"])
    out.append(f"verdict: {document['verdict']}")
    return out


def run(argv: Sequence[str] | None = None, out: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals.compare", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--baseline", required=True, metavar="FILE:RUN_ID")
    parser.add_argument("--candidate", required=True, metavar="FILE:RUN_ID")
    parser.add_argument("--ids", required=True, help="publication IDs, comma-separated")
    parser.add_argument("--calls", type=Path, default=CALLS_PATH)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        ids = [int(part) for part in args.ids.split(",")]
        document = compare(
            baseline_spec=args.baseline,
            candidate_spec=args.candidate,
            ids=ids,
            calls_path=args.calls,
        )
    except ValueError:
        out("compare: --ids must be publication IDs separated by commas")
        return EXIT_USAGE
    except CompareError as exc:
        out(f"compare: {exc}")
        return EXIT_USAGE
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for line in lines(document):
        out(line)
    out(f"comparison: {args.out}")
    return EXIT_INCONCLUSIVE if document["verdict"] == "inconclusive" else EXIT_OK


def main() -> None:  # pragma: no cover
    sys.exit(run())


if __name__ == "__main__":
    main()
