"""Reuse of a saved extraction.json by scripts/run_tender.py (decision G6). Fakes only."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from decimal import Decimal

from llm.client import Gateway
from llm.log import MemoryCallLog
from llm.prompts import PROMPTS_DIR, PromptRef
from llm.redact import Redactor
from pipeline.citations import PageText
from pipeline.env import StepEnv
from pipeline.extract import extract
from pipeline.prompt_specs import prompt_refs
from tests.evals_stubs import EXTRACTIONS
from tests.fakes import CONTEXT, FakeProvider, reply
from tests.test_run_tender import TenderProvider, go, kb_copy, rt, run_json
from tests.test_schemas import citation, knockout, partial

MODEL = "claude-sonnet-5-5"
QUOTES = {n: f"Eis nummer {n} van de leidraad." for n in (1, 2, 3)}
FILLER = "x " * 3500  # three pages of this size cannot share a 12,000 character window


@dataclass(frozen=True)
class Doc:
    pages: tuple[PageText, ...]
    document_id: int = 1
    filename: str = "leidraad.pdf"
    doc_type: str = "guideline"
    is_current: bool = True
    published_at: str | None = "2026-01-01"
    extraction_status: str = "ok"
    page_kind: str | None = None
    language: str | None = "nl"


@dataclass(frozen=True)
class Docs:
    documents: tuple[Doc, ...]
    tender_id: int = 7
    documents_access: str = "tenderned"


def docs(**changed: str) -> Docs:
    """One guideline of three pages; `changed` maps a page number (as p1, p2, p3) to new text."""
    pages = tuple(PageText(1, n, changed.get(f"p{n}", f"{QUOTES[n]} {FILLER}")) for n in (1, 2, 3))
    return Docs((Doc(pages),))


def finding(page: int, quote: str | None = None) -> dict:
    item = {k: v for k, v in knockout().items() if k != "requirement_id"}
    item["citation"] = citation(document_id=1, page=page, quote=quote or QUOTES[page])
    return item


class Provider(FakeProvider):
    """A map answer cites the first quote of its window; the reduce answer has one good and one
    made-up quote (the made-up one cannot be verified)."""

    def send(self, request):
        self.requests.append(request)
        if '"title": "ExtractionPartial"' in request.system:
            page = next((n for n in (1, 2, 3) if QUOTES[n] in request.messages[0].text), 1)
            return reply(partial(knockout_criteria=[finding(page)]), model=request.model)
        assert '"title": "ExtractionOutput"' in request.system
        answer = json.loads(json.dumps(EXTRACTIONS[9001]))
        answer["key_dates"]["submission_deadline"] = None
        answer["knockout_criteria"] = [
            {**finding(1), "requirement_id": "KO-01"},
            {**finding(2, "Deze zin staat niet op de pagina."), "requirement_id": "KO-02"},
        ]
        return reply(answer, model=request.model)

    def count(self, title: str) -> int:
        return sum(f'"title": "{title}"' in r.system for r in self.requests)


class Setup:
    """The three pieces of a run_tender extraction step, on a folder of its own."""

    def __init__(self, tmp_path, prompts_dir=PROMPTS_DIR):
        self.folder = tmp_path / "run"
        self.folder.mkdir()
        self.prompts_dir = prompts_dir

    def run(self, provider, *, doc=None, model=MODEL, prompts=None, redactor=None):
        cache = rt.FileMapCache(self.folder / "map", self.prompts_dir)
        reuse = rt.FileExtractionReuse(self.folder, cache, self.prompts_dir)
        gateway = Gateway(
            {"anthropic": provider},
            MemoryCallLog(),
            prompts_dir=self.prompts_dir,
            sleep=lambda _s: None,
        )
        env = StepEnv(
            gateway=gateway,
            model=model,
            prompts=prompts or prompt_refs(),
            context=CONTEXT,
            redactor=redactor or Redactor(),
        )
        output = extract(doc or docs(), env, map_cache=cache, reuse=reuse)
        (self.folder / "extraction.json").write_text(output.model_dump_json(indent=2))
        reuse.write(self.folder)
        return output, reuse


def test_an_unchanged_second_pass_calls_neither_map_nor_reduce(tmp_path):
    setup = Setup(tmp_path)
    first = Provider()
    out1, reuse1 = setup.run(first)
    assert (first.count("ExtractionPartial"), first.count("ExtractionOutput")) == (3, 1)
    assert not reuse1.reused
    again = Provider()
    out2, reuse2 = setup.run(again)
    assert again.requests == [] and reuse2.reused
    assert out2 == out1


def reduce_changes(tmp_path):
    prompts = tmp_path / "prompts"
    shutil.copytree(PROMPTS_DIR, prompts)
    current = prompt_refs()["extract_reduce"]
    shutil.copy(prompts / current.filename, prompts / "extract_reduce_v99.md")
    return prompts


def test_a_changed_reduce_prompt_version_makes_a_reduce_call_only(tmp_path):
    prompts = reduce_changes(tmp_path)
    setup = Setup(tmp_path, prompts)
    setup.run(Provider())
    newer = Provider()
    refs = {**prompt_refs(), "extract_reduce": PromptRef("extract_reduce", "v99")}
    _, reuse = setup.run(newer, prompts=refs)
    assert (newer.count("ExtractionPartial"), newer.count("ExtractionOutput")) == (0, 1)
    assert not reuse.reused


def test_a_changed_reduce_prompt_file_makes_a_reduce_call_only(tmp_path):
    prompts = reduce_changes(tmp_path)
    setup = Setup(tmp_path, prompts)
    setup.run(Provider())
    file = prompts / ("extract_reduce_" + prompt_refs()["extract_reduce"].version + ".md")
    file.write_text(file.read_text() + "\nextra line\n")  # same version, new system prompt
    changed = Provider()
    _, reuse = setup.run(changed)
    assert (changed.count("ExtractionPartial"), changed.count("ExtractionOutput")) == (0, 1)
    assert not reuse.reused


def test_a_changed_gateway_rule_makes_a_reduce_call(tmp_path):
    prompts = reduce_changes(tmp_path)
    setup = Setup(tmp_path, prompts)
    setup.run(Provider())
    file = prompts / "gateway_data_rule_v1.md"
    file.write_text(file.read_text() + "\nextra rule\n")  # the map windows miss too
    changed = Provider()
    _, reuse = setup.run(changed)
    assert changed.count("ExtractionOutput") == 1 and not reuse.reused


def test_a_changed_schema_makes_a_reduce_call_only(tmp_path, monkeypatch):
    setup = Setup(tmp_path)
    setup.run(Provider())
    real = rt.schema_json
    from pipeline.schemas import ExtractionOutput

    monkeypatch.setattr(
        rt, "schema_json", lambda m: real(m) + " " if m is ExtractionOutput else real(m)
    )
    changed = Provider()
    _, reuse = setup.run(changed)
    assert (changed.count("ExtractionPartial"), changed.count("ExtractionOutput")) == (0, 1)
    assert not reuse.reused


def test_a_changed_model_makes_a_reduce_call(tmp_path):
    setup = Setup(tmp_path)
    setup.run(Provider())
    other = Provider()
    _, reuse = setup.run(other, model="claude-haiku-5-5")
    assert other.count("ExtractionOutput") == 1 and not reuse.reused


def test_one_changed_window_makes_that_map_call_and_a_reduce_call(tmp_path):
    setup = Setup(tmp_path)
    setup.run(Provider())
    changed = Provider()
    _, reuse = setup.run(changed, doc=docs(p2=f"{QUOTES[2]} changed {FILLER}"))
    assert (changed.count("ExtractionPartial"), changed.count("ExtractionOutput")) == (1, 1)
    assert not reuse.reused


def test_a_different_redaction_changes_the_reduce_input(tmp_path):
    setup = Setup(tmp_path)
    setup.run(Provider())
    # redacting a name that is on the pages changes every window and the reduce blocks
    again = Provider()
    _, reuse = setup.run(again, redactor=Redactor(["Eis nummer"]))
    assert again.count("ExtractionOutput") == 1 and not reuse.reused


def test_a_missing_or_damaged_saved_extraction_runs_the_reduce(tmp_path):
    setup = Setup(tmp_path)
    setup.run(Provider())
    saved = (setup.folder / "extraction.json").read_text()
    key = (setup.folder / "extraction_key.json").read_text()

    def restore() -> None:
        (setup.folder / "extraction.json").write_text(saved)
        (setup.folder / "extraction_key.json").write_text(key)

    cases = [
        (setup.folder / "extraction.json").unlink,  # missing
        lambda: (setup.folder / "extraction.json").write_text(saved + " "),  # edited
        lambda: (setup.folder / "extraction.json").write_text("{not json"),
        lambda: (setup.folder / "extraction_key.json").unlink(),
        lambda: (setup.folder / "extraction_key.json").write_text("[]"),
    ]
    for damage in cases:
        restore()
        damage()
        provider = Provider()
        _, reuse = setup.run(provider)
        assert provider.count("ExtractionOutput") == 1 and not reuse.reused
        assert provider.count("ExtractionPartial") == 0


def test_a_saved_file_that_no_longer_fits_the_schema_runs_the_reduce(tmp_path):
    setup = Setup(tmp_path)
    setup.run(Provider())
    path = setup.folder / "extraction.json"
    broken = json.dumps({"lots": "nope"})
    path.write_text(broken)
    sidecar = json.loads((setup.folder / "extraction_key.json").read_text())
    sidecar["extraction_sha256"] = hashlib.sha256(broken.encode()).hexdigest()
    (setup.folder / "extraction_key.json").write_text(json.dumps(sidecar))
    provider = Provider()
    _, reuse = setup.run(provider)
    assert provider.count("ExtractionOutput") == 1 and not reuse.reused


def test_citations_are_verified_again_on_reuse(tmp_path):
    setup = Setup(tmp_path)
    fresh, _ = setup.run(Provider())
    assert [c.citation.verified for c in fresh.knockout_criteria] == [True, False]
    # a hand-edited file that claims the made-up quote is verified (and a good one is not)
    path = setup.folder / "extraction.json"
    saved = json.loads(path.read_text())
    saved["knockout_criteria"][0]["citation"]["verified"] = False
    saved["knockout_criteria"][1]["citation"]["verified"] = True
    text = json.dumps(saved)
    path.write_text(text)
    key = setup.folder / "extraction_key.json"
    sidecar = json.loads(key.read_text())
    sidecar["extraction_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    key.write_text(json.dumps(sidecar))
    provider = Provider()
    reused, reuse = setup.run(provider)
    assert reuse.reused and provider.requests == []
    assert [c.citation.verified for c in reused.knockout_criteria] == [True, False]


def test_a_failed_map_window_means_no_reuse(tmp_path):
    setup = Setup(tmp_path)

    class OneRefusal(Provider):
        refused = False

        def send(self, request):
            if '"title": "ExtractionPartial"' in request.system and not self.refused:
                self.refused = True
                self.requests.append(request)
                return reply("", stop="refusal")
            return super().send(request)

    setup.run(OneRefusal())
    provider = Provider()
    _, reuse = setup.run(provider)
    assert provider.count("ExtractionPartial") == 1 and provider.count("ExtractionOutput") == 1
    assert not reuse.reused


def test_the_default_extract_is_unchanged_without_reuse():
    provider = Provider()
    gateway = Gateway({"anthropic": provider}, MemoryCallLog(), sleep=lambda _s: None)
    env = StepEnv(
        gateway=gateway,
        model=MODEL,
        prompts=prompt_refs(),
        context=CONTEXT,
        redactor=Redactor(),
    )
    extract(docs(), env)
    assert (provider.count("ExtractionPartial"), provider.count("ExtractionOutput")) == (3, 1)


# --- run_tender -----------------------------------------------------------------------


def reduce_requests(provider: TenderProvider) -> int:
    return sum('"title": "ExtractionOutput"' in r.system for r in provider.requests)


def map_requests(provider: TenderProvider) -> int:
    return sum('"title": "ExtractionPartial"' in r.system for r in provider.requests)


def test_a_rerun_with_overwrite_reuses_the_extraction_and_says_so(tmp_path):
    kb = kb_copy(tmp_path)
    first = TenderProvider()
    code, out, folder = go(tmp_path, first, kb=kb)
    assert code == 0 and reduce_requests(first) == 1
    assert run_json(folder)["extraction_reused"] is False
    assert "extraction reused: false" in "\n".join(out)
    extraction = (folder / "extraction.json").read_text()
    key = json.loads((folder / "extraction_key.json").read_text())["key"]
    assert key["prompt"].startswith("extract_reduce_") and len(key["map_keys"]) >= 1

    second = TenderProvider()
    code, out, _ = go(tmp_path, second, "--overwrite", kb=kb)
    assert code == 0
    assert map_requests(second) == 0 and reduce_requests(second) == 0
    assert (folder / "extraction.json").read_text() == extraction
    assert run_json(folder)["extraction_reused"] is True
    assert "extraction reused: true" in "\n".join(out)
    assert json.loads((folder / "extraction_key.json").read_text())["key"] == key
    assert second.requests  # screening, matching and memo are still called

    third = TenderProvider()  # the reused run saved the key again
    go(tmp_path, third, "--overwrite", kb=kb)
    assert reduce_requests(third) == 0 and run_json(folder)["extraction_reused"] is True


def test_no_map_cache_disables_extraction_reuse(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    provider = TenderProvider()
    _, out, _ = go(tmp_path, provider, "--overwrite", "--no-map-cache", kb=kb)
    assert reduce_requests(provider) == 1 and map_requests(provider) >= 1
    assert run_json(folder)["extraction_reused"] is False
    assert not (folder / "extraction_key.json").exists()
    assert "extraction reused" not in "\n".join(out)


def test_a_changed_stage2_model_in_a_rerun_calls_the_reduce(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    provider = TenderProvider()
    go(tmp_path, provider, "--overwrite", "--stage2-model", "claude-haiku-5-5", kb=kb)
    assert reduce_requests(provider) == 1
    assert run_json(folder)["extraction_reused"] is False


def test_a_damaged_key_file_in_a_rerun_calls_the_reduce(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    (folder / "extraction_key.json").write_text("garbage")
    provider = TenderProvider()
    go(tmp_path, provider, "--overwrite", kb=kb)
    assert map_requests(provider) == 0 and reduce_requests(provider) == 1
    assert run_json(folder)["extraction_reused"] is False


# --- decision M1: estimate from the saved extraction, stop before matching, resume ---------


def test_the_estimate_uses_the_real_count_when_the_saved_extraction_is_reusable(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    saved = json.loads((folder / "extraction.json").read_text())
    real = sum(
        1
        for c in saved["knockout_criteria"]
        if c["kind"] in ("exclusion", "suitability")
        or (c["kind"] == "minimum_requirement" and (c["proof"] or "").strip())
    )
    for name in ("run.json", "screening.json", "matching.json", "memo.json", "memo.md"):
        (folder / name).unlink()
    provider = TenderProvider()
    _, out, _ = go(tmp_path, provider, kb=kb)  # no --overwrite: resumes
    text = "\n".join(out)
    assert f"the saved extraction's key matches; matching uses its {real} evidence" in text
    assert "map and reduce are 0" in text
    report = run_json(folder)
    assert report["extraction_reused"] is True
    assert "saved extraction's key matches" in report["estimate_source"]
    reused = Decimal(report["expected_cost_usd"])
    # The same tender with nothing saved: map and reduce are priced, ten evidence knock-outs.
    fresh = TenderProvider()
    _, out2, folder2 = go(tmp_path / "other", fresh, kb=kb)
    assert "assumes 10 evidence knock-outs" in "\n".join(out2)
    assert Decimal(run_json(folder2)["expected_cost_usd"]) > reused


def test_a_changed_key_falls_back_to_the_default_estimate(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    for name in ("run.json", "screening.json", "matching.json", "memo.json", "memo.md"):
        (folder / name).unlink()
    key = json.loads((folder / "extraction_key.json").read_text())
    key["key"]["model"] = "other-model"
    (folder / "extraction_key.json").write_text(json.dumps(key))
    _, out, _ = go(tmp_path, TenderProvider(), kb=kb)
    assert "assumes 10 evidence knock-outs" in "\n".join(out)


def test_the_run_records_the_knockout_basis_lists(tmp_path):
    _, _, folder = go(tmp_path, TenderProvider())
    assert run_json(folder)["knockout_basis"] == {
        "evidence": ["KO-01", "KO-02"],
        "commitment": ["KO-03"],
        "formal": ["KO-04"],
    }


def test_a_run_stops_before_matching_when_matching_and_memo_exceed_the_cap_left(tmp_path):
    # Reduce bills 1.4M input tokens (USD 2.80 at USD 2 per million); the cap of 2.95 leaves
    # about USD 0.15 for matching and the memo, which are expected to cost USD 0.18.
    provider = TenderProvider(heavy=("ExtractionOutput",))
    code, out, folder = go(tmp_path, provider, cap="2.95")
    report = run_json(folder)
    assert code == 3 and report["stop_reason"] == "cost_cap"
    assert not any(r.tools for r in provider.requests)  # matching never started
    assert report["stages_completed"] == ["filter", "screening", "extraction"]
    assert (folder / "extraction.json").exists() and not (folder / "matching.json").exists()
    assert "stopping before matching" in "\n".join(out)


def test_resume_without_overwrite_refuses_when_a_run_output_exists(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    for name in ("run.json", "screening.json", "matching.json", "memo.json", "memo.md"):
        provider = TenderProvider()
        # Only this one output is left of the run.
        shutil.copytree(folder, tmp_path / f"copy-{name}")
        copy = tmp_path / f"copy-{name}"
        for other in ("run.json", "screening.json", "matching.json", "memo.json", "memo.md"):
            if other != name:
                (copy / other).unlink()
        code, out, _ = go_in(tmp_path, copy, provider, kb)
        assert code == 2 and provider.requests == [] and name in "\n".join(out)


def go_in(tmp_path, folder, provider, kb):
    """Run on a folder prepared elsewhere: the copy becomes the tender's output folder."""
    target = tmp_path / "resume" / "memos" / "9001"
    if target.exists():
        shutil.rmtree(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, target)
    return go(tmp_path / "resume", provider, kb=kb)


def test_resume_without_overwrite_proceeds_with_only_the_map_folder_and_extraction_files(
    tmp_path,
):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    for name in ("run.json", "screening.json", "matching.json", "memo.json", "memo.md"):
        (folder / name).unlink()
    assert (folder / "map").is_dir() and (folder / "extraction_key.json").exists()
    provider = TenderProvider()
    code, _, _ = go(tmp_path, provider, kb=kb)
    assert code == 0 and reduce_requests(provider) == 0 and map_requests(provider) == 0
    assert run_json(folder)["extraction_reused"] is True


def test_saved_extraction_files_are_kept_when_a_run_stops_before_extraction(tmp_path):
    kb = kb_copy(tmp_path)
    _, _, folder = go(tmp_path, TenderProvider(), kb=kb)
    before = {n: (folder / n).read_bytes() for n in ("extraction.json", "extraction_key.json")}
    code, _, _ = go(tmp_path, TenderProvider(decision="reject"), "--overwrite", kb=kb)
    assert code == 0 and run_json(folder)["stop_reason"] == "screening_reject"
    assert {n: (folder / n).read_bytes() for n in before} == before
    assert (folder / "map").is_dir()
