"""Approval write path (plan U2, UI2). One locked append per decision; nothing here calls a CRM.

The only writer of ``data/approvals.jsonl``. After an approved line is on disk, the caller of
``decide`` gets the record and ``decide`` writes the CRM dry run (never a network call).

In database mode ``decide`` returns the new approval row id so the caller (the memo page) can
call ``sync_approval`` directly (C5, CR7: the approval row is always saved before any CRM call).
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Literal

from app.crm_dry_run import DryRunRefused, build_payload, write_crm_dry_run
from app.paths import Paths
from app.store import ApprovalRecord, FileStore, MemoRecord, UiStore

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


def build_decision(
    memo: MemoRecord | None,
    existing: Sequence[ApprovalRecord],
    decision: Literal["approved", "rejected"],
    *,
    version: int,
    name: str,
    text: str,
    now: datetime,
) -> tuple[ApprovalRecord, bool]:
    """The refusal rules, pure. Returns the record and whether a CRM dry run follows."""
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
    same = next((a for a in existing if a.memo_sha256 == memo.memo_sha256), None)
    if same is not None:
        raise DecisionRefused("already_decided", same)
    if any(a.decision == "approved" for a in existing):
        raise DecisionRefused("tender_approved")
    if decision == "approved" and memo.deadline_at is not None and memo.deadline_at <= now:
        raise DecisionRefused("closed")
    make_dry_run = decision == "approved" and recommendation != "no_bid"
    record = ApprovalRecord(
        tender_id=memo.tender_id,
        memo_version=version,
        memo_sha256=memo.memo_sha256,
        decision=decision,
        decided_by=name,
        comment=text or None,
        decided_at=now,
        recommendation=recommendation,
        crm_status="pending" if make_dry_run else "not_applicable",
    )
    return record, make_dry_run


def decide(
    store: UiStore,
    paths: Paths,
    tender_id: int,
    version: int,
    decision: Literal["approved", "rejected"],
    *,
    user: str,
    comment: str | None,
    now: datetime,
) -> tuple[ApprovalRecord, int | None]:
    """Record a decision and write the CRM dry run when applicable.

    Returns ``(record, approval_id)`` where ``approval_id`` is the database primary
    key of the new row in database mode (``None`` for file mode).  The caller (the
    memo page) uses ``approval_id`` to call ``sync_approval`` (C5, CR7: the approval
    row is always saved before any CRM call, even when HubSpot is unreachable).
    """
    name = _clean(user).strip()
    if not name or len(name) > USER_MAX:
        raise DecisionRefused("bad_user")
    text = _clean(comment).strip() if comment is not None else ""
    if len(text) > COMMENT_MAX:
        raise DecisionRefused("comment_too_long")

    def build(
        memo: MemoRecord | None, existing: Sequence[ApprovalRecord]
    ) -> tuple[ApprovalRecord, bool]:
        return build_decision(
            memo, existing, decision, version=version, name=name, text=text, now=now
        )

    if isinstance(store, FileStore):
        paths.APPROVALS.parent.mkdir(parents=True, exist_ok=True)
        with paths.APPROVALS.open("a", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                memo = store.memo(tender_id, version)
                record, make_dry_run = build(memo, store.approvals_for_tender(tender_id))
                handle.write(_line(record) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        subdir = None
        db_approval_id: int | None = None
    else:
        record, make_dry_run = store.record_decision(tender_id, version, build)  # type: ignore[attr-defined]
        memo = store.memo(tender_id, version) if make_dry_run else None
        subdir = "db"

        # Retrieve the just-inserted approval row's id via the store (no direct SQL here).
        db_approval_id = _last_approval_id(store, tender_id)

    if make_dry_run:
        tender = store.tender_display(tender_id)
        if tender is None or memo is None:
            raise DryRunNotWritten(record, "tender display unavailable")
        try:
            write_crm_dry_run(
                paths,
                tender_id,
                build_payload(memo, tender, record),
                store=store,
                subdir=subdir,
            )
        except (OSError, DryRunRefused) as exc:
            raise DryRunNotWritten(record, type(exc).__name__) from exc
    return record, db_approval_id


def _last_approval_id(store: UiStore, tender_id: int) -> int | None:
    """Return the database id of the most recently inserted approval row for the tender.

    Delegates to ``store.last_approval_id`` when available (``DbStore`` exposes it).
    Returns ``None`` when the lookup fails so that the caller can skip the CRM sync
    but still keep the saved approval row.
    """
    if hasattr(store, "last_approval_id"):
        try:
            return store.last_approval_id(tender_id)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return None
    return None
