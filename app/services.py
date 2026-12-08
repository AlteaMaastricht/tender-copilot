"""Application services injected into every page.

The ``Services`` dataclass is intentionally empty in U0; later steps (U1-U6) add fields.
``default_services`` raises ``ServicesUnavailable`` as a placeholder until U6 wires it up.
"""

from __future__ import annotations

from dataclasses import dataclass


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

    Fields are added in later steps (U1 through U6).  An empty dataclass is
    used here so that ``st.session_state["services"]`` has a stable type from
    the beginning of the build.
    """


def default_services() -> Services:
    """Build the default ``Services`` object from environment variables.

    Raises ``ServicesUnavailable`` until U6 wires up the real implementation.
    """
    raise ServicesUnavailable("CHAT_DAILY_CAP_USD")
