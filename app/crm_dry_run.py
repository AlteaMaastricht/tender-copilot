"""CRM dry run (plan U2): records what would be sent to HubSpot. No network, no contacts."""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.paths import Paths
from app.store import ApprovalRecord, FileStore, MemoRecord, TenderDisplay, UiStore


class DryRunRefused(Exception):
    """No approved record exists for this tender and memo."""


def _lot_value(content: Any) -> str | None:
    """Sum of ``estimated_value_eur`` over the target lots (all lots when none are named)."""
    lots = content.get("lots")
    if not isinstance(lots, list):
        return None
    targets = content.get("target_lots")
    wanted = [x for x in lots if isinstance(x, dict)]
    if isinstance(targets, list) and targets:
        wanted = [x for x in wanted if x.get("lot_identifier") in targets]
    values: list[Decimal] = []
    for lot in wanted:
        raw = lot.get("estimated_value_eur")
        if raw is None or isinstance(raw, bool):
            continue
        try:
            values.append(Decimal(str(raw)))
        except InvalidOperation:
            continue
    return str(sum(values, Decimal(0))) if values else None


def build_payload(record: MemoRecord, tender: TenderDisplay, approval: ApprovalRecord) -> dict:
    content = record.content
    fit = content.get("fit") if isinstance(content.get("fit"), dict) else {}
    value = _lot_value(content)
    return {
        "tender_id": tender.tender_id,
        "memo_version": approval.memo_version,
        "title": tender.title,
        "buyer_name": tender.buyer_name,
        "deadline_at": tender.deadline_at.isoformat() if tender.deadline_at else None,
        "estimated_value_eur": value,
        "fit_score": fit.get("total"),
        "fit_score_min": fit.get("provisional_min"),
        "fit_score_max": fit.get("provisional_max"),
        "recommendation": approval.recommendation,
        "tenderned_url": tender.tenderned_url,
        "memo_sha256": approval.memo_sha256,
        "decided_at": approval.decided_at.isoformat(),
        "decided_by": approval.decided_by,
        "comment": approval.comment,
    }


def write_crm_dry_run(
    paths: Paths,
    tender_id: int,
    payload: dict,
    *,
    store: UiStore | None = None,
    subdir: str | None = None,
) -> Path:
    """Write ``crm_dry_run/[<subdir>/]<tender_id>.json``; the same input gives the same bytes.

    The approved-record gate reads ``store`` (a ``FileStore`` over ``paths`` when omitted).
    Database mode passes its ``DbStore`` and ``subdir="db"``.
    """
    gate = store if store is not None else FileStore(paths)
    approved = [
        a
        for a in gate.approvals_for_tender(tender_id)
        if a.decision == "approved" and a.memo_sha256 == payload.get("memo_sha256")
    ]
    if not approved:
        raise DryRunRefused(f"no approved record for tender {tender_id}")
    folder = paths.CRM_DRY_RUN / subdir if subdir else paths.CRM_DRY_RUN
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{tender_id}.json"
    body = {
        "schema": "crm_dry_run.v1",
        "tender_id": tender_id,
        "memo_version": payload["memo_version"],
        "decided_at": payload["decided_at"],
        "deal": payload,
    }
    target.write_text(
        json.dumps(body, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return target
