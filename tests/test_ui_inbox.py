"""Tests for the file store and the inbox (plan U1). Fixtures only; no network, no model calls."""

from __future__ import annotations

import json
import shutil
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.inbox import badges, fit_text, ordered, visible, working_days_left
from app.paths import Paths
from app.safe_text import plain
from app.services import Services
from app.store import FileStore, InboxRow, parse_deadline
from ingest.parsing import AMSTERDAM

FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"
ENTRY = Path(__file__).parent.parent / "app" / "streamlit_app.py"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    shutil.copytree(FIXTURE, root)
    return Paths(DATA_ROOT=root)


def _row(tender_id: int, **kw) -> InboxRow:
    base = InboxRow(
        tender_id=tender_id,
        memo_version=1,
        memo_sha256="x",
        memo_created_at=datetime(2026, 12, 1, tzinfo=UTC),
        title=f"T{tender_id}",
        buyer_name="B",
        status="memo_ready",
        is_cancelled=False,
        deadline_at=datetime(2026, 12, 20, 14, tzinfo=AMSTERDAM),
        deadline_has_time=True,
        documents_access="tenderned",
        recommendation="needs_review",
        fit_score=None,
        fit_score_min=10,
        fit_score_max=40,
        confidence="medium",
        citations_total=2,
        citations_verified=2,
        memo_decision=None,
        tender_approved=False,
    )
    return replace(base, **kw)


def test_db9_order() -> None:
    d1 = datetime(2026, 12, 20, 14, tzinfo=AMSTERDAM)
    d2 = datetime(2026, 12, 21, 14, tzinfo=AMSTERDAM)
    rows = [
        _row(1, deadline_at=None, fit_score_max=90),
        _row(2, deadline_at=d2),
        _row(3, deadline_at=d1, fit_score_max=30),
        _row(4, deadline_at=d1, fit_score_max=60),
        _row(5, deadline_at=None, fit_score_max=95, fit_score=95, fit_score_min=95),
    ]
    assert [r.tender_id for r in ordered(rows, "deadline")] == [4, 3, 2, 5, 1]
    assert [r.tender_id for r in ordered(rows, "fit_best")][:2] == [5, 1]


def test_views() -> None:
    past = datetime(2026, 12, 1, tzinfo=AMSTERDAM)
    rows = [
        _row(1),
        _row(2, status="reanalysis_pending"),
        _row(3, memo_decision="rejected"),
        _row(4, tender_approved=True),  # approved in an earlier version
        _row(5, is_cancelled=True),
        _row(6, deadline_at=past),
    ]
    ids = lambda view: [r.tender_id for r in visible(rows, view, NOW)]  # noqa: E731
    assert ids("to_decide") == [1, 2]
    assert ids("decided") == [3, 4]
    assert ids("closed_or_cancelled") == [5, 6]
    assert ids("all") == [1, 2, 3, 4, 5, 6]
    assert "re-analysis pending" in badges(rows[1], NOW)
    assert "closed" in badges(rows[5], NOW)
    assert "cancelled" in badges(rows[4], NOW)
    assert "awaiting human scores" in badges(rows[0], NOW)


def test_working_days() -> None:
    friday = datetime(2026, 12, 11, 12, tzinfo=AMSTERDAM)
    monday = datetime(2026, 12, 14, 12, tzinfo=AMSTERDAM)
    assert working_days_left(monday, friday) == 1  # across the weekend
    assert working_days_left(friday, friday) == 0  # closing day
    assert working_days_left(None, friday) is None
    assert working_days_left(friday, monday) < 0


def test_fit_text() -> None:
    assert fit_text(_row(1, fit_score=64)) == "64"
    assert fit_text(_row(1, fit_score=None, fit_score_min=47, fit_score_max=79)) == "47-79"
    assert fit_text(_row(1, fit_score=None, fit_score_min=0, fit_score_max=0)) == "unscored"


def test_parse_deadline() -> None:
    dt, has_time = parse_deadline("2026-08-10T14:00:00")
    assert dt == datetime(2026, 8, 10, 14, tzinfo=AMSTERDAM) and has_time
    dt, has_time = parse_deadline("2027-01-15")
    assert (dt.hour, dt.minute) == (23, 59) and not has_time
    assert parse_deadline(None) == (None, False)


def test_store_inbox(paths: Paths) -> None:
    rows = FileStore(paths).inbox()
    assert [r.tender_id for r in rows] == [1001, 1002, 1003]
    assert [r.memo_version for r in rows] == [1, 2, 1]
    assert [r.status for r in rows] == ["memo_ready", "memo_ready", "reanalysis_pending"]
    assert rows[0].citations_total == 4 and rows[0].citations_verified == 3
    assert rows[1].fit_score == 64 and rows[1].recommendation == "bid"
    assert rows[2].deadline_has_time is False and rows[2].documents_access == "other_platform"


def test_store_memo_versions(paths: Paths) -> None:
    store = FileStore(paths)
    assert store.current_version(1002) == 2
    assert store.memo(1002).version == 2 and store.memo(1002).is_current
    old = store.memo(1002, 1)
    assert old is not None and not old.is_current
    assert [v.version for v in store.versions(1002)] == [2, 1]
    assert store.memo(1001).version == 1 and store.memo(9) is None


def test_approvals_and_decisions(paths: Paths) -> None:
    store = FileStore(paths)
    sha = store.memo(1001).memo_sha256
    good = {
        "schema": "approval.v1",
        "tender_id": 1001,
        "memo_version": 1,
        "memo_sha256": sha,
        "decision": "approved",
        "decided_by": "local",
        "comment": None,
        "decided_at": "2026-12-08T10:00:00+00:00",
        "recommendation": "needs_review",
        "crm_status": "pending",
    }
    bad = {"tender_id": 1001, "decision": "maybe"}
    paths.APPROVALS.write_text(json.dumps(bad) + "\n" + json.dumps(good) + "\n", encoding="utf-8")
    approvals = store.approvals_for_tender(1001)
    assert len(approvals) == 1 and approvals[0].decision == "approved"
    assert store.approvals_for_tender(1002) == []
    row = store.inbox()[0]
    assert row.memo_decision == "approved" and row.tender_approved
    assert store.versions(1001)[0].decision == "approved"


def test_docs_open_one_page_file(paths: Paths, monkeypatch) -> None:
    opened: list[str] = []
    original = Path.read_text

    def counting(self, *a, **k):
        if self.suffix == ".jsonl":
            opened.append(self.name)
        return original(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", counting)
    pages = FileStore(paths).docs(1001).pages(2)
    assert opened == ["bbbbbbbbbbbb.jsonl"]
    assert pages[0].text == "Page one of doc B"
    assert FileStore(paths).docs(1001).pages(99) == ()


def test_plain_escapes() -> None:
    out = plain("![x](https://evil.example/a.png) <b>")
    for ch in "[]()<>!":
        assert all(out[i - 1] == "\\" for i, c in enumerate(out) if c == ch and i > 0)
    assert out.startswith("\\!")


def test_inbox_page_order_and_escaping(paths: Paths) -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ENTRY), default_timeout=30)
    at.session_state["services"] = Services(store=FileStore(paths), now=lambda: NOW)
    at.run()
    assert not at.exception
    first_tab = [m.value for m in at.tabs[0].markdown]  # "To decide"
    titles = [v for v in first_tab if v.startswith("**")]
    # to_decide: 1001, 1002 share a deadline; 1002 has the higher fit_score_max; 1003 is later
    assert [t.split("**")[1] for t in titles] == [
        plain("![x](https://evil.example/a.png)"),
        "Fixture tender one",
        "Fixture tender three",
    ]
    for value in first_tab:
        assert "![x](" not in value
    assert not at.get("imgs")
    assert Counter(len(t.markdown) > 0 for t in at.tabs)[True] >= 1
