"""Plain text checks for the Dockerfile and .dockerignore.

No Docker daemon is required; every test reads and inspects file contents.
"""

from __future__ import annotations

import os
import re
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).parent.parent
DOCKERFILE = ROOT / "Dockerfile"
DOCKERIGNORE = ROOT / ".dockerignore"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _dockerfile_text() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def _dockerignore_text() -> str:
    return DOCKERIGNORE.read_text(encoding="utf-8")


def _target_section(text: str, target: str) -> str:
    """Return the lines from 'FROM ... AS <target>' to the next FROM (exclusive)."""
    lines = text.splitlines()
    in_section = False
    section_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if re.match(rf"FROM\s+\S+\s+AS\s+{re.escape(target)}\b", stripped, re.IGNORECASE):
            in_section = True
            section_lines.append(line)
            continue
        if in_section:
            # Stop at the next FROM that starts a new named stage
            if stripped.upper().startswith("FROM "):
                break
            section_lines.append(line)
    return "\n".join(section_lines)


# ---------------------------------------------------------------------------
# Test 1 – every FROM with an external image has a @sha256: digest
# ---------------------------------------------------------------------------


def test_external_from_lines_have_digest() -> None:
    """Every FROM that uses an external (registry) image must be pinned with @sha256:."""
    text = _dockerfile_text()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("FROM "):
            continue
        # Lines like "FROM base AS ..." reference a local stage — skip them.
        # Identify external FROMs: the image name is NOT one of the named stages in this file.
        # A named stage is defined by "FROM ... AS <name>"; collect all stage names first.
        pass  # checked in the loop below

    # Collect all locally-defined stage names.
    stage_names: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        m = re.match(r"FROM\s+\S+\s+AS\s+(\S+)", stripped, re.IGNORECASE)
        if m:
            stage_names.add(m.group(1).lower())

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith("FROM "):
            continue
        # Remove inline comment
        code_part = stripped.split("#")[0].strip()
        # Parse: FROM <image> [AS <name>]
        parts = code_part.split()
        if len(parts) < 2:
            continue
        image = parts[1]
        # If the image is a locally-defined stage name, skip it.
        if image.lower() in stage_names:
            continue
        assert "@sha256:" in image, (
            f"External FROM line is not pinned with @sha256: digest:\n  {line}"
        )


# ---------------------------------------------------------------------------
# Test 2 – uv sync --frozen appears; pip install . does not
# ---------------------------------------------------------------------------


def test_uv_sync_frozen_present_pip_install_absent() -> None:
    text = _dockerfile_text()
    assert "uv sync --frozen" in text, "Expected 'uv sync --frozen' in Dockerfile"
    # pip install uv==... is allowed; "pip install ." (the full project) is not.
    for line in text.splitlines():
        stripped = line.strip()
        if "pip install" not in stripped:
            continue
        # Allow exactly "pip install --no-cache-dir uv==..."
        assert re.search(r"pip install\s+--no-cache-dir\s+uv==", stripped), (
            f"Unexpected 'pip install' line "
            f"(only 'pip install --no-cache-dir uv==...' is allowed):\n  {line}"
        )


# ---------------------------------------------------------------------------
# Test 3 – prompts/, kb/ and docs/COMPANY.md are copied
# ---------------------------------------------------------------------------


def test_required_assets_are_copied() -> None:
    text = _dockerfile_text()
    assert re.search(r"COPY\s+prompts/", text), "COPY prompts/ not found in Dockerfile"
    assert re.search(r"COPY\s+kb/", text), "COPY kb/ not found in Dockerfile"
    assert re.search(r"COPY\s+docs/COMPANY\.md", text), (
        "COPY docs/COMPANY.md not found in Dockerfile"
    )


# ---------------------------------------------------------------------------
# Test 4 – no wholesale "COPY . " in final runtime targets; no COPY of .env or data anywhere
# ---------------------------------------------------------------------------


def test_no_forbidden_copy_directives() -> None:
    text = _dockerfile_text()

    # Collect the names of build (intermediate) stages vs. final runtime targets.
    # The build stages do use "COPY . ." to get the source into the build layer,
    # which is the documented pattern (the dep layer is cached before this COPY).
    # The final targets (app, worker) must never bulk-copy the entire tree.
    build_stages = {"base", "build-app", "build-worker"}

    # Determine which stage each line belongs to.
    current_stage: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        m = re.match(r"FROM\s+\S+\s+AS\s+(\S+)", stripped, re.IGNORECASE)
        if m:
            current_stage = m.group(1).lower()
            continue

        if not stripped.upper().startswith("COPY "):
            continue

        code_part = stripped.split("#")[0].strip()

        # "COPY . ." is only allowed in build stages (dependency caching pattern).
        if re.match(r"COPY\s+\.\s", code_part):
            assert current_stage in build_stages, (
                f"Full-tree 'COPY . .' found in final target '{current_stage}':\n  {line}"
            )

        # No COPY of .env anywhere.
        assert not re.search(r"COPY\s+\.env", code_part), f"COPY of .env found:\n  {line}"

        # No COPY of data/ anywhere.
        assert not re.search(r"COPY\s+data[/ ]", code_part), f"COPY of data/ found:\n  {line}"


# ---------------------------------------------------------------------------
# Test 5 – last USER directive in the app target is not root
# ---------------------------------------------------------------------------


def test_app_target_last_user_is_not_root() -> None:
    text = _dockerfile_text()
    section = _target_section(text, "app")
    user_lines = [
        line.strip() for line in section.splitlines() if line.strip().upper().startswith("USER ")
    ]
    assert user_lines, "No USER directive found in the 'app' target section"
    last_user = user_lines[-1].split()[-1].lower()
    assert last_user != "root", f"Last USER in 'app' target is root: {user_lines[-1]}"


# ---------------------------------------------------------------------------
# Test 6 – last USER directive in the worker target is not root
# ---------------------------------------------------------------------------


def test_worker_target_last_user_is_not_root() -> None:
    text = _dockerfile_text()
    section = _target_section(text, "worker")
    user_lines = [
        line.strip() for line in section.splitlines() if line.strip().upper().startswith("USER ")
    ]
    assert user_lines, "No USER directive found in the 'worker' target section"
    last_user = user_lines[-1].split()[-1].lower()
    assert last_user != "root", f"Last USER in 'worker' target is root: {user_lines[-1]}"


# ---------------------------------------------------------------------------
# Test 7 – worker build stage uses --extra embed; app build stage does not
# ---------------------------------------------------------------------------


def test_worker_uses_extra_embed_app_does_not() -> None:
    text = _dockerfile_text()
    build_worker = _target_section(text, "build-worker")
    build_app = _target_section(text, "build-app")

    assert "--extra embed" in build_worker, "'--extra embed' not found in 'build-worker' stage"
    assert "--extra embed" not in build_app, (
        "'--extra embed' found in 'build-app' stage — it should not be there"
    )


# ---------------------------------------------------------------------------
# Test 8 – .dockerignore contains required entries, including !docs/COMPANY.md after docs
# ---------------------------------------------------------------------------


def test_dockerignore_required_entries() -> None:
    text = _dockerignore_text()
    lines = [line.strip() for line in text.splitlines()]

    required = [".env", ".env.*", "data", ".claude", ".git"]
    for entry in required:
        assert entry in lines, f"'{entry}' not found in .dockerignore"

    # !docs/COMPANY.md must appear after docs
    assert "docs" in lines, "'docs' not found in .dockerignore"
    assert "!docs/COMPANY.md" in lines, "'!docs/COMPANY.md' not found in .dockerignore"
    docs_idx = lines.index("docs")
    company_idx = lines.index("!docs/COMPANY.md")
    assert company_idx > docs_idx, (
        f"'!docs/COMPANY.md' (line {company_idx}) must appear after 'docs' (line {docs_idx})"
    )


# ---------------------------------------------------------------------------
# Test 9 – git_state() with APP_GIT_COMMIT fallback
# ---------------------------------------------------------------------------


def test_git_state_uses_app_git_commit_when_git_fails() -> None:
    """When git fails and APP_GIT_COMMIT=abc1234def, return ('abc1234', False)."""
    from evals.run import git_state

    with (
        unittest.mock.patch("subprocess.run", side_effect=OSError("no git")),
        unittest.mock.patch.dict(os.environ, {"APP_GIT_COMMIT": "abc1234def"}),
    ):
        result = git_state()

    assert result == ("abc1234", False), f"Expected ('abc1234', False), got {result!r}"


def test_git_state_returns_nogit_without_env_var() -> None:
    """When git fails and APP_GIT_COMMIT is not set, return ('nogit', False)."""
    from evals.run import git_state

    env_without_commit = {k: v for k, v in os.environ.items() if k != "APP_GIT_COMMIT"}
    with (
        unittest.mock.patch("subprocess.run", side_effect=OSError("no git")),
        unittest.mock.patch.dict(os.environ, env_without_commit, clear=True),
    ):
        result = git_state()

    assert result == ("nogit", False), f"Expected ('nogit', False), got {result!r}"


def test_git_state_returns_nogit_when_app_git_commit_is_unknown() -> None:
    """When git fails and APP_GIT_COMMIT=unknown, return ('nogit', False)."""
    from evals.run import git_state

    with (
        unittest.mock.patch("subprocess.run", side_effect=OSError("no git")),
        unittest.mock.patch.dict(os.environ, {"APP_GIT_COMMIT": "unknown"}),
    ):
        result = git_state()

    assert result == ("nogit", False), f"Expected ('nogit', False), got {result!r}"


def test_git_state_ignores_env_var_when_git_works() -> None:
    """When git works, APP_GIT_COMMIT is ignored and the git commit is returned."""
    from evals.run import git_state

    fake_commit_run = unittest.mock.MagicMock()
    fake_commit_run.stdout = "deadbee\n"
    fake_status_run = unittest.mock.MagicMock()
    fake_status_run.stdout = ""  # clean tree

    with (
        unittest.mock.patch("subprocess.run", side_effect=[fake_commit_run, fake_status_run]),
        unittest.mock.patch.dict(os.environ, {"APP_GIT_COMMIT": "shouldbeignored"}),
    ):
        commit, dirty = git_state()

    assert commit == "deadbee", f"Expected 'deadbee', got {commit!r}"
    assert dirty is False
