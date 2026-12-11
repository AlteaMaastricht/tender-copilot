"""Generate three fully synthetic tender records for the public portfolio preview.

The real snapshot under data/ is excluded from Docker builds. This script creates
only fictional buyer names, invented tender text and invented source-page excerpts.
No contact files are generated.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path("data")

SAMPLES: tuple[dict[str, Any], ...] = (
    {
        "id": 1001,
        "title": "Digital case-management platform",
        "buyer": "Gemeente Voorbeeldstad",
        "deadline": "2027-01-29T14:00:00+01:00",
        "fit_min": 48,
        "fit_max": 62,
        "summary": (
            "Illustrative procurement for a digital case-management platform. "
            "The scope appears relevant to Datalink B.V., but the mandatory "
            "declaration and delivery approach need human confirmation."
        ),
        "quote_1": "Bidders must include a signed declaration with their submission.",
        "quote_2": (
            "The selected supplier must provide a mobilisation plan with "
            "milestones and service levels."
        ),
        "recommendation": "needs_review",
        "confidence": "medium",
    },
    {
        "id": 1002,
        "title": "Data integration and reporting services",
        "buyer": "Provincie Voorbeeld",
        "deadline": "2027-02-05T12:00:00+01:00",
        "fit_min": 54,
        "fit_max": 68,
        "summary": (
            "Illustrative procurement for data integration and reporting. "
            "The stated scope overlaps with the consultancy's data capabilities; "
            "the bid manager should confirm the formal submission requirements."
        ),
        "quote_1": "The tender submission must contain a signed declaration.",
        "quote_2": (
            "The supplier must document the proposed data handover and "
            "service-continuity arrangements."
        ),
        "recommendation": "bid_conditional",
        "confidence": "medium",
    },
    {
        "id": 1003,
        "title": "Managed cloud support service",
        "buyer": "Publieke Dienst Demo",
        "deadline": "2027-02-19T10:00:00+01:00",
        "fit_min": 35,
        "fit_max": 51,
        "summary": (
            "Illustrative procurement for managed cloud support. The apparent "
            "fit is uncertain because the service-level and mobilisation "
            "commitments need a closer human review."
        ),
        "quote_1": "A signed declaration must accompany the tender response.",
        "quote_2": (
            "The supplier must describe its service coverage, escalation "
            "process and mobilisation timetable."
        ),
        "recommendation": "needs_review",
        "confidence": "low",
    },
)


def citation(page: int, quote: str) -> dict[str, Any]:
    return {
        "document_id": 1,
        "page": page,
        "quote": quote,
        "verified": True,
    }


def memo_for(sample: dict[str, Any]) -> dict[str, Any]:
    cite_1 = citation(1, sample["quote_1"])
    cite_2 = citation(2, sample["quote_2"])
    dimensions = [
        ("scope_match", 20, "copilot"),
        ("win_probability", 15, "human"),
        ("references", 15, "copilot"),
        ("commercial", 15, "human"),
        ("capacity_timing", 10, "copilot"),
        ("contract_risk", 10, "copilot"),
        ("strategic_value", 15, "human"),
    ]
    tender_id = sample["id"]
    recommendation = sample["recommendation"]
    reason = (
        "The apparent scope fit needs a human review of mandatory and delivery requirements."
        if recommendation == "needs_review"
        else "The scope appears relevant, subject to confirmation of delivery commitments."
    )
    return {
        "tender_id": tender_id,
        "language": "en",
        "tender": {
            "buyer_name": sample["buyer"],
            "title": sample["title"],
            "tenderned_id": f"DEMO-{tender_id}",
            "tenderned_url": None,
            "main_nature": "services",
            "procedure_type": "open",
            "eu_procedure": True,
            "cpv_codes": ["72000000"],
            "documents_access": "tenderned",
            "published_at": None,
        },
        "summary": sample["summary"],
        "lots": [],
        "target_lots": [],
        "framework": None,
        "deadlines": {
            "submission_deadline": sample["deadline"],
            "questions_deadline": None,
        },
        "fit": {
            "dimensions": [
                {"name": name, "weight_pct": weight, "scored_by": scorer, "score": None}
                for name, weight, scorer in dimensions
            ],
            "total": None,
            "provisional_min": sample["fit_min"],
            "provisional_max": sample["fit_max"],
        },
        "knockout_table": [
            {
                "requirement_id": "KO-01",
                "requirement": "Submit the signed declaration with the tender.",
                "kind": "formal",
                "proof": None,
                "proof_when": None,
                "basis": "formal",
                "status": "action_required",
                "evidence": [],
                "gap": None,
                "mitigation": "none",
                "tender_citation": cite_1,
            }
        ],
        "award_basis": None,
        "price_quality_tradeoff": None,
        "award_table": [],
        "risks": [
            {
                "risk_id": "R-01",
                "text": "The mobilisation and service-continuity commitments need review.",
                "category": "capacity",
                "likelihood": "medium",
                "impact": "medium",
                "mitigation": "ask_in_qa",
                "citation": cite_2,
            }
        ],
        "questions_for_qa": [],
        "recommendation": recommendation,
        "recommendation_reason": reason,
        "recommendation_reason_codes": ["awaiting_human_scores"],
        "reasons": ["The fit score is provisional and human criteria are incomplete."],
        "conditions": ["Confirm the mandatory declaration and delivery capacity."],
        "confidence": sample["confidence"],
        "reflects_qa_document_ids": [],
        "documents_reviewed": [
            {
                "document_id": 1,
                "tag": "REQUIREMENTS",
                "filename": "Tender requirements (illustrative).pdf",
                "doc_type": "guideline",
                "published_at": None,
                "page_kind": "page",
            }
        ],
        "citations": [cite_1, cite_2],
        "limitations": [
            "Synthetic tender and source-document content created for this public demo."
        ],
    }


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    for sample in SAMPLES:
        tender_id = sample["id"]
        memo_dir = ROOT / "eval_memos" / str(tender_id)
        snapshot_dir = ROOT / "snapshot" / "tenders" / str(tender_id)
        doc_key = f"demo-{tender_id}"

        write_json(memo_dir / "memo.json", memo_for(sample))
        write_json(
            memo_dir / "run.json",
            {
                "tender_id": tender_id,
                "snapshot_version": "synthetic-demo-v1",
                "stages_completed": ["filter", "memo"],
                "stage2_model": "synthetic-demo-fixture",
            },
        )
        (memo_dir / "memo.md").write_text(
            f"# {sample['title']}\n\nSynthetic portfolio-demo memo.\n",
            encoding="utf-8",
        )
        write_json(
            snapshot_dir / "tenderned.json",
            {
                "publicatieId": f"DEMO-{tender_id}",
                "aanbestedingNaam": sample["title"],
                "opdrachtgeverNaam": sample["buyer"],
                "sluitingsDatum": sample["deadline"],
            },
        )
        write_json(
            snapshot_dir / "documents.json",
            {
                "documents_access": "tenderned",
                "documents": [
                    {
                        "document_id": 1,
                        "doc_key": doc_key,
                        "filename": "Tender requirements (illustrative).pdf",
                        "doc_type": "guideline",
                        "is_current": True,
                        "published_at": None,
                        "extraction_status": "ok",
                        "page_kind": "page",
                        "language": "en",
                    }
                ],
            },
        )
        pages_dir = snapshot_dir / "pages"
        pages_dir.mkdir(parents=True, exist_ok=True)
        page_1 = (
            sample["quote_1"]
            + " This is an illustrative extract for the Tender Copilot portfolio demo."
        )
        page_2 = (
            sample["quote_2"]
            + " This is an illustrative extract for the Tender Copilot portfolio demo."
        )
        (pages_dir / f"{doc_key}.jsonl").write_text(
            json.dumps({"page_no": 1, "text": page_1}, ensure_ascii=False)
            + "\n"
            + json.dumps({"page_no": 2, "text": page_2}, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )

    (ROOT / "crm_dry_run").mkdir(parents=True, exist_ok=True)
    (ROOT / "llm_calls").mkdir(parents=True, exist_ok=True)
    print("Created three synthetic Tender Copilot demo tenders.")


if __name__ == "__main__":
    main()
