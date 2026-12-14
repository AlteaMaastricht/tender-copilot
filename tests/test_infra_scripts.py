"""Tests for infra shell scripts (deploy.md V1).

V1: Tests for infra/entrypoint.sh.
V3: backup.sh, run_daily.sh, restore_check.sh (added in that step).
V4: deploy.sh (added in that step).

All tests use stub programs in tmp_path rather than live docker, postgres or SSH.
No network calls are made.
"""

from __future__ import annotations

import gzip as _gzip
import os
import stat
import subprocess
import textwrap
from pathlib import Path

ROOT = Path(__file__).parent.parent
ENTRYPOINT = ROOT / "infra" / "entrypoint.sh"
BACKUP_SH = ROOT / "infra" / "backup.sh"
RUN_DAILY_SH = ROOT / "infra" / "run_daily.sh"
RESTORE_CHECK_SH = ROOT / "infra" / "restore_check.sh"
DEPLOY_SH = ROOT / "infra" / "deploy.sh"
PROVISION_SH = ROOT / "infra" / "provision.sh"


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


def _make_executable(path: Path, text: str) -> None:
    """Write text to path and make it executable."""
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _stub_bin_dir(tmp_path: Path) -> Path:
    """Return (creating if needed) the stub bin dir under tmp_path."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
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


# ===========================================================================
# V3 tests: backup.sh
# ===========================================================================

COMPLETION_LINE = "-- PostgreSQL database dump complete"


def _make_backup_stubs(
    tmp_path: Path,
    *,
    pg_dump_exit: int = 0,
    dump_content: str | None = None,
) -> Path:
    """Create stub docker and gzip programs used by backup.sh.

    Returns the bin directory path that should be prepended to PATH.
    The stub docker feeds dump_content through stdout when pg_dump is invoked.
    gzip calls are delegated to the real /usr/bin/gzip.
    """
    bin_dir = _stub_bin_dir(tmp_path)

    if dump_content is None:
        dump_content = f"-- PostgreSQL database dump\nSELECT 1;\n{COMPLETION_LINE}\n"

    # Write the raw dump content to a file so the stub docker can cat it
    raw_dump = tmp_path / "raw_dump.sql"
    raw_dump.write_text(dump_content)

    # Stub docker: intercept 'compose exec -T db sh -c pg_dump...' and emit the dump
    _make_executable(
        bin_dir / "docker",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            args="$*"
            case "$args" in
                *"pg_dump"*)
                    if [ {pg_dump_exit} -ne 0 ]; then
                        exit {pg_dump_exit}
                    fi
                    cat "{raw_dump}"
                    exit 0
                    ;;
                *)
                    exit 0
                    ;;
            esac
            """
        ),
    )

    # No gzip stub needed; backup.sh will use the real gzip from PATH
    return bin_dir


def _run_backup(
    tmp_path: Path,
    bin_dir: Path,
    backup_dir: Path | None = None,
    extra_env: dict | None = None,
) -> subprocess.CompletedProcess:
    """Run backup.sh with the given stubs on PATH."""
    bdir = backup_dir or (tmp_path / "backups")
    bdir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "BACKUP_DIR": str(bdir),
        "BACKUP_KEEP": "14",
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(BACKUP_SH)],
        env=env,
        capture_output=True,
        text=True,
    )


def test_backup_writes_dated_file_with_mode_600(tmp_path: Path) -> None:
    """backup.sh must write <today>.sql.gz with mode 600."""
    import datetime

    bin_dir = _make_backup_stubs(tmp_path)
    backup_dir = tmp_path / "backups"
    result = _run_backup(tmp_path, bin_dir, backup_dir)

    assert result.returncode == 0, (
        f"backup.sh failed (exit {result.returncode})\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )

    today = datetime.date.today().strftime("%Y-%m-%d")
    dest = backup_dir / f"{today}.sql.gz"
    assert dest.exists(), f"{dest} was not created"

    mode = oct(dest.stat().st_mode & 0o777)
    assert mode == oct(0o600), f"Expected mode 600, got {mode}"


def test_backup_keeps_14_of_16_dated_files(tmp_path: Path) -> None:
    """backup.sh must keep the 14 newest dated files and delete the 2 oldest."""
    import datetime

    bin_dir = _make_backup_stubs(tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    # Create 16 pre-existing dated .sql.gz files (all older than today)
    today = datetime.date.today()
    old_files = []
    for i in range(16, 0, -1):
        d = today - datetime.timedelta(days=i)
        f = backup_dir / f"{d.strftime('%Y-%m-%d')}.sql.gz"
        f.write_bytes(b"")
        old_files.append(f)

    result = _run_backup(tmp_path, bin_dir, backup_dir)
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"

    remaining = sorted(
        p
        for p in backup_dir.iterdir()
        if p.name.endswith(".sql.gz") and len(p.name) == len("2000-01-01.sql.gz")
    )
    assert len(remaining) == 14, (
        f"Expected 14 files, got {len(remaining)}: {[p.name for p in remaining]}"
    )

    # The two oldest must have been deleted
    assert not old_files[0].exists(), f"Oldest file should have been deleted: {old_files[0].name}"
    assert not old_files[1].exists(), (
        f"Second-oldest file should have been deleted: {old_files[1].name}"
    )


def test_backup_leaves_unrelated_files_alone(tmp_path: Path) -> None:
    """backup.sh must not delete files that don't match the dated pattern."""
    bin_dir = _make_backup_stubs(tmp_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    # Unrelated files that must survive
    unrelated = [
        backup_dir / "README.txt",
        backup_dir / "manual_backup.sql.gz",
        backup_dir / "2024-01-01-extra.sql.gz",
    ]
    for f in unrelated:
        f.write_bytes(b"keep me")

    result = _run_backup(tmp_path, bin_dir, backup_dir)
    assert result.returncode == 0, f"stdout: {result.stdout}\nstderr: {result.stderr}"

    for f in unrelated:
        assert f.exists(), f"Unrelated file was deleted: {f.name}"


def test_backup_failing_pgdump_leaves_no_file_and_exits_1(tmp_path: Path) -> None:
    """A failing pg_dump must leave no .sql.gz or .tmp and exit 1."""
    import datetime

    bin_dir = _make_backup_stubs(tmp_path, pg_dump_exit=1)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    # Pre-existing file so we can verify rotation does not run
    old_date = (datetime.date.today() - datetime.timedelta(days=100)).strftime("%Y-%m-%d")
    old_file = backup_dir / f"{old_date}.sql.gz"
    old_file.write_bytes(b"old backup")

    result = _run_backup(tmp_path, bin_dir, backup_dir)
    assert result.returncode == 1, (
        f"Expected exit 1 on pg_dump failure, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )

    # No new .sql.gz file beyond the pre-existing one
    new_files = [
        p
        for p in backup_dir.iterdir()
        if p != old_file and (p.suffix == ".gz" or str(p).endswith(".tmp"))
    ]
    assert not new_files, f"Unexpected files left after failure: {new_files}"

    # The old file must still exist (no rotation happened)
    assert old_file.exists(), "Pre-existing backup was deleted even though the dump failed"


def test_backup_missing_completion_line_fails(tmp_path: Path) -> None:
    """A dump that does not end with the completion line must cause backup.sh to exit 1."""
    import datetime

    # Content without the completion line
    truncated = "-- PostgreSQL database dump\nSELECT 1;\n-- truncated"
    bin_dir = _make_backup_stubs(tmp_path, dump_content=truncated)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()

    result = _run_backup(tmp_path, bin_dir, backup_dir)
    assert result.returncode == 1, (
        f"Expected exit 1 on truncated dump, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )

    today = datetime.date.today().strftime("%Y-%m-%d")
    dest = backup_dir / f"{today}.sql.gz"
    assert not dest.exists(), ".sql.gz was written even though the dump was invalid"
    assert not list(backup_dir.glob("*.tmp")), ".tmp file was left behind"


# ===========================================================================
# V3 tests: run_daily.sh
# ===========================================================================


def _make_run_daily_wrapper(tmp_path: Path, *, job_exit: int = 0) -> tuple[Path, Path]:
    """Return (wrapper_script, calls_log) for run_daily tests.

    Creates a fake infra dir under tmp_path with a stub backup.sh and a patched
    copy of run_daily.sh so SCRIPT_DIR points to the fake infra.
    """
    calls_log = tmp_path / "calls.txt"
    fake_infra = tmp_path / "infra"
    fake_infra.mkdir(parents=True, exist_ok=True)

    # Default backup stub (tests may replace it after calling this function)
    _make_executable(
        fake_infra / "backup.sh",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "backup.sh called" >> "{calls_log}"
            exit 0
            """
        ),
    )

    # Copy run_daily.sh content verbatim; SCRIPT_DIR resolution uses $0 path so
    # placing the copy in fake_infra makes SCRIPT_DIR point there.
    original = RUN_DAILY_SH.read_text()
    fake_script = fake_infra / "run_daily.sh"
    fake_script.write_text(original)
    fake_script.chmod(fake_script.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    return fake_script, calls_log


def _make_run_daily_env(
    tmp_path: Path,
    bin_dir: Path,
    *,
    logged: bool = True,
) -> dict:
    """Build an environment dict for running run_daily.sh in tests."""
    lock_file = tmp_path / "tender-copilot.lock"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "TENDER_COPILOT_LOCK_FILE": str(lock_file),
    }
    if logged:
        # Skip the systemd-cat re-exec path
        env["TENDER_COPILOT_LOGGED"] = "1"
    return env


def test_run_daily_failing_job_still_runs_backup_and_returns_job_code(
    tmp_path: Path,
) -> None:
    """A failing job must not skip the backup; exit code must be the job's."""
    JOB_EXIT = 3
    calls_log = tmp_path / "calls.txt"
    bin_dir = _stub_bin_dir(tmp_path)

    # Stub docker that fails for the job
    _make_executable(
        bin_dir / "docker",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "docker $*" >> "{calls_log}"
            exit {JOB_EXIT}
            """
        ),
    )

    # Stub flock: succeed (exit 0) so the subshell body runs
    _make_executable(
        bin_dir / "flock",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "flock $*" >> "{calls_log}"
            exit 0
            """
        ),
    )

    fake_script, _ = _make_run_daily_wrapper(tmp_path, job_exit=JOB_EXIT)

    # Override backup.sh to record when it's called
    backup_called_marker = tmp_path / "backup_called"
    _make_executable(
        tmp_path / "infra" / "backup.sh",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "backup.sh called" >> "{calls_log}"
            touch "{backup_called_marker}"
            exit 0
            """
        ),
    )

    env = _make_run_daily_env(tmp_path, bin_dir)
    result = subprocess.run(
        ["bash", str(fake_script)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert backup_called_marker.exists(), (
        "backup.sh was not called even though the job failed\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert result.returncode == JOB_EXIT, (
        f"Expected exit {JOB_EXIT} (job's code), got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_run_daily_held_lock_exits_4_without_running_anything(tmp_path: Path) -> None:
    """When the lock is held, run_daily.sh must exit 4 without running docker or backup."""
    calls_log = tmp_path / "calls.txt"
    bin_dir = _stub_bin_dir(tmp_path)

    # Stub flock: simulate lock held by exiting 1 for -n (non-blocking)
    _make_executable(
        bin_dir / "flock",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "flock $*" >> "{calls_log}"
            exit 1
            """
        ),
    )

    docker_called = tmp_path / "docker_called"
    _make_executable(
        bin_dir / "docker",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            touch "{docker_called}"
            echo "docker $*" >> "{calls_log}"
            exit 0
            """
        ),
    )

    fake_script, _ = _make_run_daily_wrapper(tmp_path)
    backup_called_marker = tmp_path / "backup_called"
    _make_executable(
        tmp_path / "infra" / "backup.sh",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            touch "{backup_called_marker}"
            exit 0
            """
        ),
    )

    env = _make_run_daily_env(tmp_path, bin_dir)
    result = subprocess.run(
        ["bash", str(fake_script)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 4, (
        f"Expected exit 4 when lock is held, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert not docker_called.exists(), "docker was called even though the lock was held"
    assert not backup_called_marker.exists(), "backup.sh was called even though the lock was held"


# ===========================================================================
# V3 tests: restore_check.sh
# ===========================================================================


def _make_restore_stubs(
    tmp_path: Path,
    *,
    live_counts: dict[str, int] | None = None,
    restored_counts: dict[str, int] | None = None,
) -> tuple[Path, Path]:
    """Return (bin_dir, backup_dir) with stubs for restore_check.sh.

    live_counts and restored_counts map table name -> row count.
    If restored_counts is None, it defaults to live_counts (matching).
    """
    tables = [
        "tenders",
        "documents",
        "document_pages",
        "chunks",
        "assessments",
        "memos",
        "approvals",
        "llm_calls",
        "contacts",
    ]
    if live_counts is None:
        live_counts = {t: 10 for t in tables}
    if restored_counts is None:
        restored_counts = dict(live_counts)

    bin_dir = _stub_bin_dir(tmp_path)
    calls_log = tmp_path / "calls.txt"

    # Build lookup files that the stub docker can read (avoid shell quoting issues)
    live_counts_file = tmp_path / "live_counts.py"
    restored_counts_file = tmp_path / "restored_counts.py"
    live_counts_file.write_text(repr(live_counts))
    restored_counts_file.write_text(repr(restored_counts))

    _make_executable(
        bin_dir / "docker",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "docker $*" >> "{calls_log}"
            full_args="$*"

            case "$full_args" in
                *"dropdb"*|*"createdb"*)
                    exit 0
                    ;;
                *"SELECT COUNT(*) FROM"*)
                    TABLE=$(echo "$full_args" \
                        | grep -oE 'FROM [a-z_]+' | tail -1 | awk '{{print $2}}')
                    # Determine if this is the scratch (restored) or live database query
                    # by checking for the scratch DB name in the args
                    if echo "$full_args" | grep -q "tender_restore_check"; then
                        python3 -c "
import ast
counts = ast.literal_eval(open('{restored_counts_file}').read())
print(counts.get('$TABLE', 0))
"
                    else
                        python3 -c "
import ast
counts = ast.literal_eval(open('{live_counts_file}').read())
print(counts.get('$TABLE', 0))
"
                    fi
                    exit 0
                    ;;
                *"psql"*)
                    # Restore pipe – consume stdin and succeed
                    cat > /dev/null
                    exit 0
                    ;;
                *)
                    exit 0
                    ;;
            esac
            """
        ),
    )

    # Create a fake backup file (real gzip-compressed content)
    import datetime

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(exist_ok=True)
    today = datetime.date.today().strftime("%Y-%m-%d")
    fake_dump = backup_dir / f"{today}.sql.gz"
    content = b"-- PostgreSQL database dump\nSELECT 1;\n-- PostgreSQL database dump complete\n"
    fake_dump.write_bytes(_gzip.compress(content))

    return bin_dir, backup_dir


def test_restore_check_mismatched_counts_exit_1(tmp_path: Path) -> None:
    """restore_check.sh must exit 1 when row counts differ."""
    tables = [
        "tenders",
        "documents",
        "document_pages",
        "chunks",
        "assessments",
        "memos",
        "approvals",
        "llm_calls",
        "contacts",
    ]
    live = {t: 10 for t in tables}
    restored = dict(live)
    restored["tenders"] = 9  # deliberate mismatch

    bin_dir, backup_dir = _make_restore_stubs(tmp_path, live_counts=live, restored_counts=restored)

    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "BACKUP_DIR": str(backup_dir),
    }
    result = subprocess.run(
        ["bash", str(RESTORE_CHECK_SH)],
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1, (
        f"Expected exit 1 on mismatch, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


# ===========================================================================
# V3 tests: no forbidden patterns in scripts
# ===========================================================================


def test_no_set_x_in_scripts() -> None:
    """No infra script may contain 'set -x'."""
    for script in [BACKUP_SH, RUN_DAILY_SH, RESTORE_CHECK_SH, DEPLOY_SH, PROVISION_SH]:
        text = script.read_text(encoding="utf-8")
        assert "set -x" not in text, f"{script.name} contains 'set -x'"


def test_no_source_env_in_scripts() -> None:
    """No infra script may source .env."""
    for script in [BACKUP_SH, RUN_DAILY_SH, RESTORE_CHECK_SH, DEPLOY_SH, PROVISION_SH]:
        text = script.read_text(encoding="utf-8")
        assert "source .env" not in text, f"{script.name} contains 'source .env'"
        assert ". .env" not in text, f"{script.name} contains '. .env'"


# ===========================================================================
# V4 tests: provision.sh text checks
# ===========================================================================


def test_provision_sh_bash_syntax() -> None:
    """provision.sh must pass bash -n syntax check."""
    result = subprocess.run(
        ["bash", "-n", str(PROVISION_SH)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"bash -n failed on provision.sh\nstderr: {result.stderr}"


def test_provision_sh_sshd_t_before_every_reload() -> None:
    """Every 'systemctl reload ssh' in provision.sh must be preceded by 'sshd -t'."""
    text = PROVISION_SH.read_text(encoding="utf-8")
    lines = text.splitlines()

    # Find every line that contains 'systemctl reload ssh'
    reload_indices = [i for i, line in enumerate(lines) if "systemctl reload ssh" in line]
    assert reload_indices, "No 'systemctl reload ssh' found in provision.sh"

    for idx in reload_indices:
        # Look back up to 5 lines for 'sshd -t'
        window = lines[max(0, idx - 5) : idx]
        found_sshd_t = any("sshd -t" in line for line in window)
        assert found_sshd_t, (
            f"'sshd -t' not found before 'systemctl reload ssh' at line {idx + 1} "
            f"in provision.sh. Context: {window!r}"
        )


def test_provision_sh_permit_root_login_only_in_lock_root_phase() -> None:
    """'PermitRootLogin no' must only appear in the lock-root phase of provision.sh."""
    text = PROVISION_SH.read_text(encoding="utf-8")

    # Locate phase boundaries
    base_start = text.find('if [ "$PHASE" = "base" ]')
    lock_root_start = text.find('if [ "$PHASE" = "lock-root" ]')

    assert base_start != -1, "Could not find 'base' phase in provision.sh"
    assert lock_root_start != -1, "Could not find 'lock-root' phase in provision.sh"

    # Text belonging to the base phase (between base_start and lock_root_start)
    base_section = text[base_start:lock_root_start]

    assert "PermitRootLogin no" not in base_section, (
        "'PermitRootLogin no' found in the base phase of provision.sh; "
        "it must only appear in the lock-root phase."
    )

    # Text belonging to the lock-root phase (after lock_root_start)
    lock_root_section = text[lock_root_start:]
    assert "PermitRootLogin no" in lock_root_section, (
        "'PermitRootLogin no' not found in the lock-root phase of provision.sh."
    )


# ===========================================================================
# V4 tests: deploy.sh
# ===========================================================================

# Canary values – realistic-looking but fake; must never appear in output or
# stub ssh's recorded arguments.
_CANARY_KEY = "sk-ant-canary-DONOTUSE-deploy-aabb1122"
_CANARY_PG = "canary-postgres-deploy-xyzzy999"


def _make_deploy_stubs(
    tmp_path: Path,
    *,
    git_status_output: str = "",
    git_sha: str = "abc1234def5678901234567890123456789012ab",
    ssh_exit: int = 0,
    curl_http_code: str = "401",
    migration_lists_equal: bool = True,
) -> tuple[Path, Path]:
    """Create stub programs for deploy.sh tests.

    Returns (bin_dir, calls_log).
    """
    bin_dir = _stub_bin_dir(tmp_path)
    calls_log = tmp_path / "ssh_calls.txt"

    # Stub git
    _make_executable(
        bin_dir / "git",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "git $*" >> "{calls_log}"
            case "$*" in
                "status --porcelain --untracked-files=no")
                    printf '%s' '{git_status_output}'
                    exit 0
                    ;;
                "rev-parse HEAD")
                    echo "{git_sha}"
                    exit 0
                    ;;
                "archive HEAD")
                    # Output empty tar stream on stdout
                    tar c --files-from /dev/null
                    exit 0
                    ;;
            esac
            exit 0
            """
        ),
    )

    # Migration file lists for rollback tests
    if migration_lists_equal:
        mig_list_current = "0001_init.sql\n0002_contacts.sql"
        mig_list_prev = "0001_init.sql\n0002_contacts.sql"
    else:
        mig_list_current = "0001_init.sql\n0002_contacts.sql\n0003_new.sql"
        mig_list_prev = "0001_init.sql\n0002_contacts.sql"

    # Stub ssh: records the full argument string; simulates VM responses
    _make_executable(
        bin_dir / "ssh",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "ssh $*" >> "{calls_log}"

            # Capture stdin (git archive pipes into ssh)
            cat > /dev/null

            full_args="$*"
            case "$full_args" in
                *"readlink"*"current"*)
                    echo "{git_sha}"
                    exit {ssh_exit}
                    ;;
                *"ls -1t"*"releases"*)
                    echo "oldersha111"
                    exit {ssh_exit}
                    ;;
                *"ls"*"current"*"db/migrations"*)
                    echo "{mig_list_current}"
                    exit {ssh_exit}
                    ;;
                *"ls"*"oldersha111"*"db/migrations"*)
                    echo "{mig_list_prev}"
                    exit {ssh_exit}
                    ;;
                *"docker compose ps"*)
                    echo "api (healthy)"
                    exit {ssh_exit}
                    ;;
                *)
                    exit {ssh_exit}
                    ;;
            esac
            """
        ),
    )

    # Stub curl: returns the configured HTTP code
    _make_executable(
        bin_dir / "curl",
        textwrap.dedent(
            f"""\
            #!/bin/bash
            echo "curl $*" >> "{calls_log}"
            # -w '%{{http_code}}' causes curl to print the code; we simulate that
            # by printing it to stdout
            echo -n "{curl_http_code}"
            exit 0
            """
        ),
    )

    return bin_dir, calls_log


def _write_canary_env(tmp_path: Path) -> Path:
    """Write a .env file with canary values in tmp_path."""
    env_file = tmp_path / ".env"
    env_file.write_text(f"APP_ANTHROPIC_API_KEY={_CANARY_KEY}\nPOSTGRES_PASSWORD={_CANARY_PG}\n")
    return env_file


def _run_deploy(
    tmp_path: Path,
    bin_dir: Path,
    extra_args: list[str] | None = None,
) -> subprocess.CompletedProcess:
    """Run deploy.sh from tmp_path with stubs on PATH."""
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
    }
    args = ["bash", str(DEPLOY_SH)] + (extra_args or [])
    return subprocess.run(
        args,
        env=env,
        capture_output=True,
        text=True,
        cwd=str(tmp_path),
    )


def test_deploy_missing_domain_stops_with_usage(tmp_path: Path) -> None:
    """Running deploy.sh without --domain must exit non-zero with a usage message."""
    bin_dir, _ = _make_deploy_stubs(tmp_path)
    result = _run_deploy(tmp_path, bin_dir, extra_args=[])

    assert result.returncode != 0, (
        f"Expected non-zero exit when --domain is missing, got {result.returncode}"
    )
    combined = result.stdout + result.stderr
    assert "usage" in combined.lower() or "--domain" in combined, (
        f"Expected usage message, got: {combined!r}"
    )


def test_deploy_does_not_read_env_file(tmp_path: Path) -> None:
    """deploy.sh must not read the local .env; canary values must not appear in output
    or in ssh's recorded arguments."""
    canary_env = _write_canary_env(tmp_path)

    bin_dir, calls_log = _make_deploy_stubs(tmp_path)
    result = _run_deploy(tmp_path, bin_dir, extra_args=["--domain", "tenders.02one.work"])

    combined = result.stdout + result.stderr

    # Read ssh calls log if it exists
    ssh_args = ""
    if calls_log.exists():
        ssh_args = calls_log.read_text()

    assert _CANARY_KEY not in combined, f"Canary API key appeared in output: {combined!r}"
    assert _CANARY_PG not in combined, f"Canary PG password appeared in output: {combined!r}"
    assert _CANARY_KEY not in ssh_args, f"Canary API key appeared in ssh args: {ssh_args!r}"
    assert _CANARY_PG not in ssh_args, f"Canary PG password appeared in ssh args: {ssh_args!r}"

    # The .env file must be untouched (we didn't delete it after test start)
    assert canary_env.exists(), ".env file was removed by deploy.sh"
    env_content = canary_env.read_text()
    assert _CANARY_KEY in env_content, "Canary value missing from .env after deploy"


def test_deploy_stops_on_tracked_changes(tmp_path: Path) -> None:
    """deploy.sh must exit non-zero when there are tracked file changes."""
    bin_dir, _ = _make_deploy_stubs(tmp_path, git_status_output=" M jobs/daily.py")
    result = _run_deploy(tmp_path, bin_dir, extra_args=["--domain", "tenders.02one.work"])

    assert result.returncode != 0, (
        f"Expected non-zero exit on tracked changes, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )


def test_deploy_rollback_stops_when_migration_lists_differ(tmp_path: Path) -> None:
    """--rollback must exit non-zero when migration lists differ."""
    bin_dir, _ = _make_deploy_stubs(tmp_path, migration_lists_equal=False)
    result = _run_deploy(
        tmp_path, bin_dir, extra_args=["--domain", "tenders.02one.work", "--rollback"]
    )

    assert result.returncode != 0, (
        f"Expected non-zero exit when migration lists differ, got {result.returncode}\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    combined = result.stdout + result.stderr
    assert "migrat" in combined.lower(), f"Expected message about migrations, got: {combined!r}"


def test_deploy_prints_sha_and_no_canary(tmp_path: Path) -> None:
    """deploy.sh must print the SHA; canary values must not appear anywhere."""
    _write_canary_env(tmp_path)
    sha = "deadbeefcafe1234567890abcdef1234567890ab"
    bin_dir, calls_log = _make_deploy_stubs(tmp_path, git_sha=sha)

    result = _run_deploy(tmp_path, bin_dir, extra_args=["--domain", "tenders.02one.work"])

    combined = result.stdout + result.stderr
    ssh_args = calls_log.read_text() if calls_log.exists() else ""

    # SHA must appear
    assert sha in combined or sha[:7] in combined, f"Expected SHA '{sha}' in output: {combined!r}"

    # Canaries must not appear anywhere
    assert _CANARY_KEY not in combined + ssh_args, (
        f"Canary API key leaked: combined={combined!r} ssh_args={ssh_args!r}"
    )
    assert _CANARY_PG not in combined + ssh_args, (
        f"Canary PG password leaked: combined={combined!r} ssh_args={ssh_args!r}"
    )
