"""The map cache of scripts/run_tender.py (decision G3). Scripted provider only."""

from __future__ import annotations

import json
import re

from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.prompts import PromptRef
from llm.redact import Redactor
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.extract import Window, map_window, window_sha256
from pipeline.prompt_specs import prompt_refs
from tests.fakes import CONTEXT, FakeProvider, reply
from tests.test_run_tender import TenderProvider, go, kb_copy, rt, run_json
from tests.test_schemas import citation, knockout, partial

# --- window level ---------------------------------------------------------------------


def window(*texts: str, document_id: int = 9001) -> Window:
    pages = tuple(PageText(document_id, n, t) for n, t in enumerate(texts, 1))
    return Window(document_id, "guideline", "LEIDRAAD", pages)


def env_for(provider: FakeProvider, model: str = "claude-haiku-5-5", prompts=None, redactor=None):
    gateway = Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None)
    return StepEnv(
        gateway=gateway,
        model=model,
        prompts=prompts or prompt_refs(),
        context=CONTEXT,
        redactor=redactor or Redactor(),
    )


def files(cache: rt.FileMapCache) -> list:
    return sorted(cache.dir.glob("*.json")) if cache.dir.exists() else []


def finding() -> dict:
    item = {k: v for k, v in knockout().items() if k != "requirement_id"}
    item["citation"] = citation(document_id=9001, page=1, quote="Een tekst van de leidraad.")
    return item


def test_a_successful_window_is_saved_once_with_its_key_parts(tmp_path):
    cache = rt.FileMapCache(tmp_path / "map")
    provider = FakeProvider(reply(partial(knockout_criteria=[finding()])))
    env = env_for(provider)
    results = map_window(window("a", "b"), env, cache)
    assert results[0].partial is not None and len(provider.requests) == 1
    (path,) = files(cache)
    saved = json.loads(path.read_text())
    assert saved["key"]["prompt"] == "extract_map_" + prompt_refs()["extract_map"].version
    assert saved["key"]["model"] == "claude-haiku-5-5"
    assert re.fullmatch(r"[0-9a-f]{64}", saved["key"]["window_sha256"])
    assert (saved["document_id"], saved["pages"]) == (9001, [1, 2])
    assert "verified" not in json.dumps(saved["partial"])  # the flag is never stored
    assert (cache.hits, cache.misses) == (0, 1)


def test_a_second_pass_makes_no_call_and_gives_the_same_partial(tmp_path):
    cache = rt.FileMapCache(tmp_path / "map")
    first = map_window(window("a", "b"), env_for(FakeProvider(reply(partial()))), cache)
    provider = FakeProvider()  # a request would raise IndexError
    second = map_window(window("a", "b"), env_for(provider), cache)
    assert provider.requests == []
    assert second[0].partial == first[0].partial and second[0].warning is None
    assert (cache.hits, cache.misses) == (1, 1)


def test_the_cached_answer_has_no_verified_flag_set(tmp_path):
    cache = rt.FileMapCache(tmp_path / "map")
    raw = partial(knockout_criteria=[finding() | {"citation": citation() | {"verified": True}}])
    map_window(window("a"), env_for(FakeProvider(reply(raw))), cache)
    (hit,) = map_window(window("a"), env_for(FakeProvider()), cache)
    assert hit.partial.knockout_criteria[0].citation.verified is None


def test_a_changed_prompt_version_model_or_window_text_misses(tmp_path):
    import shutil

    from llm.prompts import PROMPTS_DIR

    prompts = tmp_path / "prompts"
    shutil.copytree(PROMPTS_DIR, prompts)
    current = prompt_refs()["extract_map"]
    shutil.copy(prompts / current.filename, prompts / "extract_map_v99.md")
    cache = rt.FileMapCache(tmp_path / "map", prompts)
    base = window("alpha", "beta")
    env = env_for(FakeProvider(reply(partial())))
    map_window(base, env, cache)
    assert cache.has(base, env)
    other_prompt = {**prompt_refs(), "extract_map": PromptRef("extract_map", "v99")}
    assert not cache.has(base, env_for(FakeProvider(), prompts=other_prompt))
    assert not cache.has(base, env_for(FakeProvider(), model="claude-sonnet-5-5"))
    assert not cache.has(window("alpha", "beta changed"), env)
    assert not cache.has(window("alpha", "beta", document_id=9002), env)


def test_a_changed_schema_or_prompt_file_misses(tmp_path, monkeypatch):
    import shutil

    from llm.prompts import PROMPTS_DIR

    prompts = tmp_path / "prompts"
    shutil.copytree(PROMPTS_DIR, prompts)
    cache = rt.FileMapCache(tmp_path / "map", prompts)
    env = env_for(FakeProvider(reply(partial())))
    map_window(window("a"), env, cache)
    assert cache.has(window("a"), env)
    real = rt.schema_json
    monkeypatch.setattr(rt, "schema_json", lambda model: real(model) + " ")
    assert not cache.has(window("a"), env)  # same prompt version, new schema
    monkeypatch.undo()
    assert cache.has(window("a"), env)
    gateway_file = prompts / "gateway_data_rule_v1.md"
    gateway_file.write_text(gateway_file.read_text() + "\nextra rule\n")
    assert not cache.has(window("a"), env)
    gateway_file.write_text(gateway_file.read_text().replace("\nextra rule\n", ""))
    map_file = prompts / ("extract_map_" + prompt_refs()["extract_map"].version + ".md")
    map_file.write_text(map_file.read_text() + "\nedited\n")
    assert not cache.has(window("a"), env)  # the prompt text changed under the same version


def test_the_key_follows_the_redacted_text_the_model_sees():
    plain = env_for(FakeProvider())
    named = env_for(FakeProvider(), redactor=Redactor(["Kanariepiet Jansen"]))
    page = window("Contact: Kanariepiet Jansen voor vragen")
    assert window_sha256(page, plain) != window_sha256(page, named)


def test_a_failed_window_is_not_cached_and_is_retried(tmp_path):
    cache = rt.FileMapCache(tmp_path / "map")
    refusal = env_for(FakeProvider(reply("", stop="refusal")))
    assert map_window(window("a"), refusal, cache)[0].partial is None
    assert files(cache) == []
    again = FakeProvider(reply(partial()))
    assert map_window(window("a"), env_for(again), cache)[0].partial is not None
    assert len(again.requests) == 1 and len(files(cache)) == 1


def test_a_truncated_window_caches_each_half_and_a_rerun_skips_the_whole(tmp_path):
    cache = rt.FileMapCache(tmp_path / "map")
    three = window("one", "two", "three")
    script = [reply("", stop="max_tokens"), reply(partial()), reply(partial())]
    results = map_window(three, env_for(FakeProvider(*script)), cache)
    assert [[p.page_no for p in r.window.pages] for r in results] == [[1, 2], [3]]
    assert len(files(cache)) == 2  # the halves; the truncated whole has no file
    provider = FakeProvider()
    again = map_window(three, env_for(provider), cache)
    assert provider.requests == []  # the whole is not sent again
    assert all(r.partial is not None for r in again)


def test_with_one_half_cached_only_the_missing_half_is_sent(tmp_path):
    cache = rt.FileMapCache(tmp_path / "map")
    three = window("one", "two", "three")
    first = FakeProvider(reply("", stop="max_tokens"), reply(partial()), reply("", stop="refusal"))
    results = map_window(three, env_for(first), cache)
    assert [r.partial is not None for r in results] == [True, False]
    assert len(files(cache)) == 1
    second = FakeProvider(reply(partial()))
    again = map_window(three, env_for(second), cache)
    assert len(second.requests) == 1 and all(r.partial is not None for r in again)
    assert len(files(cache)) == 2


# --- run_tender -----------------------------------------------------------------------


def map_requests(provider: TenderProvider) -> int:
    return sum('"title": "ExtractionPartial"' in r.system for r in provider.requests)


def test_a_rerun_with_overwrite_makes_no_map_call_and_gives_the_same_extraction(tmp_path):
    kb = kb_copy(tmp_path)
    first = TenderProvider()
    code, _, folder = go(tmp_path, first, kb=kb)
    assert code == 0
    n = map_requests(first)
    assert n >= 1
    saved = sorted((folder / "map").glob("*.json"))
    assert len(saved) == n  # one file per successful window
    extraction = (folder / "extraction.json").read_text()
    report = run_json(folder)["map_cache"]
    assert (report["hits"], report["misses"]) == (0, n)
    assert report["dir"] == str(folder / "map")

    second = TenderProvider()
    code, out, _ = go(tmp_path, second, "--overwrite", kb=kb)
    assert code == 0 and map_requests(second) == 0
    assert (folder / "extraction.json").read_text() == extraction
    assert sorted((folder / "map").glob("*.json")) == saved  # kept, not rewritten differently
    report = run_json(folder)["map_cache"]
    assert (report["hits"], report["misses"]) == (n, 0)
    assert f"map cache: {n} hits, 0 misses" in "\n".join(out)
    assert second.requests  # screening, reduce, matching and memo are still called


def test_cached_hits_cost_nothing_in_the_run_log(tmp_path):
    kb = kb_copy(tmp_path)
    go(tmp_path, TenderProvider(), kb=kb)
    _, _, folder = go(tmp_path, TenderProvider(), "--overwrite", kb=kb)
    stages = run_json(folder)["cost_by_stage"]
    assert "extraction_map" not in stages


def test_a_failed_map_window_is_not_cached_and_is_retried_on_a_rerun(tmp_path):
    kb = kb_copy(tmp_path)

    class Refusing(TenderProvider):
        def send(self, request):
            if '"title": "ExtractionPartial"' in request.system:
                self.requests.append(request)
                return reply("", stop="refusal")
            return super().send(request)

    _, _, folder = go(tmp_path, Refusing(), kb=kb)
    assert list((folder / "map").glob("*.json")) == []
    assert run_json(folder)["map_cache"]["hits"] == 0
    fixed = TenderProvider()
    go(tmp_path, fixed, "--overwrite", kb=kb)
    assert map_requests(fixed) >= 1 and list((folder / "map").glob("*.json"))


def test_no_map_cache_neither_reads_nor_writes(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), "--no-map-cache", kb=kb)
    assert not (folder / "map").exists()
    assert run_json(folder)["map_cache"] == {"hits": 0, "misses": 0, "dir": None}

    go(tmp_path, TenderProvider(), "--overwrite", kb=kb)  # fills the cache
    provider = TenderProvider()
    _, out, _ = go(tmp_path, provider, "--overwrite", "--no-map-cache", kb=kb)
    assert map_requests(provider) >= 1  # the cached answers were ignored
    assert "map cache:" not in "\n".join(out)
    assert list((folder / "map").glob("*.json"))  # and left alone


def test_the_map_folder_survives_overwrite_and_a_non_empty_folder_is_still_refused(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    before = sorted((folder / "map").glob("*.json"))
    provider = TenderProvider()
    code, out, _ = go(tmp_path, provider, kb=kb)  # no --overwrite
    assert code == 2 and provider.requests == [] and "--overwrite" in "\n".join(out)
    assert sorted((folder / "map").glob("*.json")) == before
    go(tmp_path, TenderProvider(), "--overwrite", kb=kb)
    assert sorted((folder / "map").glob("*.json")) == before


def test_the_key_hashes_the_system_prompt_the_gateway_really_sends(tmp_path):
    import hashlib

    from llm.prompts import data_tag

    cache = rt.FileMapCache(tmp_path / "map")
    provider = FakeProvider(reply(partial()))
    env = env_for(provider)
    map_window(window("a"), env, cache)
    sent = provider.requests[0].system.replace(data_tag(CONTEXT.run_id), "TAG")
    assert hashlib.sha256(sent.encode()).hexdigest() == cache._system_sha256(
        env.prompts["extract_map"]
    )
