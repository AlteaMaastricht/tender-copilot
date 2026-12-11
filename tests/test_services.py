"""default_services, the user rule, the file call log and the fail-closed spend (plan U6)."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.call_log_jsonl import DailyJsonlCallLog
from app.chat import ChatRefused, ChatSession, ask, cap_state
from app.paths import Paths
from app.services import (
    USER_MAX,
    AppConfig,
    CostUnreadable,
    Services,
    ServicesUnavailable,
    cost_today,
    default_services,
    resolve_user,
)
from app.store import FileStore
from llm.client import Gateway
from llm.log import LlmCallRecord, MemoryCallLog

UI_DATA = Path(__file__).parent / "fixtures" / "ui_data"
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("CHAT_DAILY_CAP_USD", "CHAT_MODEL", "STAGE2_MODEL", "UI_USER", "KB_DIR"):
        monkeypatch.delenv(var, raising=False)


def test_cap_unset_gives_none_and_defaults(tmp_path: Path) -> None:
    services = default_services(Paths(DATA_ROOT=tmp_path))
    assert services.config.chat_cap_usd is None
    assert services.config.chat_model == "claude-sonnet-5-5"
    assert services.config.stage2_model == "claude-sonnet-5-5"
    assert services.kb is not None and services.kb.passages()
    assert services.gateway is not None and services.store is not None


def test_cap_and_models_come_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAT_DAILY_CAP_USD", "0.5")
    monkeypatch.setenv("CHAT_MODEL", "chat-x")
    monkeypatch.setenv("STAGE2_MODEL", "stage-x")
    config = default_services(Paths(DATA_ROOT=tmp_path)).config
    assert config.chat_cap_usd == Decimal("0.5")
    assert (config.chat_model, config.stage2_model) == ("chat-x", "stage-x")


@pytest.mark.parametrize("bad", ["abc", "-1", "nan"])
def test_a_bad_cap_names_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    monkeypatch.setenv("CHAT_DAILY_CAP_USD", bad)
    with pytest.raises(ServicesUnavailable) as err:
        default_services(Paths(DATA_ROOT=tmp_path))
    assert "CHAT_DAILY_CAP_USD" in str(err.value) and err.value.var == "CHAT_DAILY_CAP_USD"


def test_a_temp_paths_routes_the_call_log_and_the_store(tmp_path: Path) -> None:
    paths = Paths(DATA_ROOT=tmp_path)
    services = default_services(paths)
    log = services.gateway._log  # type: ignore[union-attr]
    assert isinstance(log, DailyJsonlCallLog) and log.folder == tmp_path / "llm_calls"
    assert services.paths == paths
    assert services.store is not None and services.store._paths == paths  # type: ignore[attr-defined]


def test_the_user_header_wins_then_env_then_local() -> None:
    assert resolve_user("anna", {"UI_USER": "env"}) == "anna"
    assert resolve_user(None, {"UI_USER": "env"}) == "env"
    assert resolve_user("  ", {}) == "local"
    assert resolve_user("x" * 300, {}) == "x" * USER_MAX


def test_the_file_call_log_writes_one_clean_line_per_record(tmp_path: Path) -> None:
    log = DailyJsonlCallLog(tmp_path / "llm_calls")
    record = LlmCallRecord(
        run_id=uuid4(),
        stage="chat",
        provider="anthropic",
        model="m",
        prompt_name="chat",
        prompt_version="v1",
        status="ok",
        cost_usd=Decimal("0.01"),
        created_at=NOW,
    )
    log.write(record)
    log.write(record)
    files = list((tmp_path / "llm_calls").iterdir())
    assert [f.name for f in files] == ["2026-12-08.jsonl"]
    text = files[0].read_text(encoding="utf-8")
    rows = [json.loads(line) for line in text.splitlines()]
    assert len(rows) == 2 and rows[0]["stage"] == "chat" and rows[0]["cost_usd"] == "0.01"
    assert not any(word in text.lower() for word in ("api_key", "authorization", "sk-"))
    assert cost_today(Paths(DATA_ROOT=tmp_path), "chat", NOW) == Decimal("0.02")


# -- fail closed ----------------------------------------------------------------------------


def test_cost_today_without_a_file_is_zero_and_a_truncated_last_line_is_skipped(
    tmp_path: Path,
) -> None:
    paths = Paths(DATA_ROOT=tmp_path)
    assert cost_today(paths, "chat", NOW) == Decimal(0)
    folder = tmp_path / "llm_calls"
    folder.mkdir()
    (folder / "2026-12-08.jsonl").write_text(
        json.dumps({"stage": "chat", "cost_usd": "0.1"}) + '\n{"stage": "ch', encoding="utf-8"
    )
    assert cost_today(paths, "chat", NOW) == Decimal("0.1")


@pytest.mark.parametrize("kind", ["directory", "bytes"])
def test_an_unreadable_log_raises(tmp_path: Path, kind: str) -> None:
    folder = tmp_path / "llm_calls"
    folder.mkdir()
    target = folder / "2026-12-08.jsonl"
    if kind == "directory":
        target.mkdir()
    else:
        target.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(CostUnreadable):
        cost_today(Paths(DATA_ROOT=tmp_path), "chat", NOW)


def _chat_services(tmp_path: Path) -> Services:
    root = tmp_path / "data"
    shutil.copytree(UI_DATA / "snapshot", root / "snapshot")
    shutil.copytree(UI_DATA / "eval_memos", root / "eval_memos")
    paths = Paths(DATA_ROOT=root)
    return Services(
        store=FileStore(paths),
        paths=paths,
        now=lambda: NOW,
        gateway=Gateway({}, MemoryCallLog()),
        config=AppConfig(chat_cap_usd=Decimal("1.00")),
    )


def test_chat_is_refused_when_the_spend_log_is_unreadable(tmp_path: Path) -> None:
    services = _chat_services(tmp_path)
    (services.paths.DATA_ROOT / "llm_calls" / "2026-12-08.jsonl").mkdir(parents=True)  # type: ignore[union-attr]
    with pytest.raises(ChatRefused) as refused:
        ask(services, ChatSession.new(1001), "Vraag")
    assert refused.value.code == "cap_reached"
    assert "used up" in cap_state(services)


def test_chat_is_refused_without_paths_and_without_a_gateway(tmp_path: Path) -> None:
    services = _chat_services(tmp_path)
    services.paths = None
    with pytest.raises(ChatRefused) as no_paths:
        ask(services, ChatSession.new(1001), "Vraag")
    assert no_paths.value.code == "cap_reached"
    services = _chat_services(tmp_path / "second")
    services.gateway = None
    with pytest.raises(ChatRefused) as no_gateway:
        ask(services, ChatSession.new(1001), "Vraag")
    assert no_gateway.value.code == "unavailable"


def test_chat_is_refused_when_the_redaction_list_is_unreadable(tmp_path: Path) -> None:
    services = _chat_services(tmp_path)
    contacts = services.paths.SNAPSHOT / "tenders" / "1001" / "contacts.json"  # type: ignore[union-attr]
    contacts.write_text("{broken", encoding="utf-8")
    with pytest.raises(ChatRefused) as refused:
        ask(services, ChatSession.new(1001), "Vraag")
    assert refused.value.code == "redaction_unavailable"


def test_kb_folder_can_be_overridden_by_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "demo-kb"
    folder.mkdir()
    kb_text = (
        "\n".join(
            [
                "+++",
                'doc_slug = "demo-profile"',
                'doc_type = "profile"',
                'title = "Synthetic demo profile"',
                'language = "en"',
                "draft = false",
                "+++",
                "A synthetic profile for the public preview.",
            ]
        )
        + "\n"
    )
    (folder / "demo-profile.md").write_text(kb_text, encoding="utf-8")

    monkeypatch.setenv("KB_DIR", str(folder))

    services = default_services(Paths(DATA_ROOT=tmp_path / "runtime-data"))

    assert services.kb is not None
    assert [p.doc_slug for p in services.kb.passages()] == ["demo-profile"]


def test_store_mode_reads_ui_store() -> None:
    from app.services import store_mode

    assert store_mode({}) == "file"
    assert store_mode({"UI_STORE": "  "}) == "file"
    assert store_mode({"UI_STORE": "file"}) == "file"
    assert store_mode({"UI_STORE": "db"}) == "db"
    assert store_mode({"UI_STORE": "DB "}) == "db"
    with pytest.raises(ServicesUnavailable) as err:
        store_mode({"UI_STORE": "x"})
    assert err.value.var == "UI_STORE"


def test_db_mode_needs_a_database_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UI_STORE", "db")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr("llm.env.ENV_FILE", tmp_path / "absent.env")
    with pytest.raises(ServicesUnavailable) as err:
        default_services(Paths(DATA_ROOT=tmp_path))
    assert err.value.var == "DATABASE_URL"


def test_file_store_satisfies_the_ui_store_protocol(tmp_path: Path) -> None:
    from app.store import UiStore

    assert isinstance(FileStore(Paths(DATA_ROOT=tmp_path)), UiStore)
