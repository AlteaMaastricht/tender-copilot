"""Application services injected into every page.

The ``Services`` dataclass gains fields in each step (U1-U6).
``default_services`` raises ``ServicesUnavailable`` as a placeholder until U6 wires it up.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from app.paths import Paths
from app.store import FileStore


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


@dataclass
class Services:
    """Container for all shared application services.

    U1 adds ``store`` and ``now``; U2 to U6 add more.  Tests inject fakes here.
    """

    store: FileStore | None = None
    paths: Paths | None = None
    user: Callable[[], str] = field(default=lambda: "local")
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))


def default_services() -> Services:
    """Build the default ``Services`` object from environment variables.

    Raises ``ServicesUnavailable`` until U6 wires up the real implementation.
    """
    raise ServicesUnavailable("CHAT_DAILY_CAP_USD")
