"""Human scores and re-scoring (plan U4, UI4).

Writes three files per tender under ``data/eval_memos/<id>/``: ``human_scores.json``,
``memo_v<N>.json`` (with its ``.md``) and ``memo_current.json``. Every write is atomic (a ``.tmp``
file, then ``os.replace``). Scores and rationales are never sent to a model: ``rescore`` only
passes the redacted memo blocks to the reason call.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from app.memo_view import build_redactor, load_memo
from app.paths import Paths
from app.services import Services
from app.store import FileStore, MemoRecord
from llm.client import CallContext
from pipeline.env import StepEnv
from pipeline.memo_build import MemoResult, rescore
from pipeline.memo_input import HumanScores, memo_inputs_from_files
from pipeline.memo_render import render_markdown
from pipeline.schemas import Memo

RATIONALE_MAX = 400
DIMENSIONS = ("win_probability", "commercial", "strategic_value")
SCHEMA = "human_scores.v1"


class RescoreRefused(Exception):
    def __init__(
        self, code: Literal["locked", "reanalysis_pending", "inputs_changed", "database_mode"]
    ) -> None:
        super().__init__(code)
        self.code = code


class ScoresInvalid(ValueError):
    """The scores or rationales are out of range. The message holds no tender text."""


class HumanScoresOnDisk(BaseModel):
    model_config = ConfigDict(extra="ignore")

    schema_: str
    tender_id: int
    win_probability: int | None
    commercial: int | None
    strategic_value: int | None
    rationale: dict[str, str]
    updated_by: str
    updated_at: datetime

    def scores(self) -> HumanScores:
        return HumanScores(
            win_probability=self.win_probability,
            commercial=self.commercial,
            strategic_value=self.strategic_value,
            rationale=dict(self.rationale),
        )


# -- file helpers -------------------------------------------------------------------------


def _folder(paths: Paths, tender_id: int) -> Path:
    return paths.EVAL_MEMOS / str(tender_id)


def _atomic_write(path: Path, data: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    os.replace(tmp, path)


def _file_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _input_shas(paths: Paths, tender_id: int) -> dict[str, str | None]:
    folder = _folder(paths, tender_id)
    return {
        "extraction_sha256": _file_sha(folder / "extraction.json"),
        "matching_sha256": _file_sha(folder / "matching.json"),
    }


def _memo_path(paths: Paths, tender_id: int, version: int) -> Path:
    name = "memo.json" if version == 1 else f"memo_v{version}.json"
    return _folder(paths, tender_id) / name


def _pointer(paths: Paths, tender_id: int) -> dict[str, Any]:
    try:
        value = json.loads((_folder(paths, tender_id) / "memo_current.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


# -- rules --------------------------------------------------------------------------------


def editable(record: MemoRecord, tender_approved: bool, decided: bool) -> bool:
    """UI4: ``memo_ready``, not cancelled, current, no decision on it, no approved memo."""
    return (
        record.tender_status == "memo_ready"
        and not record.is_cancelled
        and record.is_current
        and not decided
        and not tender_approved
    )


def result_from_record(record: MemoRecord, memo: Memo) -> MemoResult:
    return MemoResult(
        memo=memo,
        prompt_version=record.prompt_version,
        model=record.model,
        fit_score=memo.fit.total,
        fit_score_min=memo.fit.provisional_min,
        fit_score_max=memo.fit.provisional_max,
        citations_total=len(memo.citations),
        citations_verified=sum(1 for c in memo.citations if c.verified is True),
    )


def _validate(scores: HumanScores) -> None:
    for name in DIMENSIONS:
        value = getattr(scores, name)
        if value is not None and (not isinstance(value, int) or not 1 <= value <= 5):
            raise ScoresInvalid(f"{name} must be 1 to 5 or not scored")
    for name, text in scores.rationale.items():
        if name not in DIMENSIONS:
            raise ScoresInvalid(f"unknown rationale {name!r}")
        if len(text) > RATIONALE_MAX:
            raise ScoresInvalid(f"the rationale of {name} is over {RATIONALE_MAX} characters")


# -- scores file --------------------------------------------------------------------------


def read_human_scores(paths: Paths, tender_id: int) -> HumanScoresOnDisk | None:
    path = _folder(paths, tender_id) / "human_scores.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        raw["schema_"] = raw.pop("schema", None)
        item = HumanScoresOnDisk.model_validate(raw)
    except (OSError, ValueError, ValidationError):
        return None
    return item if item.schema_ == SCHEMA and item.tender_id == tender_id else None


def save_human_scores(
    paths: Paths, tender_id: int, scores: HumanScores, *, updated_by: str, now: datetime
) -> None:
    """Upsert by overwrite: one file per tender."""
    _validate(scores)
    value = {
        "schema": SCHEMA,
        "tender_id": tender_id,
        "win_probability": scores.win_probability,
        "commercial": scores.commercial,
        "strategic_value": scores.strategic_value,
        "rationale": {k: v for k, v in scores.rationale.items() if v},
        "updated_by": updated_by,
        "updated_at": now.isoformat(),
    }
    folder = _folder(paths, tender_id)
    folder.mkdir(parents=True, exist_ok=True)
    _atomic_write(folder / "human_scores.json", json.dumps(value, indent=2) + "\n")


def scores_pending(paths: Paths, store: FileStore, tender_id: int) -> bool:
    """True when ``human_scores.json`` is newer than the current memo-version file."""
    current = store.current_version(tender_id)
    scores = _folder(paths, tender_id) / "human_scores.json"
    if current is None or not scores.is_file():
        return False
    memo = _memo_path(paths, tender_id, current)
    try:
        return scores.stat().st_mtime > memo.stat().st_mtime
    except OSError:
        return False


# -- memo versions ------------------------------------------------------------------------


def save_memo_version(paths: Paths, tender_id: int, new_result: MemoResult) -> int:
    """Write ``memo_v<N>.json``, its Markdown and the current pointer. Returns N = current + 1."""
    current = FileStore(paths).current_version(tender_id) or 0
    number = max(current, 1) + 1
    folder = _folder(paths, tender_id)
    memo = new_result.memo
    body = json.loads(memo.model_dump_json())
    body["prompt_version"] = new_result.prompt_version  # the store reads these two keys
    body["model"] = new_result.model
    text = json.dumps(body, indent=2, ensure_ascii=False) + "\n"
    name = f"memo_v{number}.json"
    _atomic_write(folder / f"memo_v{number}.md", render_markdown(memo))
    _atomic_write(folder / name, text)
    pointer = {
        "version": number,
        "filename": name,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "inputs": _input_shas(paths, tender_id),
    }
    _atomic_write(folder / "memo_current.json", json.dumps(pointer, indent=2) + "\n")
    return number


def _inputs_changed(paths: Paths, tender_id: int, record: MemoRecord) -> bool:
    recorded = _pointer(paths, tender_id).get("inputs")
    if isinstance(recorded, dict) and _pointer(paths, tender_id).get("version") == record.version:
        return recorded != _input_shas(paths, tender_id)
    folder = _folder(paths, tender_id)
    try:
        memo_time = _memo_path(paths, tender_id, record.version).stat().st_mtime
    except OSError:
        return True
    for name in ("extraction.json", "matching.json"):
        try:
            if (folder / name).stat().st_mtime > memo_time:
                return True
        except OSError:
            continue
    return False


def save_and_rescore(services: Services, tender_id: int, scores: HumanScores) -> int:
    """Re-score the current memo with new human scores. Returns the new version number."""
    if services.mode == "db":
        raise RescoreRefused("database_mode")
    store, paths = services.store, services.paths
    if store is None or paths is None:
        raise RescoreRefused("reanalysis_pending")
    record = store.memo(tender_id)
    if record is None:
        raise RescoreRefused("reanalysis_pending")
    approvals = store.approvals_for_tender(tender_id)
    tender_approved = any(a.decision == "approved" for a in approvals)
    decided = any(a.memo_sha256 == record.memo_sha256 for a in approvals)
    if not editable(record, tender_approved, decided):
        locked = tender_approved or decided or record.is_cancelled or not record.is_current
        raise RescoreRefused("locked" if locked else "reanalysis_pending")
    memo = load_memo(record)
    if memo is None:
        raise RescoreRefused("reanalysis_pending")
    _validate(scores)
    if _inputs_changed(paths, tender_id, record):
        raise RescoreRefused("inputs_changed")
    inputs = memo_inputs_from_files(paths, tender_id, scores)
    env = StepEnv(
        gateway=services.gateway,  # type: ignore[arg-type]
        model=services.config.stage2_model,
        prompts=services.prompts,
        context=CallContext.new_run(tender_id=tender_id),
        redactor=build_redactor(paths, tender_id),
    )
    before = result_from_record(record, memo)
    if not before.prompt_version:  # a v1 memo that never recorded it: the refs this run uses
        names = (services.prompts["memo"].filename, services.prompts["memo_reason"].filename)
        before = replace(before, prompt_version="+".join(n[:-3] for n in names))
    result = rescore(before, inputs, scores, env=env)
    save_human_scores(paths, tender_id, scores, updated_by=services.user(), now=services.now())
    return save_memo_version(paths, tender_id, result)
