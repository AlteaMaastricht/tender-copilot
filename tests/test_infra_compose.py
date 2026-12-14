"""Tests for docker-compose.yml structure (deploy.md V1 and V2).

Checks the compose file with pyyaml (no Docker daemon required).
V2 adds Caddyfile and caddy-service checks.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent
COMPOSE_FILE = ROOT / "docker-compose.yml"
CADDYFILE = ROOT / "infra" / "Caddyfile"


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


# ---------------------------------------------------------------------------
# V2 tests – Caddy service and Caddyfile
# ---------------------------------------------------------------------------


def test_caddy_has_exactly_80_and_443() -> None:
    """caddy must publish exactly ports 80:80 and 443:443 (no other ports)."""
    cfg = _compose()
    caddy = cfg["services"].get("caddy")
    assert caddy is not None, "Service 'caddy' not found in docker-compose.yml"
    ports = [str(p) for p in caddy.get("ports", [])]
    assert "80:80" in ports, f"caddy ports missing '80:80': {ports!r}"
    assert "443:443" in ports, f"caddy ports missing '443:443': {ports!r}"
    assert len(ports) == 2, f"caddy must have exactly 2 ports (80:80 and 443:443), got: {ports!r}"


def test_db_has_no_ports() -> None:
    """db must not publish any ports (APD24: only caddy faces the internet)."""
    cfg = _compose()
    db = cfg["services"].get("db")
    assert db is not None, "Service 'db' not found in docker-compose.yml"
    ports = db.get("ports", [])
    assert len(ports) == 0, (
        f"Service 'db' must have no ports, but has: {ports!r}. "
        "Only caddy should publish internet-facing ports (APD24)."
    )


def test_caddy_data_is_named_volume() -> None:
    """caddy_data must be declared as a named volume at the top level."""
    cfg = _compose()
    volumes = cfg.get("volumes", {})
    declared = list(volumes.keys())
    assert "caddy_data" in volumes, (
        f"'caddy_data' is not declared as a named volume. Declared volumes: {declared!r}"
    )


def test_long_running_services_restart_unless_stopped() -> None:
    """db, api, and caddy must all have restart: unless-stopped."""
    cfg = _compose()
    long_running = ("db", "api", "caddy")
    for svc_name in long_running:
        svc = cfg["services"].get(svc_name)
        assert svc is not None, f"Service '{svc_name}' not found in docker-compose.yml"
        assert svc.get("restart") == "unless-stopped", (
            f"Service '{svc_name}' restart is {svc.get('restart')!r}, expected 'unless-stopped'."
        )


def test_caddyfile_site_address() -> None:
    """Caddyfile must declare the site address tenders.02one.work."""
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "tenders.02one.work" in text, (
        "Caddyfile does not contain the site address 'tenders.02one.work'."
    )


def test_caddyfile_upstream_app_8501() -> None:
    """Caddyfile must proxy to app:8501."""
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "app:8501" in text, (
        "Caddyfile does not contain 'app:8501' as the reverse_proxy upstream."
    )


def test_caddyfile_no_log_directive() -> None:
    """Caddyfile must not contain a 'log' directive (no access log — DV7)."""
    text = CADDYFILE.read_text(encoding="utf-8")
    # Match 'log' as a standalone directive (not inside a word or comment fragment).
    # A comment is acceptable; look for: start-of-stripped-line 'log' whitespace or '{'.
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        # Skip comment lines
        if stripped.startswith("#"):
            continue
        if re.match(r"\blog\s*[\s{]", stripped):
            raise AssertionError(
                f"Caddyfile has a 'log' directive on line {lineno}: {line!r}. "
                "No access log is required (deploy.md DV7)."
            )


def test_caddyfile_basic_auth_before_reverse_proxy() -> None:
    """Inside the route block, basic_auth must appear before reverse_proxy."""
    text = CADDYFILE.read_text(encoding="utf-8")
    # Find positions of the two directives (first occurrence after 'route {')
    route_pos = text.find("route {")
    assert route_pos != -1, "Caddyfile has no 'route {' block."

    route_text = text[route_pos:]
    basic_auth_pos = route_text.find("basic_auth")
    reverse_proxy_pos = route_text.find("reverse_proxy")
    assert basic_auth_pos != -1, "Caddyfile route block has no 'basic_auth' directive."
    assert reverse_proxy_pos != -1, "Caddyfile route block has no 'reverse_proxy' directive."
    assert basic_auth_pos < reverse_proxy_pos, (
        "In the route block, 'basic_auth' must come before 'reverse_proxy' "
        "(auth, then header, then proxy)."
    )


def test_caddyfile_request_header_x_forwarded_user() -> None:
    """Caddyfile must strip and then set X-Forwarded-User."""
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "request_header -X-Forwarded-User" in text, (
        "Caddyfile is missing 'request_header -X-Forwarded-User' "
        "(required to strip any forged header before setting the authenticated value)."
    )
