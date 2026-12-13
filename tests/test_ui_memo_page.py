"""AppTest for the memo page and decision form (plan U3). Fixtures only; no network."""

from __future__ import annotations

import ast
import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.paths import Paths
from app.services import Services
from app.store import FileStore
from ingest.parsing import AMSTERDAM
from tests.ui_memo import EMAIL, HOSTILE, install

FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"
PAGE = Path(__file__).parent.parent / "app" / "pages" / "memo.py"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=AMSTERDAM)


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    shutil.copytree(FIXTURE, root)
    p = Paths(DATA_ROOT=root)
    install(p)
    return p


def _app(paths: Paths, tender: int = 1001, version: int | None = None) -> AppTest:
    at = AppTest.from_file(str(PAGE), default_timeout=30)
    at.session_state["services"] = Services(
        store=FileStore(paths), paths=paths, now=lambda: NOW, user=lambda: "ann"
    )
    at.query_params["tender"] = str(tender)
    if version is not None:
        at.query_params["version"] = str(version)
    return at


def _texts(at: AppTest, *, raw: bool = True) -> list[str]:
    out: list[str] = []
    for kind in (
        "markdown",
        "caption",
        *(("text",) if raw else ()),
        "warning",
        "error",
        "success",
        "info",
    ):
        out += [str(e.value) for e in at.get(kind)]
    for expander in at.expander:
        out += [str(e.value) for e in [*expander.markdown, *(expander.get("text") if raw else [])]]
    return out


def _button(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def _lines(paths: Paths) -> list[dict]:
    if not paths.APPROVALS.is_file():
        return []
    return [json.loads(x) for x in paths.APPROVALS.read_text().splitlines() if x.strip()]


def test_hostile_text_is_escaped_and_contacts_hidden(paths: Paths) -> None:
    detail = paths.SNAPSHOT / "tenders" / "1001" / "tenderned.json"
    data = json.loads(detail.read_text())
    data["aanbestedingNaam"] = HOSTILE
    detail.write_text(json.dumps(data))
    at = _app(paths).run()
    assert not at.exception
    markdown = [str(m.value) for m in at.markdown] + [
        str(m.value) for e in at.expander for m in e.markdown
    ]
    assert any("A buyer wants a data platform" in v for v in markdown)
    for value in markdown:
        assert "![" not in value and "](" not in value
    assert not at.get("imgs")
    everything = " ".join(_texts(at)) + json.dumps(
        [df.value.to_dict() for df in at.dataframe], default=str
    )
    assert EMAIL not in everything and "Jan Kanariepiet" not in everything
    state = repr({k: at.session_state[k] for k in list(at.session_state.keys())})
    assert EMAIL not in state and "Jan Kanariepiet" not in state
    assert "[EMAIL]" in everything
    assert "Re\\-check\\: passed" in everything and "Re\\-check\\: failed" in everything


def test_unknown_tender_and_missing_param(paths: Paths) -> None:
    at = _app(paths, tender=9999).run()
    assert not at.exception and at.warning
    at = AppTest.from_file(str(PAGE), default_timeout=30)
    at.session_state["services"] = Services(store=FileStore(paths), paths=paths)
    at.run()
    assert not at.exception and at.info


def test_invalid_memo_shows_markdown_as_text_and_allows_decision(paths: Paths) -> None:
    folder = paths.EVAL_MEMOS / "1001"
    (folder / "memo.json").write_text(json.dumps({"tender_id": 1001, "recommendation": "bid"}))
    (folder / "memo.md").write_text("# Old memo ![x](https://evil.example/a.png)")
    at = _app(paths).run()
    assert not at.exception
    assert any("schema" in w.value for w in at.warning)
    assert any("evil.example" in t.value for t in at.get("text"))
    assert not at.get("imgs")
    assert not _button(at, "Approve (bid)").disabled


def test_approve_writes_once_and_rerun_writes_nothing(paths: Paths) -> None:
    at = _app(paths).run()
    _button(at, "Approve (bid)").click().run()
    assert not at.exception
    (line,) = _lines(paths)
    assert line["decision"] == "approved" and line["decided_by"] == "ann"
    assert line["crm_status"] == "pending"
    dry = paths.CRM_DRY_RUN / "1001.json"
    assert dry.is_file()
    assert any("Decision recorded" in s.value for s in at.success)
    assert any("approved by ann" in t for t in _texts(at))
    before = (paths.APPROVALS.read_bytes(), dry.read_bytes())
    at.run()
    at.run()
    assert (paths.APPROVALS.read_bytes(), dry.read_bytes()) == before
    assert not at.button or all(b.label != "Approve (bid)" for b in at.button)


def test_dry_run_missing_is_reported_and_stays_pending(paths: Paths, monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr("app.approvals.write_crm_dry_run", boom)
    at = _app(paths).run()
    _button(at, "Approve (bid)").click().run()
    assert not at.exception
    assert any("dry run is missing" in w.value for w in at.warning)
    (line,) = _lines(paths)
    assert line["decision"] == "approved" and line["crm_status"] == "pending"
    assert not paths.CRM_DRY_RUN.exists()
    before = paths.APPROVALS.read_bytes()
    at.run()
    assert paths.APPROVALS.read_bytes() == before and not paths.CRM_DRY_RUN.exists()


def test_reject_needs_a_comment(paths: Paths) -> None:
    at = _app(paths).run()
    _button(at, "Reject (no bid)").click().run()
    assert not at.exception and not _lines(paths)
    assert any("comment is required" in e.value for e in at.error)
    at.text_area[0].set_value("Out of scope.")
    _button(at, "Reject (no bid)").click().run()
    (line,) = _lines(paths)
    assert line["decision"] == "rejected" and line["comment"] == "Out of scope."
    assert line["crm_status"] == "not_applicable" and not paths.CRM_DRY_RUN.exists()


def test_comment_is_escaped_when_shown(paths: Paths) -> None:
    at = _app(paths).run()
    at.text_area[0].set_value(HOSTILE)
    _button(at, "Reject (no bid)").click().run()
    assert not at.exception
    for value in _texts(at, raw=False):
        assert "![x](" not in value
    assert not at.get("imgs")


def test_old_version_is_read_only(paths: Paths) -> None:
    at = _app(paths, tender=1002, version=1).run()
    assert not at.exception
    assert any("older version" in w.value for w in at.warning)
    assert _button(at, "Approve (bid)").disabled and _button(at, "Reject (no bid)").disabled
    assert any("A newer memo exists" in c.value for c in at.caption)
    assert not _lines(paths)


def test_cancelled_tender_has_no_enabled_buttons(paths: Paths) -> None:
    run = paths.EVAL_MEMOS / "1001" / "run.json"
    data = json.loads(run.read_text())
    data["cancelled"] = True
    run.write_text(json.dumps(data))
    at = _app(paths).run()
    assert not at.exception
    assert _button(at, "Approve (bid)").disabled and _button(at, "Reject (no bid)").disabled
    assert any("is cancelled" in c.value for c in at.caption)
    assert not _lines(paths)


def test_closed_tender_disables_approve_only(paths: Paths) -> None:
    at = _app(paths)
    at.session_state["services"].now = lambda: datetime(2026, 12, 21, tzinfo=AMSTERDAM)
    at.run()
    assert _button(at, "Approve (bid)").disabled
    assert not _button(at, "Reject (no bid)").disabled


def test_memo_page_source_has_no_unsafe_html_or_db() -> None:
    source = PAGE.read_text(encoding="utf-8")
    assert "unsafe_allow_html" not in source
    tree = ast.parse(source)
    roots = {
        n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    # crm is allowed: memo.py is the authorized CRM wiring point (C5).
    assert not roots & {"db", "anthropic", "openai", "sqlalchemy"}
