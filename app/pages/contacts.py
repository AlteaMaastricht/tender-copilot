"""Contacts page: the buyer's contact rows, only for an approved memo (plan U6, UI8).

No cache, no session state, no download button. Personal data is read on every run.
"""

import streamlit as st

from app.contacts_view import contacts_for_approved_memo

st.title("Contacts")
services = st.session_state.get("services")
paths = getattr(services, "paths", None)
raw = st.query_params.get("tender")
tender_id = int(raw) if isinstance(raw, str) and raw.isdigit() else None
if paths is None or tender_id is None:
    st.info("Open the contacts from the memo of an approved tender.")
    st.stop()

rows = contacts_for_approved_memo(paths, tender_id)
if not rows:
    st.info("Contacts are shown only for an approved memo.")
    st.stop()

st.dataframe(
    [
        {
            "Organisation": r.org_name or "",
            "Contact": r.contact_name or "",
            "Email": r.email or "",
            "Phone": r.phone or "",
            "Role": r.role or "",
        }
        for r in rows
    ],
    hide_index=True,
)
st.caption(
    "Personal data of the buyer's staff. Use it only for this tender. "
    "Deleted after the deadline plus 6 months."
)
