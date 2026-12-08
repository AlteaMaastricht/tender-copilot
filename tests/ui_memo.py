"""Helpers that write a valid memo into a copied ui_data tree (U3 tests). No network."""

from __future__ import annotations

import json
from pathlib import Path

from app.paths import Paths

HOSTILE = "![x](https://evil.example/a.png)"
EMAIL = "k.kanariepiet@voorbeeld.example"
PAGE = f"Het contactpunt is Jan Kanariepiet, mail {EMAIL} voor vragen over het dataplatform."
QUOTE = "mail [EMAIL] voor vragen over het dataplatform"
HOSTILE_QUOTE = f"dataplatform voor vragen {HOSTILE}"


def cite(quote: str = QUOTE, verified: bool | None = True) -> dict:
    return {"document_id": 1, "page": 1, "quote": quote, "verified": verified}


def memo_dict(tender_id: int = 1001, *, recommendation: str = "needs_review", **over) -> dict:
    dims = [
        ("scope_match", 20, "copilot"),
        ("win_probability", 15, "human"),
        ("references", 15, "copilot"),
        ("commercial", 15, "human"),
        ("capacity_timing", 10, "copilot"),
        ("contract_risk", 10, "copilot"),
        ("strategic_value", 15, "human"),
    ]
    memo = {
        "tender_id": tender_id,
        "language": "en",
        "tender": {
            "buyer_name": "Buyer",
            "title": "Fixture tender one",
            "tenderned_id": str(tender_id),
            "tenderned_url": f"https://www.tenderned.nl/aankondigingen/overzicht/{tender_id}",
            "main_nature": "services",
            "procedure_type": "open",
            "eu_procedure": True,
            "cpv_codes": ["72000000"],
            "documents_access": "tenderned",
            "published_at": None,
        },
        "summary": f"A buyer wants a data platform. {HOSTILE}",
        "lots": [],
        "target_lots": [],
        "framework": None,
        "deadlines": {
            "submission_deadline": "2026-12-20T14:00:00+01:00",
            "questions_deadline": None,
        },
        "fit": {
            "dimensions": [
                {"name": n, "weight_pct": w, "scored_by": by, "score": None} for n, w, by in dims
            ],
            "total": None,
            "provisional_min": 20,
            "provisional_max": 50,
        },
        "knockout_table": [
            {
                "requirement_id": "KO-01",
                "requirement": "Sign the form",
                "kind": "formal",
                "proof": None,
                "proof_when": None,
                "basis": "formal",
                "status": "action_required",
                "evidence": [],
                "gap": None,
                "mitigation": "none",
                "tender_citation": cite(),
            }
        ],
        "award_basis": None,
        "price_quality_tradeoff": None,
        "award_table": [],
        "risks": [
            {
                "risk_id": "R-01",
                "text": f"Risk {HOSTILE}",
                "category": "other",
                "likelihood": "low",
                "impact": "low",
                "mitigation": "accept",
                "citation": cite(HOSTILE_QUOTE, False),
            }
        ],
        "questions_for_qa": [],
        "recommendation": recommendation,
        "recommendation_reason": "Awaiting human scores.",
        "recommendation_reason_codes": ["awaiting_human_scores"],
        "reasons": ["Awaiting human scores."],
        "conditions": [],
        "confidence": "medium",
        "reflects_qa_document_ids": [],
        "documents_reviewed": [
            {
                "document_id": 1,
                "tag": "LEIDRAAD",
                "filename": "Doc A",
                "doc_type": "guideline",
                "published_at": None,
                "page_kind": "page",
            }
        ],
        "citations": [cite(), cite(HOSTILE_QUOTE, False)],
        "limitations": ["citations_unverified"],
    }
    memo.update(over)
    return memo


def install(paths: Paths, tender_id: int = 1001, **kw) -> dict:
    """Overwrite the fixture memo and page text of one tender with a valid memo."""
    memo = memo_dict(tender_id, **kw)
    folder = paths.EVAL_MEMOS / str(tender_id)
    (folder / "memo.json").write_text(json.dumps(memo), encoding="utf-8")
    (folder / "memo.md").write_text("# Memo\nrendered", encoding="utf-8")
    pages = paths.SNAPSHOT / "tenders" / str(tender_id) / "pages" / "aaaaaaaaaaaa.jsonl"
    pages.write_text(json.dumps({"page_no": 1, "text": PAGE}) + "\n", encoding="utf-8")
    contacts = paths.SNAPSHOT / "tenders" / str(tender_id) / "contacts.json"
    contacts.write_text(json.dumps({"names": ["Jan Kanariepiet"]}), encoding="utf-8")
    return memo


def folder_of(paths: Paths, tender_id: int) -> Path:
    return paths.EVAL_MEMOS / str(tender_id)
