"""Tender Copilot – Streamlit entry point.

Navigation is defined here.  All logic lives in plain modules under ``app/``
that tests can import without a Streamlit runtime.

Rule: ``streamlit`` is imported only in this file and in ``app/pages/*.py``.
"""

from __future__ import annotations

from pathlib import Path

import streamlit as st

from app.services import ServicesUnavailable, default_services

st.set_page_config(page_title="Tender Copilot")

# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------
# Services are injected through st.session_state["services"] in tests.
# In production, default_services() builds them from the environment.
# ---------------------------------------------------------------------------

try:
    services = st.session_state.get("services") or default_services()
except ServicesUnavailable as exc:
    st.error(
        f"The application could not start because the environment variable "
        f"**{exc.var}** is not set.  "
        f"Set it in your `.env` file or the shell before starting the UI."
    )
    st.stop()

st.session_state["services"] = services

# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------

_PAGES = Path(__file__).resolve().parent / "pages"
inbox_page = st.Page(_PAGES / "inbox.py", title="Inbox", default=True)
memo_page = st.Page(_PAGES / "memo.py", title="Memo")
chat_page = st.Page(_PAGES / "chat.py", title="Chat")
contacts_page = st.Page(_PAGES / "contacts.py", title="Contacts")

pg = st.navigation([inbox_page, memo_page, chat_page, contacts_page])
pg.run()
