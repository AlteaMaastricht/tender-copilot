"""Application services injected into every page.

``default_services`` builds the real services from ``Paths`` and the environment (plan U6).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from app.call_log_jsonl import DailyJsonlCallLog
from app.paths import Paths, default_paths
from app.store import FileStore, UiStore
from llm.client import Gateway
from llm.prompts import PromptRef
from llm.providers import default_providers
from pipeline.prompt_specs import prompt_refs
from rag.kb import FileKb, KbError, load_kb


class ServicesUnavailable(Exception):
    """Raised when a required environment variable is absent or the service cannot start.

    Attributes
    ----------
    var:
        The name of the missing environment variable (never its value).
    """

    def __init__(self, var: str, problem: str | None = None) -> None:
        super().__init__(
            f"Environment variable {var!r}: {problem}."
            if problem
            else f"Required environment variable {var!r} is not set."
        )
        self.var = var


StoreMode = Literal["file", "db"]


class CostUnreadable(Exception):
    """The day's call log exists but cannot be read, so the spend is unknown (fail closed)."""


USER_MAX = 100
DEFAULT_MODEL = "claude-sonnet-5-5"
KB_FOLDER = Path(__file__).resolve().parent.parent / "kb"


def _kb_folder(env: Mapping[str, str]) -> Path:
    """Resolve the KB path; containers can point at their explicit mounted/copied folder."""
    configured = env.get("KB_DIR", "").strip()
    return Path(configured).expanduser() if configured else KB_FOLDER


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Settings the pages read. ``chat_cap_usd`` has no default: ``None`` means chat is off."""

    stage2_model: str = "claude-sonnet-5-5"
    chat_model: str = "claude-sonnet-5-5"
    chat_cap_usd: Decimal | None = None


def cost_today(paths: Paths, stage: str, now: datetime) -> Decimal:
    """Sum ``cost_usd + failed_send_estimate_usd`` of one stage in today's (UTC) call log.

    No file means no spend. A file that exists but cannot be read raises ``CostUnreadable``.
    A line that is not valid JSON (for example a truncated last line) is skipped.
    """
    day = now.astimezone(UTC).date().isoformat()
    path = paths.DATA_ROOT / "llm_calls" / f"{day}.jsonl"
    total = Decimal(0)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return total
    except (OSError, ValueError) as exc:
        raise CostUnreadable(path.name) from exc
    for line in lines:
        try:
            row = json.loads(line)
            if row.get("stage") == stage:
                total += Decimal(str(row.get("cost_usd", 0)))
                total += Decimal(str(row.get("failed_send_estimate_usd", 0)))
        except (ValueError, AttributeError, InvalidOperation):
            continue
    return total


@dataclass
class Services:
    """Container for all shared application services.

    U1 adds ``store`` and ``now``; U4 adds ``gateway``, ``config`` and ``prompts``; U5 adds ``kb``.
    Tests inject fakes here.
    """

    store: UiStore | None = None
    mode: StoreMode = "file"
    paths: Paths | None = None
    user: Callable[[], str] = field(default=lambda: "local")
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    gateway: Gateway | None = None
    config: AppConfig = field(default_factory=AppConfig)
    prompts: Mapping[str, PromptRef] = field(default_factory=prompt_refs)
    kb: FileKb | None = None

    def cost_today(self, stage: str) -> Decimal:
        if self.paths is None:
            raise CostUnreadable("no paths")
        return cost_today(self.paths, stage, self.now())

    def chat_cost_today(self) -> Decimal:
        return self.cost_today("chat")


def resolve_user(header: str | None, env: Mapping[str, str] | None = None) -> str:
    """Who is acting: the ``X-Forwarded-User`` header, else env ``UI_USER``, else ``"local"``."""
    env = os.environ if env is None else env
    name = (header or "").strip() or env.get("UI_USER", "").strip() or "local"
    return name[:USER_MAX]


_CAP_PROBLEM = "must be a number of dollars such as 0.50"


def _cap(env: Mapping[str, str]) -> Decimal | None:
    raw = env.get("CHAT_DAILY_CAP_USD", "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ServicesUnavailable("CHAT_DAILY_CAP_USD", _CAP_PROBLEM) from None
    if not value.is_finite() or value < 0:
        raise ServicesUnavailable("CHAT_DAILY_CAP_USD", _CAP_PROBLEM)
    return value


def store_mode(env: Mapping[str, str]) -> StoreMode:
    """Read ``UI_STORE``: unset or blank means file; only ``file`` and ``db`` are valid."""
    raw = env.get("UI_STORE", "").strip().lower()
    if raw in ("", "file"):
        return "file"
    if raw == "db":
        return "db"
    raise ServicesUnavailable("UI_STORE", "must be file or db")


def default_services(paths: Paths | None = None) -> Services:
    """Build the real ``Services``: file store, gateway with a file call log, config from env.

    ``paths`` defaults to ``default_paths()``; the gateway, the store and the call log all come
    from it. The provider reads its key from the environment on first use.
    """
    paths = paths or default_paths()
    env = os.environ
    mode = store_mode(env)
    config = AppConfig(
        stage2_model=env.get("STAGE2_MODEL") or DEFAULT_MODEL,
        chat_model=env.get("CHAT_MODEL") or DEFAULT_MODEL,
        chat_cap_usd=_cap(env),
    )
    try:
        kb = load_kb(_kb_folder(env))
    except (KbError, OSError):
        raise ServicesUnavailable("kb", "the company knowledge base could not be loaded") from None
    gateway = Gateway(default_providers(), DailyJsonlCallLog(paths.DATA_ROOT / "llm_calls"))
    if mode == "db":
        from app.store_db import open_db_store  # lazy: store_db imports this module

        store: UiStore = open_db_store(env)
    else:
        store = FileStore(paths)
    return Services(
        store=store,
        mode=mode,
        paths=paths,
        user=lambda: resolve_user(None),
        gateway=gateway,
        config=config,
        kb=kb,
    )
