"""Approval write path in database mode (ui_db.md UD3). Test schema, scratch Paths, no network."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.approvals import DecisionRefused, DryRunNotWritten, decide
from app.crm_dry_run import DryRunRefused, build_payload, write_crm_dry_run
from app.paths import Paths
from app.store_db import DbStore
from db.approvals import ApprovalExists, decision_transaction, insert_approval, lock_tender
from ingest.parsing import AMSTERDAM
from tests import db_seed as seed
from tests.ui_memo import memo_dict

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)
FUTURE = datetime(2026, 12, 20, 14, tzinfo=AMSTERDAM)
PAYLOAD_KEYS = {
    "tender_id", "memo_version", "title", "buyer_name", "deadline_at", "estimated_value_eur",
    "fit_score", "fit_score_min", "fit_score_max", "recommendation", "tenderned_url",
    "memo_sha256", "decided_at", "decided_by", "comment",
}  # fmt: skip

pytestmark = pytest.mark.db


def _tender(engine, proc: str = "A", recs=("bid_conditional",), **cols) -> tuple[int, list[int]]:
    """A tender with one memo per entry of recs (the last is current); returns memo ids."""
    cols.setdefault("deadline_at", FUTURE)
    with engine.begin() as conn:
        t = seed.add_tender(conn, proc, title=f"Tender {proc}", buyer_name="Buyer", **cols)
        ids = []
        for i, rec in enumerate(recs, start=1):
            content = memo_dict(t, recommendation=rec, summary=f"summary v{i}")
            ids.append(
                seed.add_memo(
                    conn,
                    t,
                    version=i,
                    is_current=i == len(recs),
                    content=content,
                    recommendation=rec,
                )
            )
    return t, ids


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    return Paths(DATA_ROOT=tmp_path / "data")


def _rows(engine) -> list[dict]:
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT * FROM approvals ORDER BY id")).mappings().all()
    return [dict(r) for r in rows]


def _dec(engine, paths, t, ver=1, decision="approved", comment="fine", now=NOW, user="ann"):
    record, _approval_id = decide(
        DbStore(engine), paths, t, ver, decision, user=user, comment=comment, now=now
    )
    return record


def _refused(engine, paths, t, code, **kw):
    before = len(_rows(engine))
    with pytest.raises(DecisionRefused) as info:
        _dec(engine, paths, t, **kw)
    assert info.value.code == code
    assert len(_rows(engine)) == before
    return info.value


def test_approve_a_bid_memo_writes_one_row_and_the_dry_run(clean_db, paths) -> None:
    t, (m,) = _tender(clean_db)
    record = _dec(clean_db, paths, t, comment="  go  ")
    (row,) = _rows(clean_db)
    assert row["memo_id"] == m and row["decision"] == "approved"
    assert row["decided_by"] == "ann" and row["comment"] == "go"
    assert row["decided_at"] == NOW and row["crm_status"] == "pending"
    assert record.crm_status == "pending" and record.tender_id == t
    dry = paths.CRM_DRY_RUN / "db" / f"{t}.json"
    body = json.loads(dry.read_text())
    assert set(body["deal"]) == PAYLOAD_KEYS
    assert body["deal"]["memo_sha256"] == record.memo_sha256
    assert not (paths.CRM_DRY_RUN / f"{t}.json").exists()
    assert not paths.APPROVALS.exists()


def test_reject_with_a_comment_writes_a_row_and_no_file(clean_db, paths) -> None:
    t, _ = _tender(clean_db)
    _dec(clean_db, paths, t, decision="rejected", comment="too big")
    (row,) = _rows(clean_db)
    assert row["decision"] == "rejected" and row["crm_status"] == "not_applicable"
    assert not paths.CRM_DRY_RUN.exists()


def test_approving_a_no_bid_memo_needs_a_comment_and_writes_no_file(clean_db, paths) -> None:
    t, _ = _tender(clean_db, recs=("no_bid",))
    _refused(clean_db, paths, t, "comment_required", comment="")
    _dec(clean_db, paths, t, comment="we agree")
    (row,) = _rows(clean_db)
    assert row["decision"] == "approved" and row["crm_status"] == "not_applicable"
    assert not paths.CRM_DRY_RUN.exists()


def test_each_refusal_code_leaves_the_rows_unchanged(clean_db, paths) -> None:
    unknown, _ = _tender(clean_db, "U")
    _refused(clean_db, paths, unknown, "unknown_memo", ver=9)
    _refused(clean_db, paths, 99999, "unknown_memo")
    _refused(clean_db, paths, unknown, "comment_required", decision="rejected", comment=None)
    stale, _ = _tender(clean_db, "S", recs=("bid", "bid"))
    _refused(clean_db, paths, stale, "stale_memo", ver=1)
    cancelled, _ = _tender(clean_db, "C", is_cancelled=True)
    _refused(clean_db, paths, cancelled, "cancelled")
    pending, _ = _tender(clean_db, "P", status="shortlisted")
    _refused(clean_db, paths, pending, "reanalysis_pending")
    closed, _ = _tender(clean_db, "Z", deadline_at=datetime(2026, 12, 1, tzinfo=AMSTERDAM))
    _refused(clean_db, paths, closed, "closed")
    with pytest.raises(DecisionRefused) as bad:
        _dec(clean_db, paths, unknown, user="   ")
    assert bad.value.code == "bad_user"
    with pytest.raises(DecisionRefused) as long:
        _dec(clean_db, paths, unknown, comment="x" * 1001)
    assert long.value.code == "comment_too_long"
    assert _rows(clean_db) == []


def test_the_same_memo_twice_gives_already_decided_with_the_first_record(clean_db, paths) -> None:
    t, _ = _tender(clean_db)
    first = _dec(clean_db, paths, t, user="ann")
    refused = _refused(clean_db, paths, t, "already_decided", user="bob", decision="rejected")
    assert refused.existing is not None
    assert refused.existing.decided_by == "ann" and refused.existing.decision == "approved"
    assert refused.existing.memo_sha256 == first.memo_sha256


def test_v1_approved_then_v2_is_tender_approved(clean_db, paths) -> None:
    t, ids = _tender(clean_db, recs=("bid", "bid"))
    with clean_db.begin() as conn:
        seed.add_approval(conn, ids[0], "approved")
    _refused(clean_db, paths, t, "tender_approved", ver=2)


def test_v1_rejected_then_v2_can_be_approved_and_the_dry_run_carries_v2(clean_db, paths) -> None:
    t, ids = _tender(clean_db, recs=("bid", "bid"))
    with clean_db.begin() as conn:
        seed.add_approval(conn, ids[0], "rejected", comment="no")
    _dec(clean_db, paths, t, ver=2)
    rows = _rows(clean_db)
    assert [r["memo_id"] for r in rows] == [ids[0], ids[1]]
    body = json.loads((paths.CRM_DRY_RUN / "db" / f"{t}.json").read_text())
    assert body["memo_version"] == 2 and body["deal"]["memo_version"] == 2


def test_a_closed_tender_cannot_be_approved_but_can_be_rejected(clean_db, paths) -> None:
    t, _ = _tender(clean_db, deadline_at=datetime(2026, 12, 1, tzinfo=AMSTERDAM))
    _refused(clean_db, paths, t, "closed")
    _dec(clean_db, paths, t, decision="rejected", comment="late")
    assert [r["decision"] for r in _rows(clean_db)] == ["rejected"]


def test_two_threads_deciding_one_tender_write_one_row(clean_db, paths) -> None:
    t, _ = _tender(clean_db)
    barrier = threading.Barrier(2)
    results: list[object] = []

    def worker(user: str) -> None:
        store = DbStore(clean_db)
        barrier.wait(timeout=10)
        try:
            record, _approval_id = decide(
                store, paths, t, 1, "approved", user=user, comment="x", now=NOW
            )
            results.append(record)
        except DecisionRefused as refused:
            results.append(refused)

    threads = [threading.Thread(target=worker, args=(u,)) for u in ("ann", "bob")]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=30)
    assert len(_rows(clean_db)) == 1
    refusals = [r for r in results if isinstance(r, DecisionRefused)]
    assert len(results) == 2 and len(refusals) == 1
    assert refusals[0].code == "already_decided" and refusals[0].existing is not None


def test_insert_approval_twice_for_one_memo_raises_approval_exists(clean_db) -> None:
    t, (m,) = _tender(clean_db)
    args = dict(
        memo_id=m, decision="approved", decided_by="ann", comment=None, decided_at=NOW,
        crm_status="not_applicable",
    )  # fmt: skip
    with decision_transaction(clean_db) as conn:
        assert lock_tender(conn, t) and not lock_tender(conn, t + 1000)
        insert_approval(conn, **args)
        with pytest.raises(ApprovalExists):
            insert_approval(conn, **args)
    assert len(_rows(clean_db)) == 1


def test_the_dry_run_gate_refuses_without_an_approved_row(clean_db, paths) -> None:
    t, _ = _tender(clean_db)
    _dec(clean_db, paths, t, decision="rejected", comment="no")
    store = DbStore(clean_db)
    payload = build_payload(
        store.memo(t), store.tender_display(t), store.approvals_for_tender(t)[0]
    )
    with pytest.raises(DryRunRefused):
        write_crm_dry_run(paths, t, payload, store=store, subdir="db")
    assert not paths.CRM_DRY_RUN.exists()


def test_a_failed_dry_run_keeps_the_row_and_signals(clean_db, paths, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("disk")

    monkeypatch.setattr("app.approvals.write_crm_dry_run", boom)
    t, _ = _tender(clean_db)
    with pytest.raises(DryRunNotWritten) as info:
        _dec(clean_db, paths, t)
    assert info.value.record.crm_status == "pending"
    assert len(_rows(clean_db)) == 1
