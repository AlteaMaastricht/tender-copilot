"""Boundary tests for the Streamlit UI (step U0).

Checks:
1. ``.streamlit/config.toml`` has the expected security settings.
2. ``streamlit`` is imported only in ``app/streamlit_app.py`` and ``app/pages/*.py``.
3. No forbidden imports (sqlalchemy, psycopg, anthropic, mistralai, openai, crm, db) anywhere
   in ``app/``.
4. No existing app module makes write-path calls (open with "a"/"w", Path.write_text,
   Path.write_bytes, fcntl.flock).
5. ``.gitignore`` contains each of the six entries added in U0.
"""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

ROOT = Path(__file__).parent.parent
APP_DIR = ROOT / "app"
CONFIG_FILE = ROOT / ".streamlit" / "config.toml"
GITIGNORE = ROOT / ".gitignore"


# ---------------------------------------------------------------------------
# 1. Config file
# ---------------------------------------------------------------------------


def test_config_file_exists() -> None:
    assert CONFIG_FILE.exists(), f"Missing {CONFIG_FILE}"


def test_gather_usage_stats_false() -> None:
    with open(CONFIG_FILE, "rb") as fh:
        cfg = tomllib.load(fh)
    assert cfg["browser"]["gatherUsageStats"] is False


def test_xsrf_protection_true() -> None:
    with open(CONFIG_FILE, "rb") as fh:
        cfg = tomllib.load(fh)
    assert cfg["server"]["enableXsrfProtection"] is True


def test_show_error_details_not_unsafe() -> None:
    """showErrorDetails must be set to a value that hides tracebacks from the browser."""
    with open(CONFIG_FILE, "rb") as fh:
        cfg = tomllib.load(fh)
    value = cfg["client"]["showErrorDetails"]
    # Accepted safe values: "none", "type" (both hide stack traces from the browser).
    # "full" and "stacktrace" expose data; True is deprecated and maps to "full".
    assert value not in ("full", "stacktrace", True), (
        f"showErrorDetails={value!r} exposes tracebacks in the browser"
    )
    # Must actually be set (not an absent key)
    assert value is not None


# ---------------------------------------------------------------------------
# 2 & 3. AST walk over app/
# ---------------------------------------------------------------------------


def _collect_py_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("*.py"))


def _imports_in_file(path: Path) -> list[tuple[str, int]]:
    """Return (module_root, lineno) for every import in *path*."""
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return []
    results: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                results.append((alias.name.split(".")[0], node.lineno))
        elif isinstance(node, ast.ImportFrom) and node.module:
            results.append((node.module.split(".")[0], node.lineno))
    return results


def _relative_path(path: Path) -> str:
    return str(path.relative_to(ROOT))


PAGES_DIR = APP_DIR / "pages"


def test_streamlit_only_in_allowed_files() -> None:
    """streamlit must be imported only in streamlit_app.py and app/pages/*.py."""
    allowed = {
        APP_DIR / "streamlit_app.py",
        *PAGES_DIR.glob("*.py"),
    }
    for py_file in _collect_py_files(APP_DIR):
        for module, lineno in _imports_in_file(py_file):
            if module == "streamlit":
                assert py_file in allowed, (
                    f"Forbidden streamlit import in {_relative_path(py_file)}:{lineno}"
                )


FORBIDDEN_IMPORTS = frozenset({"sqlalchemy", "psycopg", "anthropic", "mistralai", "openai", "crm"})


def forbidden_imports(source: str) -> list[tuple[str, int]]:
    """(module, line) for every forbidden import in ``source``. The one checker for app/."""
    found: list[tuple[str, int]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [(a.name.split(".")[0], node.lineno) for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.append((node.module.split(".")[0], node.lineno))
    return [(m, n) for m, n in found if m in FORBIDDEN_IMPORTS]


# app/pages/memo.py is the authorized CRM wiring point (C5): it imports crm
# to call sync_approval after a decision, in the same way that app/store_db.py
# is the authorized db/ bridge.  All other app/ files must not import crm.
CRM_WIRING_PAGE = "app/pages/memo.py"


def test_no_forbidden_imports_in_app() -> None:
    """app/ must not import sqlalchemy, psycopg, anthropic, mistralai, openai or crm.

    Exception: app/pages/memo.py is the authorized CRM wiring point and may import crm.
    """
    for py_file in _collect_py_files(APP_DIR):
        rel = _relative_path(py_file)
        source = py_file.read_text(encoding="utf-8")
        bad = forbidden_imports(source)
        if rel == CRM_WIRING_PAGE:
            # Only crm is allowed; other forbidden imports still fail.
            bad = [(m, n) for m, n in bad if m != "crm"]
        assert not bad, f"Forbidden import {bad[0][0]!r} in {rel}:{bad[0][1]}"


DB_IMPORTER = "app/store_db.py"


def db_import_lines(source: str) -> list[int]:
    """Line numbers of imports from the db package in ``source``."""
    tree = ast.parse(source)
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == "db":
                lines.append(node.lineno)
        elif isinstance(node, ast.Import):
            lines += [node.lineno for a in node.names if a.name.split(".")[0] == "db"]
    return lines


def _roots(source: str) -> set[str]:
    tree = ast.parse(source)
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module.split(".")[0])
    return out


def test_db_imported_only_in_store_db() -> None:
    """Only app/store_db.py may import from db/."""
    for py_file in _collect_py_files(APP_DIR):
        rel = _relative_path(py_file)
        lines = db_import_lines(py_file.read_text(encoding="utf-8"))
        if rel == DB_IMPORTER:
            assert lines, "store_db.py is expected to import db/"
        else:
            assert not lines, f"Forbidden import from db in {rel}:{lines[0]}"


def test_the_checker_catches_a_planted_import() -> None:
    planted = "import sqlalchemy\nfrom db.ui_store import read\n"
    assert forbidden_imports(planted) == [("sqlalchemy", 1)]
    assert db_import_lines(planted) == [2]
    assert forbidden_imports((ROOT / DB_IMPORTER).read_text(encoding="utf-8")) == []


def test_db_never_imports_app() -> None:
    for py_file in _collect_py_files(ROOT / "db"):
        assert "app" not in _roots(py_file.read_text(encoding="utf-8")), py_file.name


def _calls(source: str, name: str) -> list[int]:
    """Lines where ``name`` is referenced as a name or attribute."""
    return [
        n.lineno
        for n in ast.walk(ast.parse(source))
        if (isinstance(n, ast.Attribute) and n.attr == name)
        or (isinstance(n, ast.Name) and n.id == name)
    ]


def test_insert_approval_is_referenced_only_in_record_decision() -> None:
    for py_file in _collect_py_files(APP_DIR):
        source = py_file.read_text(encoding="utf-8")
        lines = _calls(source, "insert_approval")
        if _relative_path(py_file) != DB_IMPORTER:
            assert not lines, f"insert_approval referenced in {_relative_path(py_file)}"
            continue
        (record_decision,) = (
            n
            for n in ast.walk(ast.parse(source))
            if isinstance(n, ast.FunctionDef) and n.name == "record_decision"
        )
        assert lines
        assert all(record_decision.lineno <= n <= record_decision.end_lineno for n in lines)


def test_record_decision_is_called_only_from_app_approvals() -> None:
    for py_file in _collect_py_files(APP_DIR):
        lines = _calls(py_file.read_text(encoding="utf-8"), "record_decision")
        if _relative_path(py_file) in ("app/approvals.py", DB_IMPORTER):
            continue
        assert not lines, f"record_decision referenced in {_relative_path(py_file)}"


# ---------------------------------------------------------------------------
# 4. Write-path AST test (negative: existing files must not write)
# ---------------------------------------------------------------------------

# Files that ARE allowed to perform write operations (they don't exist in U0,
# so they will not be found).
_WRITE_ALLOWED = frozenset(
    {
        "app/approvals.py",
        "app/crm_dry_run.py",
        "app/human.py",
    }
)


def _has_write_call(path: Path) -> bool:
    """Return True if the file contains any write-path AST node."""
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return False

    for node in ast.walk(tree):
        # Check for `open(...)` calls with "a" or "w" as the mode argument.
        if isinstance(node, ast.Call):
            func = node.func
            # open(path, "a") or open(path, mode="w")
            if isinstance(func, ast.Name) and func.id == "open":
                # Positional mode argument
                if len(node.args) >= 2:
                    mode_node = node.args[1]
                    if (
                        isinstance(mode_node, ast.Constant)
                        and isinstance(mode_node.value, str)
                        and any(m in mode_node.value for m in ("a", "w"))
                    ):
                        return True
                # Keyword mode argument
                for kw in node.keywords:
                    if (
                        kw.arg == "mode"
                        and isinstance(kw.value, ast.Constant)
                        and any(m in str(kw.value.value) for m in ("a", "w"))
                    ):
                        return True
            # Path.write_text / Path.write_bytes / fcntl.flock
            if isinstance(func, ast.Attribute) and func.attr in (
                "write_text",
                "write_bytes",
                "flock",
            ):
                return True
    return False


def test_existing_app_modules_do_not_write() -> None:
    """No currently-existing app module (outside the allowed list) makes write-path calls."""
    for py_file in _collect_py_files(APP_DIR):
        rel = str(py_file.relative_to(ROOT))
        if rel in _WRITE_ALLOWED:
            continue
        assert not _has_write_call(py_file), (
            f"Unexpected write-path call in {rel}. "
            f"Only approvals.py, crm_dry_run.py and human.py may write."
        )


# ---------------------------------------------------------------------------
# 5. .gitignore entries
# ---------------------------------------------------------------------------

_REQUIRED_GITIGNORE_ENTRIES = [
    "data/approvals.jsonl",
    "data/crm_dry_run/",
    "data/llm_calls/",
    "data/eval_memos/*/human_scores.json",
    "data/eval_memos/*/memo_v*.json",
    "data/eval_memos/*/memo_current.json",
]


def test_gitignore_contains_ui_entries() -> None:
    content = GITIGNORE.read_text(encoding="utf-8")
    for entry in _REQUIRED_GITIGNORE_ENTRIES:
        assert entry in content, f".gitignore is missing entry: {entry!r}"
