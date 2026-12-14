"""Tests for docker-compose.yml structure (deploy.md V1).

Checks the compose file with pyyaml (no Docker daemon required).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
COMPOSE_FILE = ROOT / "docker-compose.yml"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE_FILE.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Test 1 – project name
# ---------------------------------------------------------------------------


def test_project_name() -> None:
    cfg = _compose()
    assert cfg.get("name") == "tender-copilot", (
        f"Expected name 'tender-copilot', got {cfg.get('name')!r}"
    )


# ---------------------------------------------------------------------------
# Test 2 – only caddy has ports (db and api must not publish internet-facing ports)
#
# Note: db binds to 127.0.0.1:5432 for local dev (V1 spec); the test verifies
# that neither db nor api have public (non-127.0.0.1) port bindings.
# caddy is the sole internet-facing service (APD24); V2 adds its 80/443 entries.
# ---------------------------------------------------------------------------


def test_only_caddy_has_ports() -> None:
    cfg = _compose()
    services = cfg.get("services", {})
    for name, svc in services.items():
        ports = svc.get("ports", [])
        if name == "caddy":
            # caddy may have ports (V2 adds 80/443; V1 may have no caddy ports yet)
            continue
        # db and api must not publish internet-facing ports.
        # 127.0.0.1-bound ports are allowed for local dev; "0.0.0.0" or bare binds are not.
        for port in ports:
            port_str = str(port)
            assert port_str.startswith("127.0.0.1:"), (
                f"Service '{name}' has a non-127.0.0.1 port binding: {port_str!r}. "
                "Only caddy should publish internet-facing ports (APD24)."
            )


# ---------------------------------------------------------------------------
# Test 3 – db has no default password (no :- in POSTGRES_PASSWORD)
# ---------------------------------------------------------------------------


def test_db_no_default_password() -> None:
    cfg = _compose()
    db_env = cfg["services"]["db"].get("environment", {})
    pw_value = db_env.get("POSTGRES_PASSWORD", "")
    assert ":-" not in str(pw_value), (
        f"POSTGRES_PASSWORD has a default value (contains ':-'): {pw_value!r}. "
        "It must use ':?' to require the value from the environment."
    )


# ---------------------------------------------------------------------------
# Test 4 – worker has profile 'job' and no restart
# ---------------------------------------------------------------------------


def test_worker_has_profile_job_and_no_restart() -> None:
    cfg = _compose()
    worker = cfg["services"].get("worker")
    assert worker is not None, "Service 'worker' not found in docker-compose.yml"

    profiles = worker.get("profiles", [])
    assert "job" in profiles, f"Worker profiles do not include 'job': {profiles!r}"

    assert "restart" not in worker, (
        f"Worker has 'restart' set to {worker['restart']!r}; it must have no restart policy."
    )


# ---------------------------------------------------------------------------
# Test 5 – api and worker do not override the entrypoint
# ---------------------------------------------------------------------------


def test_api_and_worker_use_image_entrypoint() -> None:
    cfg = _compose()
    for name in ("api", "worker"):
        svc = cfg["services"].get(name)
        assert svc is not None, f"Service '{name}' not found in docker-compose.yml"
        assert "entrypoint" not in svc, (
            f"Service '{name}' overrides the entrypoint: {svc['entrypoint']!r}. "
            "api and worker must use the image's entrypoint (infra/entrypoint.sh)."
        )


# ---------------------------------------------------------------------------
# Test 6 – no service has a literal secret value
#          (names matching KEY|TOKEN|SECRET|PASSWORD must use ${…} or env_file)
# ---------------------------------------------------------------------------

_SECRET_PATTERN = re.compile(r"KEY|TOKEN|SECRET|PASSWORD", re.IGNORECASE)


def test_no_literal_secret_values() -> None:
    cfg = _compose()
    for svc_name, svc in cfg.get("services", {}).items():
        env = svc.get("environment", {})
        if isinstance(env, dict):
            items = env.items()
        elif isinstance(env, list):
            # KEY=VALUE format
            items = (item.split("=", 1) for item in env if "=" in item)
        else:
            continue

        for key, value in items:
            if not _SECRET_PATTERN.search(key):
                continue
            value_str = str(value)
            # Allow ${...} references and env_file (value will be a variable reference)
            assert value_str.startswith("${"), (
                f"Service '{svc_name}' has a literal value for secret key '{key}': "
                f"{value_str!r}. Use ${{VAR:?...}} or env_file instead."
            )


# ---------------------------------------------------------------------------
# Test 7 – every service has the log limits (json-file, max-size 10m, max-file 3)
# ---------------------------------------------------------------------------


def test_every_service_has_log_limits() -> None:
    cfg = _compose()
    for svc_name, svc in cfg.get("services", {}).items():
        logging_cfg = svc.get("logging")
        assert logging_cfg is not None, f"Service '{svc_name}' has no 'logging' section."
        assert logging_cfg.get("driver") == "json-file", (
            f"Service '{svc_name}' logging driver is {logging_cfg.get('driver')!r}, "
            "expected 'json-file'."
        )
        opts = logging_cfg.get("options", {})
        assert opts.get("max-size") == "10m", (
            f"Service '{svc_name}' logging max-size is {opts.get('max-size')!r}, expected '10m'."
        )
        assert str(opts.get("max-file")) == "3", (
            f"Service '{svc_name}' logging max-file is {opts.get('max-file')!r}, expected '3'."
        )
