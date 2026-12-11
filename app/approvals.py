"""Approval write path (plan U2, UI2). One locked append per decision; nothing here calls a CRM.

The only writer of ``data/approvals.jsonl``. After an approved line is on disk, the caller of
``decide`` gets the record and ``decide`` writes the CRM dry run (never a network call).
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from app.crm_dry_run import DryRunRefused, build_payload, write_crm_dry_run
from app.paths import Paths
from app.store import ApprovalRecord, FileStore

COMMENT_MAX = 1_000
USER_MAX = 100

Code = Literal[
    "unknown_memo",
    "stale_memo",
    "cancelled",
    "reanalysis_pending",
    "already_decided",
    "tender_approved",
    "closed",
    "comment_required",
    "bad_user",
    "comment_too_long",
]


class DecisionRefused(Exception):
    def __init__(self, code: Code, existing: ApprovalRecord | None = None) -> None:
        super().__init__(code)
        self.code: Code = code
        self.existing = existing


class DryRunNotWritten(Exception):
    """The decision is on disk (``record``) but its CRM dry run could not be written."""

    def __init__(self, record: ApprovalRecord, reason: str) -> None:
        super().__init__(reason)
        self.record = record
        self.reason = reason


def comment_required(decision: str, recommendation: str) -> bool:
    return decision == "rejected" or (decision == "approved" and recommendation == "no_bid")


def _clean(text: str) -> str:
    return "".join(ch for ch in text if ch == "\n" or ch.isprintable())


def _line(record: ApprovalRecord) -> str:
    data = asdict(record)
    data["decided_at"] = record.decided_at.isoformat()
    return json.dumps({"schema": "approval.v1", **data}, ensure_ascii=False, sort_keys=False)


def append_decision(paths: Paths, record: ApprovalRecord) -> None:
    """Append one line under an exclusive lock and fsync."""
    paths.APPROVALS.parent.mkdir(parents=True, exist_ok=True)
    with paths.APPROVALS.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.write(_line(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def decide(
    store: FileStore,
    paths: Paths,
    tender_id: int,
    version: int,
    decision: Literal["approved", "rejected"],
    *,
    user: str,
    comment: str | None,
    now: datetime,
) -> ApprovalRecord:
    if not isinstance(store, FileStore):
        raise NotImplementedError("decisions in database mode are built in step UD3")
    name = _clean(user).strip()
    if not name or len(name) > USER_MAX:
        raise DecisionRefused("bad_user")
    text = _clean(comment).strip() if comment is not None else ""
    if len(text) > COMMENT_MAX:
        raise DecisionRefused("comment_too_long")

    paths.APPROVALS.parent.mkdir(parents=True, exist_ok=True)
    with paths.APPROVALS.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            memo = store.memo(tender_id, version)
            if memo is None:
                raise DecisionRefused("unknown_memo")
            recommendation = str(memo.content.get("recommendation", ""))
            if comment_required(decision, recommendation) and not text:
                raise DecisionRefused("comment_required")
            if not memo.is_current:
                raise DecisionRefused("stale_memo")
            if memo.is_cancelled:
                raise DecisionRefused("cancelled")
            if memo.tender_status != "memo_ready":
                raise DecisionRefused("reanalysis_pending")
            existing = store.approvals_for_tender(tender_id)
            same = next((a for a in existing if a.memo_sha256 == memo.memo_sha256), None)
            if same is not None:
                raise DecisionRefused("already_decided", same)
            if any(a.decision == "approved" for a in existing):
                raise DecisionRefused("tender_approved")
            if decision == "approved" and memo.deadline_at is not None and memo.deadline_at <= now:
                raise DecisionRefused("closed")
            make_dry_run = decision == "approved" and recommendation != "no_bid"
            record = ApprovalRecord(
                tender_id=tender_id,
                memo_version=version,
                memo_sha256=memo.memo_sha256,
                decision=decision,
                decided_by=name,
                comment=text or None,
                decided_at=now,
                recommendation=recommendation,
                crm_status="pending" if make_dry_run else "not_applicable",
            )
            handle.write(_line(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)

    if make_dry_run:
        tender = store.tender_display(tender_id)
        if tender is None:
            raise DryRunNotWritten(record, "tender display unavailable")
        try:
            write_crm_dry_run(paths, tender_id, build_payload(memo, tender, record))
        except (OSError, DryRunRefused) as exc:
            raise DryRunNotWritten(record, type(exc).__name__) from exc
    return record
