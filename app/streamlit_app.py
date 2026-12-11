"""SuitBid – Streamlit entry point.

Navigation is defined here. All logic lives in plain modules under app/
that tests can import without a Streamlit runtime.

Rule: streamlit is imported only in this file and in app/pages/*.py.
"""

from __future__ import annotations

import os
from pathlib import Path

import streamlit as st

from app.notice import DATA_SOURCE_LABEL, TRANSPARENCY_NOTICE
from app.services import ServicesUnavailable, default_services, resolve_user
from app.store import DatabaseUnreachable

st.set_page_config(page_title="SuitBid")

st.title("SuitBid")

# Visible on every AI-generated page; it is deliberately not hidden in the footer.
st.info(TRANSPARENCY_NOTICE)
if os.getenv("DEMO_MODE", "").strip().lower() == "true":
    st.caption(
        "Public portfolio preview · Synthetic tender records and source excerpts only · "
        "No real buyer contacts, no live HubSpot connection · Demo changes are temporary."
    )

try:
    services = st.session_state.get("services") or default_services()
except ServicesUnavailable as exc:
    st.error(
        f"The application could not start: the environment variable **{exc.var}** "
        "is missing or invalid. Fix it in the deployment environment."
    )
    st.stop()

if "services" not in st.session_state:
    services.user = lambda: resolve_user(st.context.headers.get("X-Forwarded-User"))
st.session_state["services"] = services
st.caption(DATA_SOURCE_LABEL[services.mode])

_PAGES = Path(__file__).resolve().parent / "pages"
inbox_page = st.Page(_PAGES / "inbox.py", title="Inbox", default=True)
memo_page = st.Page(_PAGES / "memo.py", title="Memo")
chat_page = st.Page(_PAGES / "chat.py", title="Chat")
contacts_page = st.Page(_PAGES / "contacts.py", title="Contacts")

pg = st.navigation([inbox_page, memo_page, chat_page, contacts_page])
try:
    pg.run()
except DatabaseUnreachable:
    st.error("The database is not reachable.")
    st.stop()
