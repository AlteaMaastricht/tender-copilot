"""Filesystem path roots for the application.

``Paths`` is the single place that knows where every data file lives.  Every
module that opens a file imports ``Paths`` (or receives one) rather than
hard-coding a path.  Tests override ``DATA_ROOT`` with a temporary directory.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Paths:
    """Frozen dataclass of path roots derived from a single ``DATA_ROOT``."""

    DATA_ROOT: Path = field(default_factory=lambda: Path("data"))

    @property
    def EVAL_MEMOS(self) -> Path:
        """``data/eval_memos/`` – one subdirectory per tender run."""
        return self.DATA_ROOT / "eval_memos"

    @property
    def SNAPSHOT(self) -> Path:
        """``data/snapshot/`` – frozen tender data written by ``scripts/freeze_snapshot.py``."""
        return self.DATA_ROOT / "snapshot"

    @property
    def APPROVALS(self) -> Path:
        """``data/approvals.jsonl`` – append-only approval log."""
        return self.DATA_ROOT / "approvals.jsonl"

    @property
    def CRM_DRY_RUN(self) -> Path:
        """``data/crm_dry_run/`` – one JSON file per approved tender (dry run only)."""
        return self.DATA_ROOT / "crm_dry_run"


def default_paths() -> Paths:
    """Return the default ``Paths`` rooted at ``data/``."""
    return Paths(DATA_ROOT=Path("data"))
