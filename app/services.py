"""Application services injected into every page.

The ``Services`` dataclass gains fields in each step (U1-U6).
``default_services`` raises ``ServicesUnavailable`` as a placeholder until U6 wires it up.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from app.paths import Paths
from app.store import FileStore
from llm.client import Gateway
from llm.prompts import PromptRef
from pipeline.prompt_specs import prompt_refs
from rag.kb import FileKb


class ServicesUnavailable(Exception):
    """Raised when a required environment variable is absent or the service cannot start.

    Attributes
    ----------
    var:
        The name of the missing environment variable (never its value).
    """

    def __init__(self, var: str) -> None:
        super().__init__(f"Required environment variable {var!r} is not set.")
        self.var = var


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Settings the pages read. ``chat_cap_usd`` has no default: ``None`` means chat is off."""

    stage2_model: str = "claude-sonnet-5-5"
    chat_model: str = "claude-sonnet-5-5"
    chat_cap_usd: Decimal | None = None


def cost_today(paths: Paths, stage: str, now: datetime) -> Decimal:
    """Sum ``cost_usd + failed_send_estimate_usd`` of one stage in today's (UTC) call log."""
    day = now.astimezone(UTC).date().isoformat()
    path = paths.DATA_ROOT / "llm_calls" / f"{day}.jsonl"
    total = Decimal(0)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return total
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

    store: FileStore | None = None
    paths: Paths | None = None
    user: Callable[[], str] = field(default=lambda: "local")
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    gateway: Gateway | None = None
    config: AppConfig = field(default_factory=AppConfig)
    prompts: Mapping[str, PromptRef] = field(default_factory=prompt_refs)
    kb: FileKb | None = None

    def cost_today(self, stage: str) -> Decimal:
        if self.paths is None:
            return Decimal(0)
        return cost_today(self.paths, stage, self.now())

    def chat_cost_today(self) -> Decimal:
        return self.cost_today("chat")


def default_services() -> Services:
    """Build the default ``Services`` object from environment variables.

    Raises ``ServicesUnavailable`` until U6 wires up the real implementation.
    """
    raise ServicesUnavailable("CHAT_DAILY_CAP_USD")
