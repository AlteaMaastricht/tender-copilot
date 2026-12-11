"""Chat page: questions about one tender, answers with verified citations (plan U5)."""

import streamlit as st

from app.chat import DB_MODE_TEXT, REFUSAL_TEXT, ChatRefused, ChatSession, ChatShown, ask, cap_state
from app.safe_text import plain


def _int_param(name: str) -> int | None:
    raw = st.query_params.get(name)
    return int(raw) if isinstance(raw, str) and raw.isdigit() else None


def _render(item: ChatShown) -> None:
    with st.chat_message("user"):
        st.text(item.question)
    with st.chat_message("assistant"):
        st.markdown(plain(item.text))
        for line in item.citations:
            st.markdown(plain(f"{line.source} {line.quote}"))
        for line in item.kb_lines:
            st.markdown(plain(line))
        st.caption(f"Cost of this question: USD {item.cost_usd:.4f}")


st.title("Chat")
services = st.session_state.get("services")
store = getattr(services, "store", None)
tender_id = _int_param("tender")
if store is None or tender_id is None:
    st.info("Open the chat from a memo.")
    st.stop()

if services.mode == "db":
    st.info(DB_MODE_TEXT)
    st.stop()

sessions = st.session_state.setdefault("chat_sessions", {})
session = sessions.get(tender_id)
if session is None:
    session = sessions[tender_id] = ChatSession.new(tender_id)

st.caption(plain(cap_state(services)))
for item in session.shown:
    _render(item)

question = st.chat_input("Ask about this tender", max_chars=2_000)
st.caption("Answers cite the tender documents; unverified citations are marked.")
if question is not None:
    # st.chat_input returns the value only on the run that submits it, so a rerun is idempotent.
    try:
        _render(ask(services, session, question))
    except ChatRefused as refusal:
        st.warning(REFUSAL_TEXT[refusal.code])
