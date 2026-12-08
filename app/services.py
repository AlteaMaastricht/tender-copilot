"""Application services injected into every page.

The ``Services`` dataclass gains fields in each step (U1-U6).
``default_services`` raises ``ServicesUnavailable`` as a placeholder until U6 wires it up.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.paths import Paths
from app.store import FileStore
from llm.client import Gateway
from llm.prompts import PromptRef
from pipeline.prompt_specs import prompt_refs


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
    """Settings the pages read. U5 and U6 add the chat fields."""

    stage2_model: str = "claude-sonnet-5-5"


@dataclass
class Services:
    """Container for all shared application services.

    U1 adds ``store`` and ``now``; U4 adds ``gateway``, ``config`` and ``prompts``.
    Tests inject fakes here.
    """

    store: FileStore | None = None
    paths: Paths | None = None
    user: Callable[[], str] = field(default=lambda: "local")
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))
    gateway: Gateway | None = None
    config: AppConfig = field(default_factory=AppConfig)
    prompts: Mapping[str, PromptRef] = field(default_factory=prompt_refs)


def default_services() -> Services:
    """Build the default ``Services`` object from environment variables.

    Raises ``ServicesUnavailable`` until U6 wires up the real implementation.
    """
    raise ServicesUnavailable("CHAT_DAILY_CAP_USD")
