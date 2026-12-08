"""memo_view: load, citation re-check, redaction, sections (plan U3). Fixtures only."""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from app.memo_view import build_redactor, citation_views, load_memo, refusal_code, sections
from app.paths import Paths
from app.store import ApprovalRecord, FileStore
from ingest.parsing import AMSTERDAM
from tests.ui_memo import EMAIL, HOSTILE_QUOTE, PAGE, QUOTE, install

FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    shutil.copytree(FIXTURE, root)
    p = Paths(DATA_ROOT=root)
    install(p)
    return p


def _memo(paths: Paths):
    store = FileStore(paths)
    record = store.memo(1001)
    assert record is not None
    memo = load_memo(record)
    assert memo is not None
    return store, record, memo


def test_invalid_stored_memo_loads_as_none(paths: Paths) -> None:
    store = FileStore(paths)
    record = store.memo(1002)  # the plain fixture memo is not a full Memo
    assert record is not None and load_memo(record) is None


def test_redactor_replaces_planted_contact(paths: Paths) -> None:
    redactor = build_redactor(paths, 1001)
    out = redactor.redact(PAGE)
    assert EMAIL not in out and "Jan Kanariepiet" not in out and "[EMAIL]" in out
    assert build_redactor(paths, 1003).redact(PAGE).count("[EMAIL]") == 1  # no contacts.json


def test_citation_recheck_passes_and_redacts(paths: Paths) -> None:
    store, _, memo = _memo(paths)
    views = citation_views(memo, store.docs(1001), build_redactor(paths, 1001))
    first = views[0]
    assert first.quote == QUOTE and first.recheck == "passed" and not first.differs
    assert first.tag == "[LEIDRAAD p.1]"
    assert first.page_text is not None
    assert EMAIL not in first.page_text and "[EMAIL]" in first.page_text
    assert views[1].recheck == "failed" and views[1].quote == HOSTILE_QUOTE
    assert not views[1].differs  # stored False, re-check failed


def test_stored_true_but_page_changed_fails_and_differs(paths: Paths) -> None:
    pages = paths.SNAPSHOT / "tenders" / "1001" / "pages" / "aaaaaaaaaaaa.jsonl"
    pages.write_text(json.dumps({"page_no": 1, "text": "Completely different text."}) + "\n")
    store, _, memo = _memo(paths)
    first = citation_views(memo, store.docs(1001), build_redactor(paths, 1001))[0]
    assert first.stored_verified is True and first.recheck == "failed" and first.differs


def test_missing_page_keeps_stored_flag(paths: Paths) -> None:
    (paths.SNAPSHOT / "tenders" / "1001" / "pages" / "aaaaaaaaaaaa.jsonl").unlink()
    store, _, memo = _memo(paths)
    first = citation_views(memo, store.docs(1001), build_redactor(paths, 1001))[0]
    assert first.recheck == "page_missing" and first.stored_verified is True
    assert first.page_text is None and not first.differs


def test_sections(paths: Paths) -> None:
    _, _, memo = _memo(paths)
    s = sections(memo, NOW)
    assert s.label == "TER BEOORDELING"
    assert "awaiting human scores" in s.fit_text and "20-50" in s.fit_text
    assert s.deadlines[0] == ("Submission deadline", "2026-12-20 14:00", "[TenderNed API]")
    assert s.working_days_left == 8
    assert len(s.fit) == 7 and s.fit[0][0] == "Scope match with core capabilities"
    assert s.knockouts[0][4] == "⚠️ actie nodig" and s.commitments == ()
    assert s.risks[0][6] == "[LEIDRAAD p.1, niet geverifieerd]"
    assert s.limitations == ("Some citations could not be verified against the document text.",)


def test_date_only_deadline_shows_no_time(paths: Paths) -> None:
    install(paths, limitations=["deadline_date_only"])
    _, _, memo = _memo(paths)
    assert sections(memo, NOW).deadlines[0][1] == "2026-12-20"


def test_refusal_code(paths: Paths) -> None:
    store, record, _ = _memo(paths)
    assert refusal_code(record, [], NOW, "approved") is None
    late = datetime(2026, 12, 21, tzinfo=AMSTERDAM)
    assert refusal_code(record, [], late, "approved") == "closed"
    assert refusal_code(record, [], late, "rejected") is None


def test_refusal_code_state_refusals(paths: Paths) -> None:
    _, record, _ = _memo(paths)
    assert refusal_code(replace(record, is_current=False), [], NOW, "rejected") == "stale_memo"
    assert refusal_code(replace(record, is_cancelled=True), [], NOW, "rejected") == "cancelled"
    pending = replace(record, tender_status="reanalysis_pending")
    assert refusal_code(pending, [], NOW, "approved") == "reanalysis_pending"

    def approval(sha: str, decision: str = "approved") -> ApprovalRecord:
        return ApprovalRecord(1001, 1, sha, decision, "ann", None, NOW, "bid", "pending")

    assert (
        refusal_code(record, [approval(record.memo_sha256)], NOW, "rejected") == "already_decided"
    )
    assert refusal_code(record, [approval("other")], NOW, "rejected") == "tender_approved"
    assert refusal_code(record, [approval("other", "rejected")], NOW, "approved") is None
