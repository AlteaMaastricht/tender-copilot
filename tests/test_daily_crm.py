"""Tests for the CRM wiring in jobs/daily.py (C5).

Coverage:
(a) HUBSPOT_TOKEN unset → job returns 0 and prints "crm_sync skipped".
(b) with a fake HubSpot returning counts → stderr has "crm_sync counts=...".
(c) HubSpot raises CrmHttpError → job returns 0.
"""

from __future__ import annotations

import io
from unittest.mock import patch

import pytest

from crm.http import CrmHttpError
from crm.hubspot import SyncOutcome

# ---------------------------------------------------------------------------
# Shared fake engine / call-log
# ---------------------------------------------------------------------------


class _FakeEngine:
    def dispose(self) -> None:
        pass


class _FakePgCallLog:
    def __init__(self, engine: object) -> None:
        pass


# ---------------------------------------------------------------------------
# (a) HUBSPOT_TOKEN unset → job returns 0 and prints "crm_sync skipped"
# ---------------------------------------------------------------------------


def test_daily_no_token_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    """When HUBSPOT_TOKEN is not set, the job returns 0 and reports skipped."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/test")
    monkeypatch.delenv("HUBSPOT_TOKEN", raising=False)

    stderr_buf = io.StringIO()

    with (
        patch("db.engine.database_url", return_value="postgresql://fake/test"),
        patch("db.engine.autocommit_engine", return_value=_FakeEngine()),
        patch("db.call_log.PgCallLog", _FakePgCallLog),
        patch("crm.http.hubspot_token", return_value=None),
        patch("sys.stderr", stderr_buf),
    ):
        import importlib

        from jobs import daily

        importlib.reload(daily)
        code = daily.main()

    stderr = stderr_buf.getvalue()
    assert code == 0
    assert "crm_sync skipped" in stderr


# ---------------------------------------------------------------------------
# (b) with a fake HubSpot → stderr has "crm_sync counts=..."
# ---------------------------------------------------------------------------


def test_daily_with_token_prints_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """When HUBSPOT_TOKEN is set, job calls sync_pending and prints counts."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/test")
    monkeypatch.setenv("HUBSPOT_TOKEN", "test-token-daily")

    expected_counts = {SyncOutcome.CREATED: 2, SyncOutcome.NOT_APPLICABLE: 1}

    def _fake_sync_pending(*, store: object, hubspot: object, domain: object, max_attempts: int):
        return expected_counts

    stderr_buf = io.StringIO()

    with (
        patch("db.engine.database_url", return_value="postgresql://fake/test"),
        patch("db.engine.autocommit_engine", return_value=_FakeEngine()),
        patch("db.call_log.PgCallLog", _FakePgCallLog),
        patch("crm.http.hubspot_token", return_value="test-token-daily"),
        patch("db.crm_store.PgCrmStore", lambda engine: object()),
        patch("crm.hubspot.sync_pending", _fake_sync_pending),
        patch("sys.stderr", stderr_buf),
    ):
        import importlib

        from jobs import daily

        importlib.reload(daily)
        code = daily.main()

    stderr = stderr_buf.getvalue()
    assert code == 0
    assert "crm_sync counts=" in stderr
    # Token must not appear in stderr
    assert "test-token-daily" not in stderr


# ---------------------------------------------------------------------------
# (c) HubSpot raises CrmHttpError → job returns 0
# ---------------------------------------------------------------------------


def test_daily_hubspot_error_returns_0(monkeypatch: pytest.MonkeyPatch) -> None:
    """When sync_pending raises, the job still returns 0."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://fake/test")
    monkeypatch.setenv("HUBSPOT_TOKEN", "test-token-daily-err")

    def _raising_sync_pending(*, store: object, hubspot: object, domain: object, max_attempts: int):
        raise CrmHttpError("POST /crm/v3/objects/deals failed with status 503", status=503)

    stderr_buf = io.StringIO()

    with (
        patch("db.engine.database_url", return_value="postgresql://fake/test"),
        patch("db.engine.autocommit_engine", return_value=_FakeEngine()),
        patch("db.call_log.PgCallLog", _FakePgCallLog),
        patch("crm.http.hubspot_token", return_value="test-token-daily-err"),
        patch("db.crm_store.PgCrmStore", lambda engine: object()),
        patch("crm.hubspot.sync_pending", _raising_sync_pending),
        patch("sys.stderr", stderr_buf),
    ):
        import importlib

        from jobs import daily

        importlib.reload(daily)
        code = daily.main()

    stderr = stderr_buf.getvalue()
    assert code == 0
    # The error type (not the message) is in stderr
    assert "crm_sync error=CrmHttpError" in stderr
    # The token must not appear in stderr
    assert "test-token-daily-err" not in stderr
