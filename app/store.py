"""Read-only file store over ``data/eval_memos/`` and ``data/snapshot/`` (plan U1).

No database, no cache: every call opens the files it needs. Writes belong to other modules.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, ValidationError

from app.paths import Paths
from evals.snapshot import SnapshotDocument
from ingest.parsing import AMSTERDAM
from ingest.tenderned import effective_sluitingsdatum
from pipeline.citations import PageText
from pipeline.inputs import documents_missing

log = logging.getLogger(__name__)

_VERSION_FILE = re.compile(r"^memo_v(\d+)\.json$")


class DatabaseUnreachable(Exception):
    """The database could not be reached or answered with a connection error (no URL inside)."""


@dataclass(frozen=True, slots=True)
class InboxRow:
    tender_id: int
    memo_version: int
    memo_sha256: str
    memo_created_at: datetime
    title: str
    buyer_name: str
    status: str  # "memo_ready" | "reanalysis_pending"
    is_cancelled: bool
    deadline_at: datetime | None
    deadline_has_time: bool
    documents_access: str
    recommendation: str
    fit_score: int | None
    fit_score_min: int
    fit_score_max: int
    confidence: str
    citations_total: int
    citations_verified: int
    memo_decision: str | None
    tender_approved: bool


@dataclass(frozen=True, slots=True)
class MemoRecord:
    tender_id: int
    version: int
    is_current: bool
    created_at: datetime
    memo_sha256: str
    content: Mapping[str, Any]
    rendered_md: str
    prompt_version: str
    model: str
    tender_status: str
    is_cancelled: bool
    deadline_at: datetime | None
    deadline_has_time: bool
    tenderned_id: str | None
    documents_url: str | None
    documents_access: str


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    tender_id: int
    memo_version: int
    memo_sha256: str
    decision: Literal["approved", "rejected"]
    decided_by: str
    comment: str | None
    decided_at: datetime
    recommendation: str
    crm_status: Literal["pending", "not_applicable", "created", "failed"]


@dataclass(frozen=True, slots=True)
class VersionRow:
    version: int
    created_at: datetime
    recommendation: str
    fit_score_min: int
    fit_score_max: int
    memo_sha256: str
    decision: str | None


@dataclass(frozen=True, slots=True)
class TenderDisplay:
    tender_id: int
    title: str
    buyer_name: str
    tenderned_url: str | None
    documents_url: str | None
    documents_access: str
    deadline_at: datetime | None
    deadline_has_time: bool


class _ApprovalLine(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    schema_: Literal["approval.v1"]
    tender_id: int
    memo_version: int
    memo_sha256: str
    decision: Literal["approved", "rejected"]
    decided_by: str
    comment: str | None
    decided_at: str
    recommendation: str
    crm_status: Literal["pending", "not_applicable"]


class LazyDocs:
    """A ``DocsView`` that reads the pages of one document only, when asked."""

    def __init__(self, tender_id: int, folder: Path) -> None:
        self.tender_id = tender_id
        self._folder = folder
        listing = _read_json(folder / "documents.json") or {}
        self.documents_access: str = str(listing.get("documents_access", "none"))
        self._rows: list[dict[str, Any]] = list(listing.get("documents", []))

    @property
    def documents(self) -> tuple[SnapshotDocument, ...]:
        """Every document with its pages (reads all page files; the UI avoids this)."""
        return tuple(self._document(row, self.pages(int(row["document_id"]))) for row in self._rows)

    def _document(self, row: Mapping[str, Any], pages: tuple[PageText, ...]) -> SnapshotDocument:
        return SnapshotDocument(
            document_id=int(row["document_id"]),
            doc_key=str(row["doc_key"]),
            filename=str(row["filename"]),
            doc_type=str(row["doc_type"]),
            is_current=bool(row["is_current"]),
            published_at=row.get("published_at"),
            extraction_status=str(row["extraction_status"]),
            page_kind=row.get("page_kind"),
            language=row.get("language"),
            pages=pages,
        )

    def pages(self, document_id: int) -> tuple[PageText, ...]:
        """Pages of one document; opens exactly one ``pages/<doc_key>.jsonl`` file."""
        row = next((r for r in self._rows if int(r["document_id"]) == document_id), None)
        if row is None:
            return ()
        path = self._folder / "pages" / f"{row['doc_key']}.jsonl"
        if not path.is_file():
            return ()
        out: list[PageText] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                out.append(PageText(document_id, int(item["page_no"]), str(item["text"])))
        return tuple(out)

    @property
    def readable(self) -> bool:
        return not documents_missing(self)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def parse_deadline(raw: str | None) -> tuple[datetime | None, bool]:
    """Parse ``sluitingsDatum`` as Amsterdam time; a bare date becomes 23:59 without a time."""
    if not raw:
        return None, False
    text = raw.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None, False
    date_only = len(text) <= 10
    if date_only:
        parsed = parsed.replace(hour=23, minute=59)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=AMSTERDAM)
    else:
        parsed = parsed.astimezone(AMSTERDAM)
    has_time = not date_only and (parsed.hour, parsed.minute, parsed.second) != (0, 0, 0)
    return parsed, has_time


class PagesView(Protocol):
    """What the memo view needs from ``docs()``: the pages of one document."""

    def pages(self, document_id: int) -> Sequence[PageText]: ...


@runtime_checkable
class UiStore(Protocol):
    """The read side the pages use; ``FileStore`` and the database store both satisfy it."""

    def inbox(self) -> list[InboxRow]: ...

    def memo(self, tender_id: int, version: int | None = None) -> MemoRecord | None: ...

    def current_version(self, tender_id: int) -> int | None: ...

    def versions(self, tender_id: int) -> list[VersionRow]: ...

    def tender_display(self, tender_id: int) -> TenderDisplay | None: ...

    def docs(self, tender_id: int) -> PagesView: ...

    def approvals_for_tender(self, tender_id: int) -> list[ApprovalRecord]: ...


class FileStore:
    """Reads memos, runs and the snapshot. Never caches, never writes."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._warned: set[tuple[str, int]] = set()

    # -- file layout -----------------------------------------------------------------------

    def _folder(self, tender_id: int) -> Path:
        return self._paths.EVAL_MEMOS / str(tender_id)

    def _snapshot_folder(self, tender_id: int) -> Path:
        return self._paths.SNAPSHOT / "tenders" / str(tender_id)

    def _memo_files(self, tender_id: int) -> dict[int, Path]:
        """Version number to file. ``memo.json`` is version 1 (the base version)."""
        folder = self._folder(tender_id)
        files: dict[int, Path] = {}
        if (folder / "memo.json").is_file():
            files[1] = folder / "memo.json"
        if folder.is_dir():
            for path in folder.iterdir():
                match = _VERSION_FILE.match(path.name)
                if match and path.is_file():
                    files[int(match.group(1))] = path
        return files

    def current_version(self, tender_id: int) -> int | None:
        files = self._memo_files(tender_id)
        if not files:
            return None
        pointer = _read_json(self._folder(tender_id) / "memo_current.json")
        version = pointer.get("version") if isinstance(pointer, dict) else None
        if isinstance(version, int) and version in files:
            return version
        return max(files)

    # -- tender level ----------------------------------------------------------------------

    def _tenderned(self, tender_id: int) -> tuple[Mapping[str, Any], Mapping[str, Any] | None]:
        folder = self._snapshot_folder(tender_id)
        detail = _read_json(folder / "tenderned.json")
        rectification = _read_json(folder / "tenderned_rectification.json")
        return (
            detail if isinstance(detail, dict) else {},
            rectification if isinstance(rectification, dict) else None,
        )

    def tender_display(self, tender_id: int) -> TenderDisplay | None:
        detail, rectification = self._tenderned(tender_id)
        memo_path = self._memo_files(tender_id).get(self.current_version(tender_id) or 0)
        memo = _read_json(memo_path) if memo_path else None
        tender = memo.get("tender", {}) if isinstance(memo, dict) else {}
        if not detail and not tender:
            return None
        deadline, has_time = parse_deadline(effective_sluitingsdatum(detail, rectification))
        listing = _read_json(self._snapshot_folder(tender_id) / "documents.json") or {}
        return TenderDisplay(
            tender_id=tender_id,
            title=str(detail.get("aanbestedingNaam") or tender.get("title") or ""),
            buyer_name=str(detail.get("opdrachtgeverNaam") or tender.get("buyer_name") or ""),
            tenderned_url=tender.get("tenderned_url") or detail.get("urlDigitaalSysteem"),
            documents_url=tender.get("documents_url"),
            documents_access=str(listing.get("documents_access", "none")),
            deadline_at=deadline,
            deadline_has_time=has_time,
        )

    def docs(self, tender_id: int) -> LazyDocs:
        return LazyDocs(tender_id, self._snapshot_folder(tender_id))

    # -- approvals -------------------------------------------------------------------------

    def approvals_for_tender(self, tender_id: int) -> list[ApprovalRecord]:
        path = self._paths.APPROVALS
        if not path.is_file():
            return []
        out: list[ApprovalRecord] = []
        with path.open("r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    raw = json.loads(line)
                    if not isinstance(raw, dict) or raw.get("tender_id") != tender_id:
                        continue
                    raw["schema_"] = raw.pop("schema", None)
                    item = _ApprovalLine.model_validate(raw)
                    decided_at = datetime.fromisoformat(item.decided_at)
                except (ValueError, ValidationError):
                    key = (str(path), number)
                    if key not in self._warned:
                        self._warned.add(key)
                        log.warning("approvals line %d is malformed and was skipped", number)
                    continue
                out.append(
                    ApprovalRecord(
                        tender_id=item.tender_id,
                        memo_version=item.memo_version,
                        memo_sha256=item.memo_sha256,
                        decision=item.decision,
                        decided_by=item.decided_by,
                        comment=item.comment,
                        decided_at=decided_at,
                        recommendation=item.recommendation,
                        crm_status=item.crm_status,
                    )
                )
        return out

    # -- memos -----------------------------------------------------------------------------

    def _load(self, path: Path) -> tuple[dict[str, Any], str, datetime] | None:
        try:
            data = path.read_bytes()
            content = json.loads(data)
            created = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        except (OSError, ValueError):
            return None
        if not isinstance(content, dict):
            return None
        return content, hashlib.sha256(data).hexdigest(), created

    def memo(self, tender_id: int, version: int | None = None) -> MemoRecord | None:
        files = self._memo_files(tender_id)
        current = self.current_version(tender_id)
        wanted = current if version is None else version
        if wanted is None or wanted not in files:
            return None
        loaded = self._load(files[wanted])
        if loaded is None:
            return None
        content, sha, created = loaded
        run = _read_json(self._folder(tender_id) / "run.json")
        run = run if isinstance(run, dict) else {}
        detail, rectification = self._tenderned(tender_id)
        deadline, has_time = parse_deadline(effective_sluitingsdatum(detail, rectification))
        tender = content.get("tender", {}) if isinstance(content.get("tender"), dict) else {}
        listing = _read_json(self._snapshot_folder(tender_id) / "documents.json") or {}
        md_path = self._folder(tender_id) / ("memo.md" if wanted == 1 else f"memo_v{wanted}.md")
        try:
            rendered = md_path.read_text(encoding="utf-8")
        except OSError:
            rendered = ""
        return MemoRecord(
            tender_id=tender_id,
            version=wanted,
            is_current=wanted == current,
            created_at=created,
            memo_sha256=sha,
            content=content,
            rendered_md=rendered,
            prompt_version=str(content.get("prompt_version") or run.get("prompt_version") or ""),
            model=str(content.get("model") or run.get("stage2_model") or ""),
            tender_status=_status(run),
            is_cancelled=bool(run.get("cancelled", False)),
            deadline_at=deadline,
            deadline_has_time=has_time,
            tenderned_id=tender.get("tenderned_id"),
            documents_url=tender.get("documents_url"),
            documents_access=str(
                listing.get("documents_access") or tender.get("documents_access") or "none"
            ),
        )

    def versions(self, tender_id: int) -> list[VersionRow]:
        approvals = self.approvals_for_tender(tender_id)
        rows: list[VersionRow] = []
        for number, path in self._memo_files(tender_id).items():
            loaded = self._load(path)
            if loaded is None:
                continue
            content, sha, created = loaded
            fit = content.get("fit") if isinstance(content.get("fit"), dict) else {}
            rows.append(
                VersionRow(
                    version=number,
                    created_at=created,
                    recommendation=str(content.get("recommendation", "")),
                    fit_score_min=int(fit.get("provisional_min", 0)),
                    fit_score_max=int(fit.get("provisional_max", 0)),
                    memo_sha256=sha,
                    decision=_decision_for(approvals, sha),
                )
            )
        return sorted(rows, key=lambda r: (r.version, r.memo_sha256), reverse=True)

    # -- inbox -----------------------------------------------------------------------------

    def inbox(self) -> list[InboxRow]:
        root = self._paths.EVAL_MEMOS
        if not root.is_dir():
            return []
        rows: list[InboxRow] = []
        for folder in sorted(root.iterdir(), key=lambda p: p.name):
            if not (folder.is_dir() and folder.name.isdigit()):
                continue
            row = self._inbox_row(int(folder.name))
            if row is not None:
                rows.append(row)
        return sorted(rows, key=lambda r: r.tender_id)

    def _inbox_row(self, tender_id: int) -> InboxRow | None:
        files = self._memo_files(tender_id)
        current = self.current_version(tender_id)
        if current is None:
            return None
        loaded = self._load(files[current])
        if loaded is None:
            return None
        content, sha, created = loaded
        run = _read_json(self._folder(tender_id) / "run.json")
        run = run if isinstance(run, dict) else {}
        detail, rectification = self._tenderned(tender_id)
        tender = content.get("tender", {}) if isinstance(content.get("tender"), dict) else {}
        deadline, has_time = parse_deadline(effective_sluitingsdatum(detail, rectification))
        listing = _read_json(self._snapshot_folder(tender_id) / "documents.json") or {}
        fit = content.get("fit") if isinstance(content.get("fit"), dict) else {}
        citations = content.get("citations") if isinstance(content.get("citations"), list) else []
        approvals = self.approvals_for_tender(tender_id)
        return InboxRow(
            tender_id=tender_id,
            memo_version=current,
            memo_sha256=sha,
            memo_created_at=created,
            title=str(detail.get("aanbestedingNaam") or tender.get("title") or ""),
            buyer_name=str(detail.get("opdrachtgeverNaam") or tender.get("buyer_name") or ""),
            status=_status(run),
            is_cancelled=bool(run.get("cancelled", False)),
            deadline_at=deadline,
            deadline_has_time=has_time,
            documents_access=str(
                listing.get("documents_access") or tender.get("documents_access") or "none"
            ),
            recommendation=str(content.get("recommendation", "")),
            fit_score=fit.get("total"),
            fit_score_min=int(fit.get("provisional_min", 0)),
            fit_score_max=int(fit.get("provisional_max", 0)),
            confidence=str(content.get("confidence", "")),
            citations_total=len(citations),
            citations_verified=sum(1 for c in citations if c.get("verified") is True),
            memo_decision=_decision_for(approvals, sha),
            tender_approved=any(a.decision == "approved" for a in approvals),
        )


def _status(run: Mapping[str, Any]) -> str:
    return "memo_ready" if "memo" in (run.get("stages_completed") or []) else "reanalysis_pending"


def _decision_for(approvals: list[ApprovalRecord], sha: str) -> str | None:
    matching = [a for a in approvals if a.memo_sha256 == sha]
    return matching[-1].decision if matching else None
