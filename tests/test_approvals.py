"""Approval write path and CRM dry-run gate (plan U2). Fixtures only; no network."""

from __future__ import annotations

import ast
import json
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from app.approvals import (
    COMMENT_MAX,
    DecisionRefused,
    DryRunNotWritten,
    append_decision,
    comment_required,
    decide,
)
from app.crm_dry_run import DryRunRefused, build_payload, write_crm_dry_run
from app.paths import Paths
from app.store import ApprovalRecord, FileStore
from ingest.parsing import AMSTERDAM

FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"
ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    shutil.copytree(FIXTURE, root)
    return Paths(DATA_ROOT=root)


@pytest.fixture()
def store(paths: Paths) -> FileStore:
    return FileStore(paths)


def _lines(paths: Paths) -> list[dict]:
    if not paths.APPROVALS.is_file():
        return []
    return [json.loads(x) for x in paths.APPROVALS.read_text().splitlines() if x.strip()]


def _edit(path: Path, **kw) -> None:
    data = json.loads(path.read_text())
    data.update(kw)
    path.write_text(json.dumps(data))


def _dec(store, paths, tid=1001, ver=1, decision="approved", comment=None, user="ann", now=NOW):
    record, _approval_id = decide(
        store, paths, tid, ver, decision, user=user, comment=comment, now=now
    )
    return record


def _refused(store, paths, code, **kw):
    before = paths.APPROVALS.read_bytes() if paths.APPROVALS.is_file() else b""
    with pytest.raises(DecisionRefused) as info:
        _dec(store, paths, **kw)
    assert info.value.code == code
    after = paths.APPROVALS.read_bytes() if paths.APPROVALS.is_file() else b""
    assert before == after
    assert not paths.CRM_DRY_RUN.exists()
    return info.value


def test_approve_writes_line_and_dry_run(store, paths) -> None:
    rec = _dec(store, paths)
    (line,) = _lines(paths)
    assert line["schema"] == "approval.v1"
    assert line["crm_status"] == "pending"
    assert line["decided_by"] == "ann"
    assert line["decided_at"] == NOW.isoformat()
    assert rec.memo_sha256 == line["memo_sha256"]
    dry = json.loads((paths.CRM_DRY_RUN / "1001.json").read_text())
    assert dry["schema"] == "crm_dry_run.v1"
    assert dry["deal"]["title"] == "Fixture tender one"
    assert dry["deal"]["memo_sha256"] == rec.memo_sha256
    assert dry["deal"]["fit_score_min"] == 20


def test_reject_with_comment_no_dry_run(store, paths) -> None:
    _dec(store, paths, decision="rejected", comment="too big")
    (line,) = _lines(paths)
    assert line["crm_status"] == "not_applicable"
    assert line["comment"] == "too big"
    assert not paths.CRM_DRY_RUN.exists()


def test_refusals(store, paths) -> None:
    _refused(store, paths, "unknown_memo", ver=9)
    _refused(store, paths, "stale_memo", tid=1002, ver=1, comment="c")
    _refused(store, paths, "bad_user", user="  ")
    _refused(store, paths, "bad_user", user="x" * 101)
    _refused(store, paths, "comment_too_long", comment="x" * (COMMENT_MAX + 1))
    _refused(store, paths, "comment_required", decision="rejected")
    _edit(paths.EVAL_MEMOS / "1001" / "run.json", cancelled=True)
    _refused(store, paths, "cancelled")
    _edit(paths.EVAL_MEMOS / "1001" / "run.json", cancelled=False, stages_completed=["filter"])
    _refused(store, paths, "reanalysis_pending")


def test_closed_blocks_approve_not_reject(store, paths) -> None:
    late = datetime(2026, 12, 30, tzinfo=AMSTERDAM)
    _refused(store, paths, "closed", now=late)
    _dec(store, paths, decision="rejected", comment="late", now=late)
    assert len(_lines(paths)) == 1


def test_already_decided_returns_first(store, paths) -> None:
    first = _dec(store, paths)
    err = _refused_keep(store, paths)
    assert err.existing == first
    assert len(_lines(paths)) == 1


def _refused_keep(store, paths):
    with pytest.raises(DecisionRefused) as info:
        _dec(store, paths)
    assert info.value.code == "already_decided"
    return info.value


def test_tender_approved_blocks_new_version(store, paths) -> None:
    folder = paths.EVAL_MEMOS / "1002"
    (folder / "memo_current.json").write_text(json.dumps({"version": 1}))
    _dec(store, paths, tid=1002, ver=1, comment="override")
    (folder / "memo_current.json").write_text(json.dumps({"version": 2}))
    _refused_tender(store, paths)


def _refused_tender(store, paths):
    with pytest.raises(DecisionRefused) as info:
        _dec(store, paths, tid=1002, ver=2)
    assert info.value.code == "tender_approved"
    assert len(_lines(paths)) == 1


def test_rejected_then_new_version_can_be_approved(store, paths) -> None:
    folder = paths.EVAL_MEMOS / "1002"
    (folder / "memo_current.json").write_text(json.dumps({"version": 1}))
    _dec(store, paths, tid=1002, ver=1, decision="rejected", comment="no")
    (folder / "memo_current.json").write_text(json.dumps({"version": 2}))
    rec = _dec(store, paths, tid=1002, ver=2)
    assert [x["decision"] for x in _lines(paths)] == ["rejected", "approved"]
    dry = json.loads((paths.CRM_DRY_RUN / "1002.json").read_text())
    assert dry["memo_version"] == 2
    assert dry["deal"]["memo_sha256"] == rec.memo_sha256


def test_comment_rules(store, paths) -> None:
    assert comment_required("rejected", "bid")
    assert comment_required("approved", "no_bid")
    assert not comment_required("approved", "bid")
    _edit(paths.EVAL_MEMOS / "1001" / "memo.json", recommendation="no_bid")
    _refused(store, paths, "comment_required")
    rec = _dec(store, paths, comment="over\x00ride")
    assert rec.comment == "override"
    # approve on a no_bid memo records the decision but writes no dry run
    assert rec.crm_status == "not_applicable"
    assert not paths.CRM_DRY_RUN.exists()


def test_approve_bid_without_comment(store, paths) -> None:
    _edit(paths.EVAL_MEMOS / "1001" / "memo.json", recommendation="bid")
    assert _dec(store, paths).comment is None


def test_concurrent_decide_one_line(paths) -> None:
    """Both threads start together and each decide() lingers after its read, so without the
    lock both would see an empty file and append."""
    barrier = threading.Barrier(2)
    results: list[object] = []

    class Slow(FileStore):
        def approvals_for_tender(self, tender_id):
            seen = super().approvals_for_tender(tender_id)
            time.sleep(0.3)
            return seen

    def run() -> None:
        barrier.wait(timeout=5)
        try:
            results.append(_dec(Slow(paths), paths))
        except DecisionRefused as exc:
            results.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(_lines(paths)) == 1
    refused = [r for r in results if isinstance(r, DecisionRefused)]
    assert len(refused) == 1
    assert refused[0].code == "already_decided"
    assert refused[0].existing is not None


def test_tab_stripped(store, paths) -> None:
    rec = _dec(store, paths, decision="rejected", comment="a\tb\nc")
    assert rec.comment == "ab\nc"


def test_dry_run_not_written_is_signalled(store, paths, monkeypatch) -> None:
    monkeypatch.setattr(FileStore, "tender_display", lambda self, tid: None)
    with pytest.raises(DryRunNotWritten) as info:
        _dec(store, paths)
    assert info.value.record.crm_status == "pending"
    assert len(_lines(paths)) == 1
    assert not paths.CRM_DRY_RUN.exists()


def test_dry_run_write_error_is_signalled(store, paths, monkeypatch) -> None:
    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr("app.approvals.write_crm_dry_run", boom)
    with pytest.raises(DryRunNotWritten):
        _dec(store, paths)
    assert len(_lines(paths)) == 1


def test_estimated_value_from_target_lots(store, paths) -> None:
    lot = lambda i, v: {"lot_identifier": i, "estimated_value_eur": v}  # noqa: E731
    memo = paths.EVAL_MEMOS / "1001" / "memo.json"
    _edit(
        memo,
        lots=[lot("L1", "100000.50"), lot("L2", 50), lot("L3", None)],
        target_lots=["L1", "L2"],
    )
    _dec(store, paths)
    dry = json.loads((paths.CRM_DRY_RUN / "1001.json").read_text())
    assert dry["deal"]["estimated_value_eur"] == "100050.50"


def test_estimated_value_all_lots_and_null(store, paths) -> None:
    memo = paths.EVAL_MEMOS / "1001" / "memo.json"
    lots = [
        {"lot_identifier": "A", "estimated_value_eur": "10"},
        {"lot_identifier": "B", "estimated_value_eur": "5"},
    ]
    _edit(memo, lots=lots, target_lots=[])
    rec = _dec(store, paths)
    tender = store.tender_display(1001)
    assert build_payload(store.memo(1001), tender, rec)["estimated_value_eur"] == "15"
    _edit(memo, lots=[{"lot_identifier": None, "estimated_value_eur": None}])
    assert build_payload(store.memo(1001), tender, rec)["estimated_value_eur"] is None


# -- CRM dry run ---------------------------------------------------------------------------


def test_dry_run_gate_refuses_without_approved_record(store, paths) -> None:
    memo = store.memo(1001)
    tender = store.tender_display(1001)
    rec = _dec(store, paths, decision="rejected", comment="no")
    payload = build_payload(memo, tender, rec)
    with pytest.raises(DryRunRefused):
        write_crm_dry_run(paths, 1001, payload)
    assert not paths.CRM_DRY_RUN.exists()


def test_dry_run_payload_keys_and_rerun_identical(store, paths) -> None:
    rec = _dec(store, paths)
    payload = build_payload(store.memo(1001), store.tender_display(1001), rec)
    assert set(payload) == {
        "tender_id", "memo_version", "title", "buyer_name", "deadline_at",
        "estimated_value_eur", "fit_score", "fit_score_min", "fit_score_max",
        "recommendation", "tenderned_url", "memo_sha256", "decided_at", "decided_by", "comment",
    }  # fmt: skip
    path = paths.CRM_DRY_RUN / "1001.json"
    first = path.read_bytes()
    write_crm_dry_run(paths, 1001, payload)
    assert path.read_bytes() == first


def test_payload_without_tenderned_detail(store, paths) -> None:
    (paths.SNAPSHOT / "tenders" / "1001" / "tenderned.json").unlink()
    rec = _dec(store, paths)
    dry = json.loads((paths.CRM_DRY_RUN / "1001.json").read_text())
    assert dry["deal"]["deadline_at"] is None
    assert dry["deal"]["estimated_value_eur"] is None
    assert rec.crm_status == "pending"


def test_append_decision_direct(tmp_path: Path) -> None:
    """append_decision writes one valid approval.v1 line under its own lock."""
    paths = Paths(DATA_ROOT=tmp_path / "data")
    record = ApprovalRecord(
        tender_id=42,
        memo_version=3,
        memo_sha256="abc123",
        decision="approved",
        decided_by="test_user",
        comment="looks good",
        decided_at=NOW,
        recommendation="bid",
        crm_status="pending",
    )
    append_decision(paths, record)
    lines = [json.loads(x) for x in paths.APPROVALS.read_text().splitlines() if x.strip()]
    assert len(lines) == 1
    line = lines[0]
    assert line["schema"] == "approval.v1"
    assert line["tender_id"] == 42
    assert line["memo_version"] == 3
    assert line["memo_sha256"] == "abc123"
    assert line["decision"] == "approved"
    assert line["decided_by"] == "test_user"
    assert line["comment"] == "looks good"
    assert line["decided_at"] == NOW.isoformat()
    assert line["recommendation"] == "bid"
    assert line["crm_status"] == "pending"


def test_no_contact_or_crm_import() -> None:
    # crm_dry_run.py must not import crm, db, requests or httpx.
    # approvals.py is allowed to import crm (C5 adds CRM sync to the db path) but
    # only as TYPE_CHECKING-guarded top-level imports and lazy function-level imports;
    # it must never import db/ directly (db access goes through store._engine only).
    for name in ("crm_dry_run.py",):
        tree = ast.parse((ROOT / "app" / name).read_text())
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for mod in mods:
                assert mod.split(".")[0] not in {"crm", "db", "requests", "httpx"}
                assert "contacts" not in mod

    # approvals.py must not import db/ directly (db access goes through store._engine).
    tree = ast.parse((ROOT / "app" / "approvals.py").read_text())
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods = [node.module]
        for mod in mods:
            assert not mod.startswith("db."), f"approvals.py must not import db.*: {mod}"
            assert "contacts" not in mod
