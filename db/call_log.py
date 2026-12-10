"""Postgres sink for LLM call records (ARCHITECTURE.md section 3, database.md B3).

`PgCallLog` implements `llm.log.CallLog` and writes every record to `llm_calls` using an
autocommit connection (database.md rule 4), so a failed tender step never loses the record of
what it cost.

If the database write fails, the error class is logged to stderr and the record is appended to
`data/llm_calls.jsonl` (or a custom path), so the gateway's `finally` is not hidden.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from ingest.parsing import AMSTERDAM, start_of_day
from llm.log import LlmCallRecord

DEFAULT_FALLBACK_PATH = Path(__file__).resolve().parent.parent / "data" / "llm_calls.jsonl"


class PgCallLog:
    """Writes LlmCallRecord rows to the `llm_calls` table.

    The engine must have ``isolation_level="AUTOCOMMIT"`` (plan rule 4).
    If the insert raises, the error class is printed to stderr and the record
    is appended to the JSONL fallback.
    """

    def __init__(
        self,
        engine: sa.engine.Engine,
        *,
        fallback_path: Path | None = None,
    ) -> None:
        self._engine = engine
        self._fallback_path = fallback_path or DEFAULT_FALLBACK_PATH

    def write(self, record: LlmCallRecord) -> None:
        """Insert one row into ``llm_calls``. Never raises into the caller."""
        try:
            with self._engine.connect() as conn:
                conn.execute(
                    sa.text(
                        """
                        INSERT INTO llm_calls (
                            run_id, eval_run_id, tender_id, stage,
                            provider, model, prompt_name, prompt_version,
                            step_index, input_tokens, output_tokens, cached_tokens,
                            cost_usd, latency_ms, backoff_ms,
                            tool_calls, stop_reason,
                            validation_retries, network_retries,
                            failed_sends, failed_send_estimate_usd,
                            status, error, payload_path, created_at
                        ) VALUES (
                            :run_id, :eval_run_id, :tender_id, :stage,
                            :provider, :model, :prompt_name, :prompt_version,
                            :step_index, :input_tokens, :output_tokens, :cached_tokens,
                            :cost_usd, :latency_ms, :backoff_ms,
                            :tool_calls, :stop_reason,
                            :validation_retries, :network_retries,
                            :failed_sends, :failed_send_estimate_usd,
                            :status, :error, :payload_path, :created_at
                        )
                        """
                    ),
                    _record_to_params(record),
                )
        except Exception as exc:  # noqa: BLE001
            print(
                f"PgCallLog.write failed ({type(exc).__name__}); falling back to JSONL",
                file=sys.stderr,
            )
            _jsonl_fallback(record, self._fallback_path)


def _record_to_params(record: LlmCallRecord) -> dict[str, Any]:
    """Convert an LlmCallRecord to the parameter dict for the INSERT statement."""
    tool_calls_json: str | None = None
    if record.tool_calls:
        tool_calls_json = json.dumps(record.tool_calls, ensure_ascii=False)
    return {
        "run_id": str(record.run_id),
        "eval_run_id": record.eval_run_id,
        "tender_id": record.tender_id,
        "stage": record.stage,
        "provider": record.provider,
        "model": record.model,
        "prompt_name": record.prompt_name,
        "prompt_version": record.prompt_version,
        "step_index": record.step_index,
        "input_tokens": record.input_tokens,
        "output_tokens": record.output_tokens,
        "cached_tokens": record.cached_tokens,
        "cost_usd": record.cost_usd,
        "latency_ms": record.latency_ms,
        "backoff_ms": record.backoff_ms,
        "tool_calls": tool_calls_json,
        "stop_reason": record.stop_reason,
        "validation_retries": record.validation_retries,
        "network_retries": record.network_retries,
        "failed_sends": record.failed_sends,
        "failed_send_estimate_usd": record.failed_send_estimate_usd,
        "status": record.status,
        "error": record.error,
        "payload_path": record.payload_path,
        "created_at": record.created_at,
    }


def _jsonl_fallback(record: LlmCallRecord, path: Path) -> None:
    """Append the record as a JSON line to the fallback file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record.to_json(), ensure_ascii=False) + "\n")


def cost_today(conn: sa.engine.Connection, *, now: datetime | None = None) -> Decimal:
    """Sum ``cost_usd`` for rows written since the start of today in Amsterdam.

    Excludes rows that belong to an eval run (``eval_run_id IS NULL``, DB8).
    ``now`` defaults to the current UTC time and is used only to derive today's date.
    """
    today: date = (now or datetime.now(UTC)).astimezone(AMSTERDAM).date()
    start: datetime = start_of_day(today)
    row = conn.execute(
        sa.text(
            """
            SELECT COALESCE(SUM(cost_usd), 0)
            FROM   llm_calls
            WHERE  created_at >= :start
            AND    eval_run_id IS NULL
            """
        ),
        {"start": start},
    ).scalar_one()
    return Decimal(str(row))
