"""File sink for the gateway's call log (plan U6): one JSON line per call, one file per UTC day.

Implements the ``CallLog`` protocol of ``llm/log.py`` and reuses ``JsonlCallLog`` for the write.
A record never holds a key, a header or prompt text (``LlmCallRecord`` has no such field).
"""

from __future__ import annotations

from datetime import UTC
from pathlib import Path

from llm.log import JsonlCallLog, LlmCallRecord


class DailyJsonlCallLog:
    """Appends each record to ``<folder>/<utc_date>.jsonl``; the file ``cost_today`` reads."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def write(self, record: LlmCallRecord) -> None:
        day = record.created_at.astimezone(UTC).date().isoformat()
        JsonlCallLog(self.folder / f"{day}.jsonl").write(record)
