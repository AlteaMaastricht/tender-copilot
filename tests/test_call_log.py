"""Tests for db/call_log.py (database.md B3).

All tests that touch Postgres are marked ``db`` and skipped when ``TEST_DATABASE_URL`` is unset.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa

from db.call_log import PgCallLog, cost_today
from llm.log import LlmCallRecord

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_record(**overrides) -> LlmCallRecord:
    """Return a minimal LlmCallRecord with all required fields set."""
    defaults: dict = {
        "run_id": uuid4(),
        "stage": "screening",
        "provider": "anthropic",
        "model": "claude-sonnet-4-6",
        "prompt_name": "screen_v1",
        "prompt_version": "v1",
        "status": "ok",
        "eval_run_id": None,
        "tender_id": None,
        "step_index": 0,
        "input_tokens": 100,
        "output_tokens": 50,
        "cached_tokens": 10,
        "cost_usd": Decimal("0.001234"),
        "latency_ms": 500,
        "tool_calls": [],
        "stop_reason": "end_turn",
        "validation_retries": 0,
        "network_retries": 0,
        "backoff_ms": 0,
        "failed_sends": 0,
        "failed_send_estimate_usd": Decimal("0"),
        "error": None,
        "payload_path": None,
        "created_at": datetime.now(UTC),
    }
    defaults.update(overrides)
    return LlmCallRecord(**defaults)


# ---------------------------------------------------------------------------
# Round-trip test
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_record_roundtrip(clean_db, autocommit_pg_engine):
    """A record inserted via PgCallLog can be read back with all fields equal."""
    created = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)
    run_id = uuid4()
    record = _make_record(
        run_id=run_id,
        created_at=created,
        cost_usd=Decimal("1.234567"),
        failed_send_estimate_usd=Decimal("0.000001"),
        tool_calls=[{"name": "search", "arguments": {"q": "test"}}],
        stop_reason="end_turn",
        error=None,
        payload_path="/tmp/x.json",
        step_index=3,
        validation_retries=1,
        network_retries=2,
        backoff_ms=150,
        failed_sends=1,
    )

    log = PgCallLog(autocommit_pg_engine)
    log.write(record)

    with clean_db.connect() as conn:
        row = (
            conn.execute(
                sa.text("SELECT * FROM llm_calls WHERE run_id = :rid"),
                {"rid": str(run_id)},
            )
            .mappings()
            .one()
        )

    assert str(row["run_id"]) == str(run_id)
    assert row["stage"] == "screening"
    assert row["provider"] == "anthropic"
    assert row["model"] == "claude-sonnet-4-6"
    assert row["prompt_name"] == "screen_v1"
    assert row["prompt_version"] == "v1"
    assert row["status"] == "ok"
    assert row["step_index"] == 3
    assert row["input_tokens"] == 100
    assert row["output_tokens"] == 50
    assert row["cached_tokens"] == 10
    # cost_usd stored as numeric(10,6): exact Decimal comparison
    assert Decimal(str(row["cost_usd"])) == Decimal("1.234567")
    assert row["latency_ms"] == 500
    assert row["backoff_ms"] == 150
    # tool_calls stored as jsonb; psycopg3 returns it as a parsed Python object
    assert row["tool_calls"] == [{"name": "search", "arguments": {"q": "test"}}]
    assert row["stop_reason"] == "end_turn"
    assert row["validation_retries"] == 1
    assert row["network_retries"] == 2
    assert row["failed_sends"] == 1
    assert Decimal(str(row["failed_send_estimate_usd"])) == Decimal("0.000001")
    assert row["error"] is None
    assert row["payload_path"] == "/tmp/x.json"
    # created_at round-trips (compare as UTC)
    db_created = row["created_at"]
    if db_created.tzinfo is None:
        # psycopg may return naive datetimes for timestamptz in some configurations

        db_created = db_created.replace(tzinfo=UTC)
    assert db_created.astimezone(UTC) == created


# ---------------------------------------------------------------------------
# cost_today tests
# ---------------------------------------------------------------------------


@pytest.mark.db
def test_cost_today_counts_todays_rows_not_yesterdays_summer(clean_db, autocommit_pg_engine):
    """A row at 23:30 UTC on the previous Amsterdam day (summer, UTC+2) is not counted."""
    # Summer: Amsterdam UTC+2.  23:30 UTC on day D-1 = 01:30 Amsterdam on day D.
    # But we want a row that is *before* Amsterdam midnight on day D.
    # 21:30 UTC on day D-1 = 23:30 Amsterdam on day D-1  → yesterday Amsterdam.
    log = PgCallLog(autocommit_pg_engine)

    # "now" is 10:00 UTC on a summer day.  Amsterdam is UTC+2 → 12:00 Amsterdam.
    now_utc = datetime(2026, 7, 15, 10, 0, 0, tzinfo=UTC)

    # Yesterday in Amsterdam: a row at 21:30 UTC on 2026-07-14 = 23:30 Amsterdam on 2026-07-14
    yesterday_utc = datetime(2026, 7, 14, 21, 30, 0, tzinfo=UTC)
    # Today in Amsterdam: a row at 09:00 UTC on 2026-07-15 = 11:00 Amsterdam
    today_utc = datetime(2026, 7, 15, 9, 0, 0, tzinfo=UTC)

    log.write(_make_record(cost_usd=Decimal("1.000000"), created_at=yesterday_utc))
    log.write(_make_record(cost_usd=Decimal("2.000000"), created_at=today_utc))

    with clean_db.connect() as conn:
        total = cost_today(conn, now=now_utc)

    # Only the today row counts
    assert total == Decimal("2.000000")


@pytest.mark.db
def test_cost_today_counts_todays_rows_not_yesterdays_winter(clean_db, autocommit_pg_engine):
    """A row at 23:30 UTC on the previous Amsterdam day (winter, UTC+1) is not counted."""
    # Winter: Amsterdam UTC+1.
    # "now" is 10:00 UTC on a winter day.  Amsterdam is UTC+1 → 11:00 Amsterdam.
    now_utc = datetime(2026, 1, 15, 10, 0, 0, tzinfo=UTC)

    # Yesterday in Amsterdam: 22:30 UTC on 2026-01-14 = 23:30 Amsterdam on 2026-01-14
    yesterday_utc = datetime(2026, 1, 14, 22, 30, 0, tzinfo=UTC)
    # Today in Amsterdam: 09:00 UTC on 2026-01-15 = 10:00 Amsterdam on 2026-01-15
    today_utc = datetime(2026, 1, 15, 9, 0, 0, tzinfo=UTC)

    log = PgCallLog(autocommit_pg_engine)
    log.write(_make_record(cost_usd=Decimal("3.000000"), created_at=yesterday_utc))
    log.write(_make_record(cost_usd=Decimal("4.000000"), created_at=today_utc))

    with clean_db.connect() as conn:
        total = cost_today(conn, now=now_utc)

    assert total == Decimal("4.000000")


@pytest.mark.db
def test_cost_today_excludes_eval_rows(clean_db, autocommit_pg_engine):
    """Rows with eval_run_id set are excluded from the daily cost total."""
    log = PgCallLog(autocommit_pg_engine)

    now_utc = datetime(2026, 6, 15, 10, 0, 0, tzinfo=UTC)
    today_utc = datetime(2026, 6, 15, 9, 0, 0, tzinfo=UTC)

    # First we need an eval_runs row so the FK is satisfied.
    with clean_db.begin() as conn:
        eval_run_id = conn.execute(
            sa.text("INSERT INTO eval_runs (suite, git_commit) VALUES ('test', 'abc') RETURNING id")
        ).scalar_one()

    # Normal row (no eval_run_id)
    log.write(_make_record(cost_usd=Decimal("5.000000"), created_at=today_utc))
    # Eval row
    log.write(
        _make_record(
            cost_usd=Decimal("99.000000"),
            created_at=today_utc,
            eval_run_id=eval_run_id,
        )
    )

    with clean_db.connect() as conn:
        total = cost_today(conn, now=now_utc)

    assert total == Decimal("5.000000")


# ---------------------------------------------------------------------------
# Fallback test (no Postgres required)
# ---------------------------------------------------------------------------


def test_write_fallback_on_db_error(tmp_path):
    """A database error in write() does not raise and writes the JSONL fallback."""
    from db.engine import autocommit_engine as _ace

    # Create a valid autocommit engine pointing to a non-existent host so it fails on connect.
    bad_engine = _ace("postgresql+psycopg://invalid_user:x@127.0.0.1:19999/nonexistent_db")

    fallback = tmp_path / "fallback.jsonl"
    log = PgCallLog(bad_engine, fallback_path=fallback)
    record = _make_record(cost_usd=Decimal("0.001"))

    # Must not raise
    log.write(record)

    bad_engine.dispose()

    assert fallback.exists(), "Fallback file should have been created"
    lines = fallback.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    obj = json.loads(lines[0])
    assert obj["run_id"] == str(record.run_id)
    assert obj["status"] == "ok"
    assert "cost_usd" in obj
