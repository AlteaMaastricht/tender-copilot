"""Tests for jobs/check_env.py (deploy.md V4).

Rules:
- Canary values in the environment never appear in stdout or stderr.
- Each validation rule fails as named.
- File mode 644 fails; mode 600 passes.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
CHECK_ENV = ROOT / "jobs" / "check_env.py"

# ---------------------------------------------------------------------------
# Canary values – real-looking but fake, must never appear in any output
# ---------------------------------------------------------------------------

CANARY_ANTHROPIC = "sk-ant-canary-DONOTUSE-aabbccdd1122"
CANARY_PG_PASS = "canary-postgres-password-xyzzy999"
CANARY_HASH = "$2b$12$canaryCANARYcanaryCANARYcanaryCANARYcanaryCANARYcanary12"
CANARY_DB_URL = "postgresql://cuser:canary-secret@db:5432/cdb"


def _base_env() -> dict[str, str]:
    """Return a minimal valid environment (no canaries)."""
    return {
        "POSTGRES_USER": "appuser",
        "POSTGRES_DB": "tenders",
        "POSTGRES_PASSWORD": "a-very-long-password-that-is-not-tender",
        "DATABASE_URL": "postgresql://appuser:pass@db:5432/tenders",
        "APP_ANTHROPIC_API_KEY": "sk-ant-api03-placeholder",
        "BASIC_AUTH_USER": "admin",
        "BASIC_AUTH_HASH": "$2b$12$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
        "DAILY_STAGE2_CAP_USD": "5",
        "DAILY_STAGE2_MAX_TENDERS": "20",
        "STAGE1_MODEL": "claude-3-haiku-20240307",
        "STAGE2_MODEL": "claude-3-5-sonnet-20241022",
        "DOCUMENTS_DIR": "/srv/data/documents",
        "NOTICE_DIR": "/srv/data/raw/notices",
        "MODEL_CACHE_DIR": "/models",
    }


def _run(
    env_overrides: dict | None = None, extra_args: list[str] | None = None
) -> subprocess.CompletedProcess:
    """Run check_env as a subprocess with the given environment."""
    env = {**_base_env(), **(env_overrides or {})}
    args = [sys.executable, str(CHECK_ENV)] + (extra_args or [])
    return subprocess.run(args, capture_output=True, text=True, env=env)


# ---------------------------------------------------------------------------
# Canary tests – values must never appear in output
# ---------------------------------------------------------------------------


def test_canary_values_do_not_appear_in_output() -> None:
    """Canary secret values must not appear in stdout or stderr."""
    env = {
        **_base_env(),
        "APP_ANTHROPIC_API_KEY": CANARY_ANTHROPIC,
        "POSTGRES_PASSWORD": CANARY_PG_PASS,
        "BASIC_AUTH_HASH": CANARY_HASH,
        "DATABASE_URL": CANARY_DB_URL,
    }
    result = subprocess.run(
        [sys.executable, str(CHECK_ENV)],
        capture_output=True,
        text=True,
        env=env,
    )
    combined = result.stdout + result.stderr

    assert CANARY_ANTHROPIC not in combined, (
        f"Canary ANTHROPIC key appeared in output: {combined!r}"
    )
    assert CANARY_PG_PASS not in combined, (
        f"Canary POSTGRES_PASSWORD appeared in output: {combined!r}"
    )
    # The canary hash starts with $2b so we just check the unique part
    assert "canaryCANARY" not in combined, (
        f"Canary BASIC_AUTH_HASH content appeared in output: {combined!r}"
    )
    assert "canary-secret" not in combined, (
        f"Canary DATABASE_URL password appeared in output: {combined!r}"
    )


# ---------------------------------------------------------------------------
# Missing required variable
# ---------------------------------------------------------------------------


def test_missing_required_name_prints_missing_and_exits_1() -> None:
    """When a required variable is absent, it prints 'missing: NAME' and exits 1."""
    result = subprocess.run(
        [sys.executable, str(CHECK_ENV)],
        capture_output=True,
        text=True,
        env={k: v for k, v in _base_env().items() if k != "APP_ANTHROPIC_API_KEY"},
    )
    assert result.returncode == 1, f"Expected exit 1, got {result.returncode}"
    assert "missing: APP_ANTHROPIC_API_KEY" in result.stdout, (
        f"Expected 'missing: APP_ANTHROPIC_API_KEY' in stdout, got: {result.stdout!r}"
    )


# ---------------------------------------------------------------------------
# POSTGRES_PASSWORD rules
# ---------------------------------------------------------------------------


def test_postgres_password_too_short_fails() -> None:
    """POSTGRES_PASSWORD shorter than 20 characters must fail."""
    result = _run({"POSTGRES_PASSWORD": "short"})
    assert result.returncode == 1
    assert "POSTGRES_PASSWORD: fail" in result.stdout, result.stdout


def test_postgres_password_tender_fails() -> None:
    """POSTGRES_PASSWORD == 'tender' must fail."""
    result = _run({"POSTGRES_PASSWORD": "tender"})
    assert result.returncode == 1
    assert "POSTGRES_PASSWORD: fail" in result.stdout, result.stdout


def test_postgres_password_long_and_not_tender_passes() -> None:
    """POSTGRES_PASSWORD >= 20 chars and != 'tender' must pass."""
    result = _run({"POSTGRES_PASSWORD": "a-very-long-valid-password-here"})
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert "POSTGRES_PASSWORD: ok" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# BASIC_AUTH_HASH rules
# ---------------------------------------------------------------------------


def test_basic_auth_hash_wrong_prefix_fails() -> None:
    """BASIC_AUTH_HASH not starting with '$2' must fail."""
    # Provide a hash-length string but wrong prefix
    result = _run({"BASIC_AUTH_HASH": "X" * 60})
    assert result.returncode == 1
    assert "BASIC_AUTH_HASH: fail" in result.stdout, result.stdout


def test_basic_auth_hash_wrong_length_fails() -> None:
    """BASIC_AUTH_HASH starting with '$2' but not 60 chars must fail."""
    result = _run({"BASIC_AUTH_HASH": "$2b$12$short"})
    assert result.returncode == 1
    assert "BASIC_AUTH_HASH: fail" in result.stdout, result.stdout


def test_basic_auth_hash_mangled_dollar_fails() -> None:
    """A hash that lost its leading '$' due to compose interpolation must fail."""
    # Simulate compose stripping the $ – hash becomes '2b$12$...' (59 chars without leading $)
    mangled = "2b$12$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA12"
    result = _run({"BASIC_AUTH_HASH": mangled})
    assert result.returncode == 1
    assert "BASIC_AUTH_HASH: fail" in result.stdout, result.stdout


def test_basic_auth_hash_valid_passes() -> None:
    """A valid 60-character bcrypt hash starting with '$2' must pass."""
    valid_hash = "$2b$12$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    assert len(valid_hash) == 60
    result = _run({"BASIC_AUTH_HASH": valid_hash})
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert "BASIC_AUTH_HASH: ok" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# DATABASE_URL host check
# ---------------------------------------------------------------------------


def test_database_url_wrong_host_fails() -> None:
    """DATABASE_URL with host != 'db' must fail."""
    result = _run({"DATABASE_URL": "postgresql://user:pass@localhost:5432/tenders"})
    assert result.returncode == 1
    assert "DATABASE_URL: fail" in result.stdout, result.stdout


def test_database_url_host_db_passes() -> None:
    """DATABASE_URL with host == 'db' must pass."""
    result = _run({"DATABASE_URL": "postgresql://user:pass@db:5432/tenders"})
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert "DATABASE_URL: ok" in result.stdout, result.stdout


# ---------------------------------------------------------------------------
# File mode check
# ---------------------------------------------------------------------------


def test_file_mode_600_passes(tmp_path: Path) -> None:
    """--file with mode 600 must pass."""
    env_file = tmp_path / ".env"
    env_file.write_text("# dummy\n")
    env_file.chmod(0o600)

    result = _run(extra_args=["--file", str(env_file)])
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"
    assert "ok" in result.stdout, result.stdout


def test_file_mode_644_fails(tmp_path: Path) -> None:
    """--file with mode 644 must fail."""
    env_file = tmp_path / ".env"
    env_file.write_text("# dummy\n")
    env_file.chmod(0o644)

    result = _run(extra_args=["--file", str(env_file)])
    assert result.returncode == 1, f"Expected exit 1 for mode 644, got {result.returncode}"
    assert "fail" in result.stdout, result.stdout


def test_file_path_does_not_print_value(tmp_path: Path) -> None:
    """The file content must not appear in check_env output."""
    env_file = tmp_path / ".env"
    env_file.write_text(f"APP_ANTHROPIC_API_KEY={CANARY_ANTHROPIC}\n")
    env_file.chmod(0o600)

    result = _run(extra_args=["--file", str(env_file)])
    combined = result.stdout + result.stderr

    assert CANARY_ANTHROPIC not in combined, (
        f"File content (canary) appeared in output: {combined!r}"
    )


# ---------------------------------------------------------------------------
# All checks pass with a fully valid environment
# ---------------------------------------------------------------------------


def test_all_ok_with_valid_environment() -> None:
    """With all required vars set and valid, check_env must exit 0."""
    result = _run()
    assert result.returncode == 0, (
        f"Expected exit 0 with valid environment\nstdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert "fail" not in result.stdout, f"Unexpected failure: {result.stdout}"
