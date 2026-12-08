"""Human scores and re-scoring (plan U4). FakeProvider and fixtures only; no network."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

import app.human as human_module
from app.human import (
    RescoreRefused,
    ScoresInvalid,
    editable,
    read_human_scores,
    save_and_rescore,
    save_human_scores,
    scores_pending,
)
from app.paths import Paths
from app.services import Services
from app.store import FileStore
from evals.snapshot import Snapshot, load_tender
from pipeline.memo_input import HumanScores, MemoInputs, memo_inputs_for, memo_inputs_from_files
from pipeline.schemas import ExtractionOutput, MatchingOutput
from tests.fakes import reply
from tests.test_memo_build import DRAFT, REASON, make_env, memo_case, run

PAGE_FILE = Path(__file__).parent.parent / "app" / "pages" / "memo.py"
EVAL_SNAPSHOT = Path(__file__).parent / "fixtures" / "evals" / "snapshot"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
CANARY = "Zoe Secret rationale"
TENDER = 42


class Built:
    def __init__(self, paths: Paths, inputs: MemoInputs, services: Services, provider) -> None:
        self.paths, self.inputs, self.services, self.provider = paths, inputs, services, provider

    @property
    def folder(self) -> Path:
        return self.paths.EVAL_MEMOS / str(TENDER)

    def files(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in sorted(self.folder.iterdir())}


def _dump(model) -> str:
    return json.dumps(json.loads(model.model_dump_json()), indent=2)


@pytest.fixture()
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def make(*script, stages=("filter", "memo")) -> Built:
        inputs = memo_case()
        result, _, _ = run(tmp_path, inputs, reply(DRAFT), reply(REASON))
        paths = Paths(DATA_ROOT=tmp_path / "data")
        folder = paths.EVAL_MEMOS / str(TENDER)
        folder.mkdir(parents=True)
        (folder / "memo.json").write_text(_dump(result.memo), encoding="utf-8")
        (folder / "extraction.json").write_text(_dump(inputs.extraction), encoding="utf-8")
        (folder / "matching.json").write_text(_dump(inputs.matching), encoding="utf-8")
        (folder / "run.json").write_text(
            json.dumps(
                {"tender_id": TENDER, "stages_completed": list(stages), "stage2_model": "m"}
            ),
            encoding="utf-8",
        )
        # The memo is newer than the analysis files.
        past = datetime.now().timestamp() - 100
        for name in ("extraction.json", "matching.json"):
            os.utime(folder / name, (past, past))
        contacts = paths.SNAPSHOT / "tenders" / str(TENDER) / "contacts.json"
        contacts.parent.mkdir(parents=True)
        contacts.write_text(json.dumps({"names": ["Kanariepiet Jansen"]}), encoding="utf-8")
        env, provider, _ = make_env(*script)
        services = Services(
            store=FileStore(paths),
            paths=paths,
            now=lambda: NOW,
            user=lambda: "ann",
            gateway=env.gateway,
        )
        monkeypatch.setattr(
            human_module,
            "memo_inputs_from_files",
            lambda _paths, _tid, human: replace(inputs, human=human),
        )
        return Built(paths, inputs, services, provider)

    return make


# -- re-scoring ---------------------------------------------------------------------------


def test_unchanged_recommendation_makes_no_request_and_writes_a_new_version(built) -> None:
    b = built()
    scores = HumanScores(win_probability=3, rationale={"win_probability": CANARY})
    assert save_and_rescore(b.services, TENDER, scores) == 2
    assert b.provider.requests == []
    store = b.services.store
    assert store.current_version(TENDER) == 2
    old, new = store.memo(TENDER, 1), store.memo(TENDER, 2)
    assert new.is_current and not old.is_current
    assert (new.content["fit"]["provisional_min"], new.content["fit"]["provisional_max"]) != (
        old.content["fit"]["provisional_min"],
        old.content["fit"]["provisional_max"],
    )
    pointer = json.loads((b.folder / "memo_current.json").read_text())
    assert pointer["version"] == 2 and pointer["filename"] == "memo_v2.json"
    assert pointer["sha256"] == new.memo_sha256
    assert pointer["inputs"]["extraction_sha256"]
    assert read_human_scores(b.paths, TENDER).win_probability == 3


def test_a_band_change_makes_one_reason_request(built) -> None:
    b = built(reply({**REASON, "recommendation_reason": "Fit is high."}))
    scores = HumanScores(4, 4, 4, {"win_probability": CANARY})
    assert save_and_rescore(b.services, TENDER, scores) == 2
    assert len(b.provider.requests) == 1
    assert b.services.store.memo(TENDER).prompt_version.endswith("memo_reason_v2")
    assert b.services.store.memo(TENDER).content["recommendation"] == "bid"


def test_rationale_and_contact_never_reach_the_model(built) -> None:
    b = built(reply(REASON))
    save_and_rescore(b.services, TENDER, HumanScores(4, 4, 4, {"commercial": CANARY}))
    sent = b.provider.sent_text()
    assert CANARY not in sent and "Secret rationale" not in sent
    assert "Kanariepiet" not in sent and "inkoop@kanariestad.example" not in sent


def test_a_second_save_replaces_the_scores_file(built) -> None:
    b = built()
    save_human_scores(b.paths, TENDER, HumanScores(2, rationale={"win_probability": "a"}),
                      updated_by="ann", now=NOW)  # fmt: skip
    save_human_scores(b.paths, TENDER, HumanScores(5), updated_by="bob", now=NOW)
    on_disk = read_human_scores(b.paths, TENDER)
    assert on_disk.win_probability == 5 and on_disk.updated_by == "bob" and not on_disk.rationale
    assert [p.name for p in b.folder.iterdir() if p.name.startswith("human_scores")] == [
        "human_scores.json"
    ]
    assert json.loads((b.folder / "human_scores.json").read_text())["schema"] == "human_scores.v1"


@pytest.mark.parametrize("bad", [HumanScores(win_probability=6), HumanScores(commercial=0),
                                 HumanScores(rationale={"commercial": "x" * 401})])  # fmt: skip
def test_invalid_scores_are_refused_without_a_write(built, bad) -> None:
    b = built()
    before = b.files()
    with pytest.raises(ScoresInvalid):
        save_and_rescore(b.services, TENDER, bad)
    assert b.files() == before and b.provider.requests == []


def test_an_approved_tender_is_locked(built) -> None:
    b = built()
    sha = b.services.store.memo(TENDER).memo_sha256
    line = {
        "schema": "approval.v1", "tender_id": TENDER, "memo_version": 1, "memo_sha256": sha,
        "decision": "approved", "decided_by": "ann", "comment": None,
        "decided_at": NOW.isoformat(), "recommendation": "needs_review", "crm_status": "pending",
    }  # fmt: skip
    b.paths.APPROVALS.write_text(json.dumps(line) + "\n", encoding="utf-8")
    before = b.files()
    with pytest.raises(RescoreRefused) as caught:
        save_and_rescore(b.services, TENDER, HumanScores(3))
    assert caught.value.code == "locked"
    assert b.files() == before and b.provider.requests == []


def test_a_memo_without_the_memo_stage_is_reanalysis_pending(built) -> None:
    b = built(stages=("filter",))
    before = b.files()
    with pytest.raises(RescoreRefused) as caught:
        save_and_rescore(b.services, TENDER, HumanScores(3))
    assert caught.value.code == "reanalysis_pending"
    assert b.files() == before


def test_a_newer_extraction_means_inputs_changed(built) -> None:
    b = built()
    future = datetime.now().timestamp() + 100
    os.utime(b.folder / "extraction.json", (future, future))
    before = b.files()
    with pytest.raises(RescoreRefused) as caught:
        save_and_rescore(b.services, TENDER, HumanScores(3))
    assert caught.value.code == "inputs_changed"
    assert b.files() == before and b.provider.requests == []


def test_recorded_input_shas_catch_a_changed_file_on_a_later_version(built) -> None:
    b = built()
    save_and_rescore(b.services, TENDER, HumanScores(3))
    save_and_rescore(b.services, TENDER, HumanScores(2))  # same inputs: allowed, version 3
    assert b.services.store.current_version(TENDER) == 3
    path = b.folder / "matching.json"
    path.write_text(path.read_text() + " ", encoding="utf-8")
    past = datetime.now().timestamp() - 1000
    os.utime(path, (past, past))  # an old mtime does not hide the change
    with pytest.raises(RescoreRefused) as caught:
        save_and_rescore(b.services, TENDER, HumanScores(1))
    assert caught.value.code == "inputs_changed"


def test_editable_rules(built) -> None:
    b = built()
    record = b.services.store.memo(TENDER)
    assert editable(record, False, False)
    assert not editable(record, True, False) and not editable(record, False, True)
    assert not editable(replace(record, is_current=False), False, False)
    assert not editable(replace(record, is_cancelled=True), False, False)
    assert not editable(replace(record, tender_status="reanalysis_pending"), False, False)


# -- partial failure and the page ---------------------------------------------------------


def _page(b: Built) -> AppTest:
    at = AppTest.from_file(str(PAGE_FILE), default_timeout=30)
    at.session_state["services"] = b.services
    at.query_params["tender"] = str(TENDER)
    return at


def _boom(*_args, **_kwargs):
    raise OSError("disk full")


def test_a_failed_memo_write_keeps_the_scores_and_shows_the_banner(built, monkeypatch) -> None:
    b = built()
    monkeypatch.setattr(human_module, "save_memo_version", _boom)
    with pytest.raises(OSError):
        save_and_rescore(b.services, TENDER, HumanScores(3))
    assert read_human_scores(b.paths, TENDER).win_probability == 3
    assert not (b.folder / "memo_current.json").exists()
    assert scores_pending(b.paths, b.services.store, TENDER)
    at = _page(b).run()
    assert not at.exception
    assert any("Human scores saved, memo not updated" in w.value for w in at.warning)


def test_the_page_banner_rescore_button_creates_the_version_once(built) -> None:
    b = built()
    save_human_scores(b.paths, TENDER, HumanScores(3), updated_by="ann", now=NOW)
    future = datetime.now().timestamp() + 50
    os.utime(b.folder / "human_scores.json", (future, future))
    at = _page(b).run()
    assert any("memo not updated" in w.value for w in at.warning)
    next(x for x in at.button if x.label == "Re-score").click().run()
    assert not at.exception
    assert b.services.store.current_version(TENDER) == 2
    at.run()  # a rerun does not make another version
    assert b.services.store.current_version(TENDER) == 2 and b.provider.requests == []


def test_the_page_form_saves_scores_and_rescores(built) -> None:
    b = built()
    at = _page(b).run()
    assert not at.exception and not any("memo not updated" in w.value for w in at.warning)
    at.selectbox(key="score_win_probability").select(3)
    at.text_area(key="rationale_win_probability").set_value("Good fit.")
    next(x for x in at.button if x.label == "Save scores and re-score").click().run()
    assert not at.exception
    assert any("New memo version 2" in s.value for s in at.success)
    saved = read_human_scores(b.paths, TENDER)
    assert saved.win_probability == 3 and saved.rationale == {"win_probability": "Good fit."}
    assert b.services.store.current_version(TENDER) == 2


def test_the_form_is_hidden_when_the_tender_is_locked(built) -> None:
    b = built(stages=("filter",))
    at = _page(b).run()
    assert not at.exception
    assert not [x for x in at.button if x.label == "Save scores and re-score"]


# -- memo_inputs_from_files ---------------------------------------------------------------


def test_memo_inputs_from_files_matches_the_inline_inputs(tmp_path: Path) -> None:
    root = tmp_path / "data"
    shutil.copytree(EVAL_SNAPSHOT, root / "snapshot")
    paths = Paths(DATA_ROOT=root)
    case = memo_case()
    extraction = ExtractionOutput.model_validate_json(case.extraction.model_dump_json())
    matching = MatchingOutput.model_validate_json(case.matching.model_dump_json())
    folder = paths.EVAL_MEMOS / "9001"
    folder.mkdir(parents=True)
    (folder / "extraction.json").write_text(extraction.model_dump_json(), encoding="utf-8")
    (folder / "matching.json").write_text(matching.model_dump_json(), encoding="utf-8")
    human = HumanScores(3, 4, 5, {"commercial": "ok"})

    got = memo_inputs_from_files(paths, 9001, human)

    snapshot = Snapshot(root / "snapshot", "", "", None, None, (9001,))
    tender = load_tender(snapshot, 9001)
    want = memo_inputs_for(
        tender.notice, tender.sluitingsdatum, tender.tenderned, tender.docs,
        extraction, matching, human,
    )  # fmt: skip
    assert got == want
    assert got.tender_id == 9001 and got.closing is not None and got.human == human
    assert got.estimated_value_eur == Decimal(tender.notice.estimated_value)

    for name in ("extraction.json", "matching.json"):
        (folder / name).unlink()
    bare = memo_inputs_from_files(paths, 9001, None)
    assert bare.extraction is None and bare.matching is None and bare.human is None


def test_an_invalid_extraction_file_shows_only_a_generic_message(built, monkeypatch) -> None:
    b = built()
    monkeypatch.undo()  # use the real memo_inputs_from_files on the broken file
    secret = "![x](https://evil.example/a.png) Kanariepiet"
    (b.folder / "extraction.json").write_text(json.dumps({"lots": secret}), encoding="utf-8")
    past = datetime.now().timestamp() - 1000
    os.utime(b.folder / "extraction.json", (past, past))
    at = _page(b).run()
    at.selectbox(key="score_win_probability").select(3)
    next(x for x in at.button if x.label == "Save scores and re-score").click().run()
    assert not at.exception
    shown = " ".join(str(e.value) for kind in ("error", "warning", "success") for e in at.get(kind))
    assert "The memo was not updated" in shown
    assert "evil.example" not in shown and "Kanariepiet" not in shown and "lots" not in shown
    assert b.services.store.current_version(TENDER) == 1
    assert read_human_scores(b.paths, TENDER) is None
