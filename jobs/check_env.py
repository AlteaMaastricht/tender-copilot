"""jobs/check_env.py – Environment variable validator for the production container.

Run inside the api (or worker) container after compose has loaded the .env:

    python -m jobs.check_env
    python -m jobs.check_env --file /srv/.env

Prints variable NAMES and 'ok'/'fail' only. Never prints values.
Exits 1 when any check fails.
"""

from __future__ import annotations

import os
import sys
from typing import NoReturn
from urllib.parse import urlparse

REQUIRED_NAMES: list[str] = [
    "POSTGRES_USER",
    "POSTGRES_DB",
    "POSTGRES_PASSWORD",
    "DATABASE_URL",
    "APP_ANTHROPIC_API_KEY",
    "BASIC_AUTH_USER",
    "BASIC_AUTH_HASH",
    "DAILY_STAGE2_CAP_USD",
    "DAILY_STAGE2_MAX_TENDERS",
    "STAGE1_MODEL",
    "STAGE2_MODEL",
    "DOCUMENTS_DIR",
    "NOTICE_DIR",
    "MODEL_CACHE_DIR",
]


def _print_result(name: str, ok: bool) -> None:
    status = "ok" if ok else "fail"
    print(f"{name}: {status}")


def run_checks(file_path: str | None = None) -> bool:
    """Run all environment checks. Returns True when every check passes."""
    all_ok = True

    # --- Required names present ---
    for name in REQUIRED_NAMES:
        value = os.environ.get(name, "")
        present = bool(value)
        if not present:
            print(f"missing: {name}")
            all_ok = False

    # --- POSTGRES_PASSWORD strength ---
    pg_pass = os.environ.get("POSTGRES_PASSWORD", "")
    if pg_pass:
        pass_ok = pg_pass != "tender" and len(pg_pass) >= 20
        _print_result("POSTGRES_PASSWORD", pass_ok)
        if not pass_ok:
            all_ok = False

    # --- BASIC_AUTH_HASH format ---
    auth_hash = os.environ.get("BASIC_AUTH_HASH", "")
    if auth_hash:
        hash_ok = auth_hash.startswith("$2") and len(auth_hash) == 60
        _print_result("BASIC_AUTH_HASH", hash_ok)
        if not hash_ok:
            all_ok = False

    # --- DATABASE_URL host must be 'db' ---
    db_url = os.environ.get("DATABASE_URL", "")
    if db_url:
        try:
            parsed = urlparse(db_url)
            host_ok = parsed.hostname == "db"
        except Exception:
            host_ok = False
        _print_result("DATABASE_URL", host_ok)
        if not host_ok:
            all_ok = False

    # --- File mode check (optional --file argument) ---
    if file_path is not None:
        try:
            file_stat = os.stat(file_path)
            # Mode 600: owner read+write only, no group or other permissions
            mode_ok = (file_stat.st_mode & 0o777) == 0o600
        except OSError:
            mode_ok = False
        _print_result(f"file:{file_path}", mode_ok)
        if not mode_ok:
            all_ok = False

    return all_ok


def main(argv: list[str] | None = None) -> NoReturn:
    if argv is None:
        argv = sys.argv[1:]

    file_path: str | None = None

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--file":
            if i + 1 >= len(argv):
                print("ERROR: --file requires a path argument.", file=sys.stderr)
                sys.exit(1)
            file_path = argv[i + 1]
            i += 2
        else:
            print(f"ERROR: Unknown argument '{arg}'.", file=sys.stderr)
            sys.exit(1)

    ok = run_checks(file_path=file_path)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
