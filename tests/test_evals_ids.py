"""`--ids` of evals/run.py and the v2 map prompt as a run parameter (P15, APD17). Fakes only."""

from __future__ import annotations

import json
from pathlib import Path

from evals.run import main, run_evals
from llm.log import MemoryCallLog
from pipeline.prompt_specs import prompt_refs
from tests.evals_stubs import (
    COMMIT,
    CONTACT_CANARY,
    EMAIL_CANARY,
    NOW,
    PAGE_CANARY,
    STUBS,
    TRUTH_CANARIES,
    RepeatingProvider,
    gateway_factory,
    make_config,
    make_prompts,
)

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("extraction", "knockout")


def go(tmp_path, **changes):
    """One run with the call log kept. Returns (exit code, provider, records, output, results)."""
    provider, sink, out = RepeatingProvider(), MemoryCallLog(), []
    prompts_dir = make_prompts(tmp_path)
    config = make_config(tmp_path, **changes)
    code = run_evals(
        config,
        targets=STUBS,
        gateway_factory=gateway_factory(prompts_dir, provider),
        sink=sink,
        prompts_dir=prompts_dir,
        git=lambda: (COMMIT, False),
        now=lambda: NOW,
        out=out.append,
    )
    return code, provider, sink.records, out, config.results_dir


def results(results_dir: Path) -> tuple[dict, list[dict]]:
    path = results_dir / f"{NOW.date().isoformat()}_{COMMIT}.json"
    entry = json.loads(path.read_text(encoding="utf-8"))["runs"][-1]
    cases = results_dir / f"{path.stem}_cases" / f"{entry['run_id']}.jsonl"
    return entry, [json.loads(x) for x in cases.read_text(encoding="utf-8").splitlines()]


def test_v2_and_ids_log_map_at_v2_reduce_at_v1_and_record_the_parameters(tmp_path):
    code, provider, records, out, results_dir = go(
        tmp_path,
        suites=SUITES,
        publication_ids=(9001,),
        prompt_overrides={"extract_map": "v2"},
    )
    assert code == 0
    maps = [r for r in records if r.stage == "extraction_map"]
    reduces = [r for r in records if r.stage == "extraction_reduce"]
    assert maps and reduces
    assert {(r.prompt_name, r.prompt_version) for r in maps} == {("extract_map", "v2")}
    assert {(r.prompt_name, r.prompt_version) for r in reduces} == {("extract_reduce", "v1")}
    assert {r.tender_id for r in records} == {9001}
    entry, _ = results(results_dir)
    assert entry["prompt_versions"]["extract_map"] == "v2"
    assert entry["prompt_versions"]["extract_reduce"] == "v1"
    assert entry["params"]["publication_ids"] == [9001]
    sent = provider.sent_text()
    assert "second version" in sent  # the v2 file was used
    for canary in (PAGE_CANARY, CONTACT_CANARY, EMAIL_CANARY):
        assert canary not in "\n".join(out)
    for canary in (CONTACT_CANARY, EMAIL_CANARY, *TRUTH_CANARIES):
        assert canary not in sent, canary


def test_without_ids_the_parameter_is_null_and_every_tender_runs(tmp_path):
    code, _, records, _, results_dir = go(tmp_path, suites=SUITES)
    assert code == 0
    entry, cases = results(results_dir)
    assert entry["params"]["publication_ids"] is None
    assert {r.tender_id for r in records} == {9001, 9002}  # 9004 has no readable document
    assert {c["publication_id"] for c in cases if c["suite"] == "extraction"} == {9001, 9002, 9004}


def test_only_the_listed_tenders_get_calls_and_cases(tmp_path):
    code, _, records, _, results_dir = go(
        tmp_path,
        suites=("screening", "extraction", "knockout", "retrieval"),
        publication_ids=(9002,),
    )
    assert code == 0
    assert {r.tender_id for r in records} == {9002}
    entry, cases = results(results_dir)
    assert {c["publication_id"] for c in cases} == {9002}
    assert {s["n"] for s in (entry["suites"]["extraction"], entry["suites"]["knockout"])} == {1}
    assert entry["suites"]["retrieval"]["n"] == 2  # the two questions about 9002
    assert entry["labels"]["knockout.jsonl"]["rows"] == 2


def test_an_unknown_id_or_one_without_a_row_in_a_selected_suite_is_refused(tmp_path):
    for ids in ((9001, 4242), (9004,)):  # 9004 has an extraction label but no knock-out label
        code, provider, records, out, results_dir = go(tmp_path, suites=SUITES, publication_ids=ids)
        assert code == 2 and "--ids" in out[0]
        assert provider.requests == [] and records == []
        assert not results_dir.exists()
    # 9004 is fine when only the extraction suite is selected.
    code, *_ = go(tmp_path, suites=("extraction",), publication_ids=(9004,))
    assert code == 0


def test_ids_together_with_limit_is_refused_before_any_call(tmp_path):
    code, provider, records, out, results_dir = go(
        tmp_path, suites=SUITES, publication_ids=(9001,), limit=1
    )
    assert code == 2 and "--ids cannot be combined with --limit" in out[0]
    assert provider.requests == [] and records == [] and not results_dir.exists()


def test_the_dry_run_counts_only_the_listed_tenders(capsys):
    base = [
        "--stage1-model", "claude-haiku-5-5", "--stage2-model", "claude-sonnet-5-5",
        "--dry-run", "--suites", "extraction,knockout",
        "--snapshot", str(ROOT / "tests/fixtures/evals/snapshot"),
        "--datasets", str(ROOT / "tests/fixtures/evals/datasets"),
    ]  # fmt: skip

    def map_calls(*extra: str) -> int:
        assert main([*base, *extra]) == 0
        printed = capsys.readouterr().out
        estimate = json.loads(printed[printed.index("{") :])
        return estimate["by_stage"]["extraction_map"]["calls"]

    everything = map_calls()
    one = map_calls("--ids", "9001")
    assert 0 < one < everything
    assert main([*base, "--ids", "9001", "--limit", "1"]) == 2
    assert "--ids cannot be combined with --limit" in capsys.readouterr().out
    assert main([*base, "--ids", "4242"]) == 2


def test_a_v1_map_cache_entry_is_not_a_hit_for_v2(tmp_path):
    from pipeline.extract import Window
    from tests.test_map_cache import env_for, rt, window

    cache = rt.FileMapCache(tmp_path / "map")
    page: Window = window("alpha", "beta")
    v1, v2 = env_for(None), env_for(None, prompts=prompt_refs({"extract_map": "v2"}))
    assert v1.prompts["extract_map"].version == "v1"
    assert cache.key_name(page, v1) != cache.key_name(page, v2)
    # A saved v1 answer is found for v1 and missed for v2.
    from pipeline.extract import map_window
    from tests.fakes import FakeProvider, reply
    from tests.test_schemas import partial

    env = env_for(FakeProvider(reply(partial())))
    map_window(page, env, cache)
    assert cache.has(page, env) and not cache.has(page, v2)
