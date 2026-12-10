"""Transparency notice and data-source caption (plan UD0). Fixtures only; no network."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.notice import DATA_SOURCE_LABEL, TRANSPARENCY_NOTICE
from app.paths import Paths
from app.services import Services
from app.store import FileStore

ROOT = Path(__file__).parent.parent
ENTRY = ROOT / "app" / "streamlit_app.py"
FIXTURE = Path(__file__).parent / "fixtures" / "ui_data"


def test_the_notice_names_what_the_law_asks_for() -> None:
    for word in ("AI system", "draft", "can be wrong", "approves", "CRM"):
        assert word in TRANSPARENCY_NOTICE
    assert DATA_SOURCE_LABEL["file"] == "Data source: files (demo mode)"
    assert DATA_SOURCE_LABEL["db"] == "Data source: database"


def test_the_notice_is_shown_before_the_startup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAT_DAILY_CAP_USD", "abc")
    at = AppTest.from_file(str(ENTRY), default_timeout=30).run()
    assert not at.exception
    assert [i.value for i in at.info] == [TRANSPARENCY_NOTICE]
    assert len(at.error) == 1


@pytest.fixture()
def paths(tmp_path: Path) -> Paths:
    root = tmp_path / "data"
    shutil.copytree(FIXTURE, root)
    return Paths(DATA_ROOT=root)


def test_the_inbox_shows_the_notice_and_the_source(
    paths: Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEMO_MODE", raising=False)
    at = AppTest.from_file(str(ENTRY), default_timeout=30)
    at.session_state["services"] = Services(store=FileStore(paths), paths=paths)
    at.run()
    assert not at.exception
    assert [i.value for i in at.info if i.value == TRANSPARENCY_NOTICE] == [TRANSPARENCY_NOTICE]
    assert any(c.value == DATA_SOURCE_LABEL["file"] for c in at.caption)


def test_the_entry_file_shows_both_texts_before_it_runs_any_page() -> None:
    """AppTest cannot render other pages through the entry file (it runs the page script
    alone), so the order is checked on the source: notice, caption, then ``pg.run()``."""
    source = ENTRY.read_text(encoding="utf-8")
    run = source.index("pg.run()")
    assert source.index("st.info(TRANSPARENCY_NOTICE)") < source.index("default_services()") < run
    assert source.index("st.caption(DATA_SOURCE_LABEL[services.mode])") < run
