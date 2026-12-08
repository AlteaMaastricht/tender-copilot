"""evals/compare.py on saved-shape results, cases and llm_calls files (P15, APD17). No model."""

from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest

from evals import compare
from evals.compare import run

IDS = (427081, 409819, 410334, 413504, 427033)
# Per tender: non-formal labels, matched, predictions (the entry-9 run f5cc9e3d, v1).
V1 = {
    427081: (74, 59, 70),
    409819: (49, 39, 58),
    410334: (34, 17, 30),
    413504: (19, 12, 25),
    427033: (56, 27, 52),
}
BASE_ID = "f5cc9e3d-ccf8-426b-acb9-6c2b3ee8ff23"
CAND_ID = "0a1b2c3d-0000-4000-8000-000000000002"
SHA = {"snapshot": "a" * 64, "knockout": "b" * 64, "extraction": "c" * 64}
PROMPTS = {
    "chat": "v1", "extract_map": "v1", "extract_reduce": "v1", "match": "v2",
    "memo": "v2", "memo_reason": "v2", "screen": "v1",
}  # fmt: skip


def entry(run_id: str, map_version: str, **changes) -> dict:
    document = {
        "run_id": run_id,
        "completed": True,
        "stop_reason": None,
        "params": {
            "stage2_model": "claude-sonnet-5-5",
            "search_mode": "lexical",
            "kb_version": "k" * 64,
        },
        "prompt_versions": {**PROMPTS, "extract_map": map_version},
        "snapshot": {"sha256": SHA["snapshot"]},
        "labels": {
            "knockout.jsonl": {"sha256": SHA["knockout"]},
            "extraction.jsonl": {"sha256": SHA["extraction"]},
        },
    }
    return document | changes


def cases(matched_by_tender: dict[int, int]) -> list[dict]:
    rows = []
    for pid, (labels, _, predictions) in V1.items():
        rows.append({
            "suite": "extraction", "case": pid, "publication_id": pid, "error": None,
            "units": {"deadline": [1.0], "lot_count": [1.0, 0.0]},
        })  # fmt: skip
        rows.append({
            "suite": "knockout", "case": pid, "publication_id": pid, "labels": labels,
            "matched": matched_by_tender[pid], "predictions": predictions, "missed": [],
            "excluded": [], "error": None,
        })  # fmt: skip
    return rows


def call(run_id, pid, stage, version, cost, *, estimate="0", **changes) -> dict:
    return {
        "run_id": run_id, "tender_id": pid, "stage": stage, "prompt_name": stage,
        "prompt_version": version, "status": "ok", "input_tokens": 1000,
        "output_tokens": 200, "cost_usd": str(cost), "failed_sends": 0,
        "failed_send_estimate_usd": estimate, "validation_retries": 0, **changes,
    }  # fmt: skip


def calls(run_id, version, map_cost, reduce_cost="0.5", estimate="0") -> list[dict]:
    rows = []
    for pid in IDS:
        rows += [call(run_id, pid, "extraction_map", version, map_cost, estimate=estimate)] * 2
        rows.append(call(run_id, pid, "extraction_reduce", "v1", reduce_cost))
    return rows


class Files:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.baseline_spec = ""
        self.candidate_spec = ""
        self.calls_path = folder / "llm_calls.jsonl"
        self.prompts = folder / "prompts"
        self.prompts.mkdir()
        (self.prompts / "extract_map_v1.md").write_text("version one\n")
        (self.prompts / "extract_map_v2.md").write_text("version two\n")

    def write_results(self, name: str, run_entry: dict, case_rows: list[dict]) -> str:
        path = self.folder / f"{name}.json"
        path.write_text(json.dumps({"schema_version": 1, "runs": [run_entry]}))
        folder = self.folder / f"{name}_cases"
        folder.mkdir(exist_ok=True)
        (folder / f"{run_entry['run_id']}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in case_rows)
        )
        return f"{path}:{run_entry['run_id'][:8]}"

    def build(
        self,
        *,
        matched: int = 160,
        candidate_entry: dict | None = None,
        candidate_calls: list[dict] | None = None,
        baseline_entry: dict | None = None,
        graded: tuple[int, ...] = IDS,
    ) -> Files:
        base_matched = {pid: v[1] for pid, v in V1.items()}
        cand_matched = dict(base_matched)
        delta = matched - 154  # spread over the tenders, never beyond its labels or predictions
        for pid in IDS:
            step = max(
                -cand_matched[pid], min(delta, min(V1[pid][0], V1[pid][2]) - cand_matched[pid])
            )
            cand_matched[pid] += step
            delta -= step
        assert sum(cand_matched.values()) == matched
        self.baseline_spec = self.write_results(
            "base", baseline_entry or entry(BASE_ID, "v1"), cases(base_matched)
        )
        cand_cases = [c for c in cases(cand_matched) if c["publication_id"] in graded]
        self.candidate_spec = self.write_results(
            "cand", candidate_entry or entry(CAND_ID, "v2"), cand_cases
        )
        rows = calls(BASE_ID, "v1", "1.0") + (candidate_calls or calls(CAND_ID, "v2", "0.6"))
        # Noise that must be ignored: another run, another tender, another stage.
        rows += [call("other-run", IDS[0], "extraction_map", "v1", 99)]
        rows += [call(CAND_ID, 111111, "extraction_map", "v2", 99)]
        rows += [call(CAND_ID, IDS[0], "matching", "v2", 99)]
        self.calls_path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return self

    def compare(self) -> dict:
        return compare.compare(
            baseline_spec=self.baseline_spec,
            candidate_spec=self.candidate_spec,
            ids=IDS,
            calls_path=self.calls_path,
            prompts_dir=self.prompts,
        )


@pytest.fixture
def files(tmp_path) -> Files:
    return Files(tmp_path)


# --- the baseline numbers -------------------------------------------------------------


def test_the_v1_pooled_numbers_and_the_lower_bound_match_the_entry_9_run(files):
    document = files.build().compare()
    base = document["baseline"]["knockout"]
    assert (base["matched"], base["labels"], base["predictions"]) == (154, 232, 235)
    assert base["recall"]["value"] == pytest.approx(0.663793, abs=1e-6)
    assert base["precision"]["value"] == pytest.approx(154 / 235)
    assert base["tenders_all_found"]["value"] == 0.0
    rule = document["rule"]
    assert round(rule["baseline_wilson_lower"], 4) == 0.6008
    assert (rule["baseline_matched"], rule["baseline_labels"]) == (154, 232)
    assert list(document["baseline"]["per_tender"]) == [str(i) for i in IDS]
    assert document["baseline"]["per_tender"]["410334"]["knockout"]["recall"]["value"] == 0.5


def test_calls_tokens_cost_and_trouble_are_summed_by_stage_for_the_listed_tenders(files):
    document = files.build().compare()
    stats = document["baseline"]["calls"]["by_stage"]
    assert stats["extraction_map"] == {
        "calls": 10, "tokens_in": 10000, "tokens_out": 2000, "cost_usd": "10.000000",
        "failed_sends": 0, "failed_send_estimate_usd": "0.000000", "truncated": 0,
        "validation_retries": 0,
    }  # fmt: skip
    assert stats["extraction_reduce"]["calls"] == 5
    assert document["baseline"]["calls"]["extraction_cost_usd"] == "12.500000"
    assert document["candidate"]["calls"]["extraction_cost_usd"] == "8.500000"
    pooled = document["baseline"]["extraction"]["fields"]["lot_count"]
    assert (pooled["accuracy"], pooled["n"]) == (0.5, 10)


def test_truncated_calls_and_validation_retries_are_counted(files):
    rows = calls(CAND_ID, "v2", "0.6")
    rows[0] = call(CAND_ID, IDS[0], "extraction_map", "v2", "0.6", status="truncated")
    rows[1] = call(CAND_ID, IDS[0], "extraction_map", "v2", "0.6", validation_retries=1)
    stage = files.build(candidate_calls=rows).compare()["candidate"]["calls"]["by_stage"]
    assert stage["extraction_map"]["truncated"] == 1
    assert stage["extraction_map"]["validation_retries"] == 1


def test_both_prompt_files_are_hashed(files):
    document = files.build().compare()
    assert document["prompt_files"] == {
        "baseline": {
            "file": "extract_map_v1.md",
            "sha256": hashlib.sha256(b"version one\n").hexdigest(),
        },
        "candidate": {
            "file": "extract_map_v2.md",
            "sha256": hashlib.sha256(b"version two\n").hexdigest(),
        },
    }


# --- the rule ---------------------------------------------------------------------------


def test_keep_when_recall_holds_and_cost_is_lower(files):
    document = files.build(matched=160).compare()
    assert document["verdict"] == "keep"
    assert document["rule"]["recall_at_or_above_lower_bound"] and document["rule"]["cost_lower"]


def test_the_boundary_with_the_real_interval_is_140_of_232(files):
    # lower bound 0.60077: 140/232 = 0.60345 is above it and 139/232 = 0.59914 is below it.
    assert files.build(matched=140).compare()["verdict"] == "keep"
    assert files.build(matched=139).compare()["verdict"] == "drop"


def test_keep_at_exactly_the_lower_bound_and_drop_just_below(files, monkeypatch):
    monkeypatch.setattr(compare, "wilson", lambda successes, n: (140 / 232, 1.0))
    assert files.build(matched=140).compare()["verdict"] == "keep"
    assert files.build(matched=139).compare()["verdict"] == "drop"


@pytest.mark.parametrize(("map_cost", "reduce_cost"), [("0.75", "1.0"), ("1.0", "0.6")])
def test_drop_when_cost_is_equal_or_higher(files, map_cost, reduce_cost):
    # Baseline: 10 map calls x 1.0 + 5 reduce calls x 0.5 = 12.5. Candidates: 12.5 and 13.0.
    rows = calls(CAND_ID, "v2", map_cost, reduce_cost=reduce_cost)
    document = files.build(matched=200, candidate_calls=rows).compare()
    cost = Decimal(document["candidate"]["calls"]["extraction_cost_usd"])
    assert cost in (Decimal("12.5"), Decimal("13.0"))
    assert document["rule"]["recall_at_or_above_lower_bound"] is True
    assert document["rule"]["cost_lower"] is False and document["verdict"] == "drop"


def test_the_failed_send_estimate_is_added_to_the_cost(files):
    # Billed cost 10 x 0.6 + 2.5 = 8.5 is lower than 12.5, but the estimates add 4.0 + 0.5.
    rows = calls(CAND_ID, "v2", "0.6", estimate="0.45")
    document = files.build(matched=200, candidate_calls=rows).compare()
    part = document["candidate"]["calls"]
    assert part["by_stage"]["extraction_map"]["failed_send_estimate_usd"] == "4.500000"
    assert part["extraction_cost_usd"] == "13.000000"
    assert (document["rule"]["cost_lower"], document["verdict"]) == (False, "drop")


# --- inconclusive -----------------------------------------------------------------------


def changed(base: dict, path: tuple[str, ...], value) -> dict:
    document = copy.deepcopy(base)
    node = document
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return document


@pytest.mark.parametrize(
    ("path", "value", "word"),
    [
        (("snapshot", "sha256"), "d" * 64, "snapshot"),
        (("labels", "knockout.jsonl", "sha256"), "d" * 64, "knockout.jsonl"),
        (("labels", "extraction.jsonl", "sha256"), "d" * 64, "extraction.jsonl"),
        (("params", "kb_version"), "z" * 64, "kb_version"),
        (("params", "search_mode"), "hybrid", "search_mode"),
        (("params", "stage2_model"), "claude-opus-5-5", "stage2_model"),
        (("prompt_versions", "extract_reduce"), "v2", "extract_reduce"),
        (("prompt_versions", "match"), "v3", "match"),
    ],
)
def test_inconclusive_when_the_runs_are_not_comparable(files, path, value, word):
    document = files.build(candidate_entry=changed(entry(CAND_ID, "v2"), path, value)).compare()
    assert document["verdict"] == "inconclusive" and "rule" not in document
    assert any(word in problem for problem in document["problems"])


@pytest.mark.parametrize(
    "changes",
    [
        {"completed": False},
        {"stop_reason": "cost_cap"},
        {"completed": False, "stop_reason": "account_error"},
    ],
)
def test_inconclusive_when_the_candidate_stopped(files, changes):
    document = files.build(candidate_entry=entry(CAND_ID, "v2", **changes)).compare()
    assert document["verdict"] == "inconclusive"
    assert any("candidate run" in problem for problem in document["problems"])


def test_inconclusive_when_a_tender_was_not_graded(files):
    document = files.build(graded=IDS[:4]).compare()
    assert document["verdict"] == "inconclusive"
    assert any(str(IDS[4]) in problem for problem in document["problems"])


def test_inconclusive_when_a_candidate_map_call_is_not_at_v2(files):
    rows = calls(CAND_ID, "v2", "0.6")
    rows[3] = call(CAND_ID, IDS[1], "extraction_map", "v1", "0.6")
    document = files.build(candidate_calls=rows).compare()
    assert document["verdict"] == "inconclusive"
    assert any("other versions" in problem for problem in document["problems"])


def test_inconclusive_when_the_candidate_has_no_map_calls(files):
    rows = [r for r in calls(CAND_ID, "v2", "0.6") if r["stage"] != "extraction_map"]
    assert files.build(candidate_calls=rows).compare()["verdict"] == "inconclusive"


def test_inconclusive_when_both_runs_use_the_same_map_version(files):
    document = files.build(candidate_entry=entry(CAND_ID, "v1")).compare()
    assert document["verdict"] == "inconclusive"


# --- the command line -------------------------------------------------------------------


def arguments(files: Files, out: Path) -> list[str]:
    return [
        "--baseline", files.baseline_spec, "--candidate", files.candidate_spec,
        "--ids", ",".join(str(i) for i in IDS), "--calls", str(files.calls_path),
        "--out", str(out),
    ]  # fmt: skip


def test_the_command_line_prints_and_writes_every_number_and_exits_zero_on_a_verdict(files):
    out = files.folder / "comparisons" / "2026-12-09_extract_map_v2.json"
    files.build(matched=160)
    printed: list[str] = []
    assert run(arguments(files, out), printed.append) == 0
    text = "\n".join(printed)
    for needle in (
        "154/232",
        "160/232",
        "0.6007",
        "extraction cost USD 12.500000",
        "verdict: keep",
    ):
        assert needle in text, needle
    saved = json.loads(out.read_text())
    assert saved["verdict"] == "keep" and saved["ids"] == list(IDS)


def test_the_command_line_exits_non_zero_on_inconclusive_and_still_writes_the_file(files):
    out = files.folder / "result.json"
    files.build(candidate_entry=entry(CAND_ID, "v2", completed=False))
    printed: list[str] = []
    assert run(arguments(files, out), printed.append) == 1
    assert json.loads(out.read_text())["verdict"] == "inconclusive"
    assert "verdict: inconclusive" in printed


def test_an_unreadable_input_exits_2_and_writes_nothing(files, tmp_path):
    out = tmp_path / "never.json"
    printed: list[str] = []
    bad = [
        "--baseline",
        "missing.json:abc",
        "--candidate",
        "x.json:y",
        "--ids",
        "1",
        "--out",
        str(out),
    ]
    assert run(bad, printed.append) == 2 and not out.exists()
    assert run([*bad[:4], "--ids", "1,x", "--out", str(out)], printed.append) == 2
    files.build()
    wrong = arguments(files, out)
    wrong[1] = files.baseline_spec.rpartition(":")[0] + ":nomatch"
    assert run(wrong, printed.append) == 2 and not out.exists()
