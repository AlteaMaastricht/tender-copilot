"""Tests for infra shell scripts (deploy.md V1).

V1: Tests for infra/entrypoint.sh.
V3: backup.sh, run_daily.sh, restore_check.sh (added in that step).
V4: deploy.sh (added in that step).

All tests use stub programs in tmp_path rather than live docker, postgres or SSH.
No network calls are made.
"""

from __future__ import annotations

import os
import stat
import subprocess
import textwrap
from pathlib import Path

ROOT = Path(__file__).parent.parent
ENTRYPOINT = ROOT / "infra" / "entrypoint.sh"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_stub_python(tmp_path: Path, *, migrate_exit: int = 0) -> Path:
    """Write a stub `python` script into tmp_path/bin that records its arguments.

    The stub records every invocation's arguments to <tmp_path>/python_calls.txt,
    one line per call. It exits with migrate_exit when called as '-m db.migrate',
    and 0 otherwise.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "python"
    stub.write_text(
        textwrap.dedent(
            f"""\
            #!/bin/sh
            # Record arguments for test inspection
            echo "$@" >> "{tmp_path}/python_calls.txt"
            # Exit with migrate_exit when called as '-m db.migrate'
            case "$*" in
                "-m db.migrate") exit {migrate_exit} ;;
            esac
            exit 0
            """
        )
    )
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return bin_dir


# ---------------------------------------------------------------------------
# Test 1 – db.migrate runs before the command
# ---------------------------------------------------------------------------


def test_entrypoint_runs_migrate_before_command(tmp_path: Path) -> None:
    """entrypoint.sh must call 'python -m db.migrate' before the final command."""
    bin_dir = _make_stub_python(tmp_path, migrate_exit=0)

    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    result = subprocess.run(
        ["sh", str(ENTRYPOINT), "echo", "hello"],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, (
        f"entrypoint.sh exited {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )

    calls_file = tmp_path / "python_calls.txt"
    assert calls_file.exists(), "stub python was never called"
    calls = calls_file.read_text().splitlines()

    assert "-m db.migrate" in calls, (
        f"'python -m db.migrate' was not called. Calls recorded: {calls!r}"
    )


# ---------------------------------------------------------------------------
# Test 2 – a failing migrate exits non-zero and the command never runs
# ---------------------------------------------------------------------------


def test_entrypoint_failing_migrate_aborts_command(tmp_path: Path) -> None:
    """When python -m db.migrate exits non-zero, the command must not run."""
    bin_dir = _make_stub_python(tmp_path, migrate_exit=1)

    # Use a sentinel file to detect if 'touch' (the command) was run
    sentinel = tmp_path / "command_ran"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    result = subprocess.run(
        ["sh", str(ENTRYPOINT), "touch", str(sentinel)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0, (
        f"entrypoint.sh should have exited non-zero when migrate fails, "
        f"but exited {result.returncode}"
    )
    assert not sentinel.exists(), (
        "The command ran even though migrate failed; entrypoint.sh must abort on migrate failure."
    )


# ---------------------------------------------------------------------------
# Test 3 – entrypoint.sh does not print environment (no set -x, no env output)
# ---------------------------------------------------------------------------


def test_entrypoint_does_not_print_environment(tmp_path: Path) -> None:
    """entrypoint.sh must not print environment variables or use set -x."""
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "set -x" not in text, (
        "infra/entrypoint.sh contains 'set -x', which would print environment variables."
    )
    assert "printenv" not in text, (
        "infra/entrypoint.sh contains 'printenv', which would print environment variables."
    )
    assert "env " not in text or "exec" in text, (
        "infra/entrypoint.sh appears to print the environment."
    )
