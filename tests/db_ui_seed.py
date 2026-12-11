"""Seeds the three ui_data fixture tenders (1001-1003) into the test schema (ui_db.md UD2)."""

from __future__ import annotations

import json
from pathlib import Path

import sqlalchemy as sa

from app.store import parse_deadline
from tests import db_seed as seed

FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"
STATUS = {1001: "memo_ready", 1002: "memo_ready", 1003: "shortlisted"}


def _v2(fid: int) -> dict:
    return json.loads((FIXTURE / "eval_memos" / str(fid) / "memo_v2.json").read_text())


def seed_fixture_tenders(engine: sa.engine.Engine) -> dict[int, int]:
    """Insert 1001-1003; returns fixture id -> tenders.id. Memo content is the fixture's."""
    ids: dict[int, int] = {}
    with engine.begin() as conn:
        for fid in (1001, 1002, 1003):
            detail = json.loads(
                (FIXTURE / "snapshot/tenders" / str(fid) / "tenderned.json").read_text()
            )
            listing = json.loads(
                (FIXTURE / "snapshot/tenders" / str(fid) / "documents.json").read_text()
            )
            deadline, has_time = parse_deadline(detail.get("sluitingsDatum"))
            tid = seed.add_tender(
                conn,
                f"UI-{fid}",
                status=STATUS[fid],
                title=detail["aanbestedingNaam"],
                buyer_name=detail["opdrachtgeverNaam"],
                deadline_at=deadline,
                deadline_has_time=has_time,
                documents_access=listing["documents_access"],
            )
            ids[fid] = tid
            versions = [(1, seed.memo_content(fid))]
            if fid == 1002:  # the fixture has memo.json (v1) and memo_v2.json (current)
                versions = [(1, seed.memo_content(fid)), (2, _v2(fid))]
            for number, content in versions:
                current = number == versions[-1][0]
                fit = content.get("fit", {})
                citations = content.get("citations", [])
                mid = seed.add_memo(
                    conn,
                    tid,
                    version=number,
                    is_current=current,
                    content=content,
                    recommendation=content["recommendation"],
                )
                conn.execute(
                    sa.text(
                        "UPDATE memos SET fit_score = :s, fit_score_min = :lo, "
                        "fit_score_max = :hi, citations_total = :n, citations_verified = :v "
                        "WHERE id = :m"
                    ),
                    {
                        "s": fit.get("total"),
                        "lo": int(fit.get("provisional_min", 0)),
                        "hi": int(fit.get("provisional_max", 0)),
                        "n": len(citations),
                        "v": sum(1 for c in citations if c.get("verified") is True),
                        "m": mid,
                    },
                )
    return ids
