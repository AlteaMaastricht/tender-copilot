"""AppTest for the Streamlit entry point (step U0).

Tests that:
- Without services and without env variables the app shows a stub error message
  naming the missing env variable.
- The error message contains no path or secret value.
- No unhandled exception is raised.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
APP_ENTRY = ROOT / "app" / "streamlit_app.py"


def _get_app_test():
    """Import AppTest lazily so the module can be collected even if streamlit is absent."""
    from streamlit.testing.v1 import AppTest

    return AppTest


@pytest.fixture()
def app_test_cls():
    return _get_app_test()


def test_no_services_shows_stub_message(app_test_cls, monkeypatch) -> None:
    """With no services and no env vars, the app shows an informative message and stops."""
    # Remove any env var that might satisfy default_services() in a future step.
    for var in ("CHAT_DAILY_CAP_USD", "CHAT_MODEL", "STAGE2_MODEL", "UI_USER"):
        monkeypatch.delenv(var, raising=False)

    at = app_test_cls.from_file(str(APP_ENTRY))
    at.run()

    # No unhandled exception (the app caught ServicesUnavailable and called st.stop()).
    assert len(at.exception) == 0, f"Unhandled exception: {at.exception}"

    # There should be at least one error element from st.error().
    assert len(at.error) >= 1, "Expected at least one st.error element"

    message = at.error[0].value

    # The message names the missing variable.
    assert "CHAT_DAILY_CAP_USD" in message, (
        f"Expected missing var name in message, got: {message!r}"
    )


def test_error_message_contains_no_path_or_secret(app_test_cls, monkeypatch) -> None:
    """The error message must not leak filesystem paths or env-var values."""
    for var in ("CHAT_DAILY_CAP_USD", "CHAT_MODEL", "STAGE2_MODEL", "UI_USER"):
        monkeypatch.delenv(var, raising=False)

    at = app_test_cls.from_file(str(APP_ENTRY))
    at.run()

    assert len(at.error) >= 1
    message = at.error[0].value

    # Must not contain a path separator that would reveal the filesystem layout.
    # (The variable name may contain slashes only in edge cases – the standard names don't.)
    # We allow "/" in URLs in a hypothetical help link but not an absolute filesystem path.
    assert str(ROOT) not in message, f"Message must not contain the project root path: {message!r}"

    # Must not contain the value of any real env var that happens to be set.
    for var in ("APP_ANTHROPIC_API_KEY", "MISTRAL_API_KEY", "ANTHROPIC_API_KEY"):
        value = os.environ.get(var)
        if value:
            assert value not in message, (
                f"Message contains the value of {var}, which is a secret: {message!r}"
            )
