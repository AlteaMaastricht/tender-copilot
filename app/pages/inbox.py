"""Inbox page: one row per tender with a memo (plan U1)."""

from datetime import UTC, datetime
from pathlib import Path

import streamlit as st

from app.inbox import Order, View, badges, fit_text, ordered, visible, working_days_left
from app.safe_text import plain
from ingest.parsing import AMSTERDAM
from pipeline.memo_render import RECOMMENDATION_LABEL

VIEWS: dict[str, View] = {
    "To decide": "to_decide",
    "Decided": "decided",
    "Closed or cancelled": "closed_or_cancelled",
    "All": "all",
}
ORDERS: dict[str, Order] = {
    "Deadline": "deadline",
    "Fit, best case": "fit_best",
    "Fit, worst case": "fit_worst",
    "Newest memo": "newest",
}

st.title("Inbox")
services = st.session_state.get("services")
store = getattr(services, "store", None)
if store is None:
    st.info("No memo store is configured.")
    st.stop()

now = services.now() if getattr(services, "now", None) else datetime.now(UTC)
all_rows = store.inbox()
order = ORDERS[st.selectbox("Order", list(ORDERS), index=0)]

for tab, (_label, view) in zip(st.tabs(list(VIEWS)), VIEWS.items(), strict=True):
    with tab:
        rows = ordered(visible(all_rows, view, now), order)
        if not rows:
            st.caption("No tenders here.")
        for row in rows:
            with st.container(border=True):
                st.markdown(f"**{plain(row.title)}**  \n{plain(row.buyer_name)}")
                left = working_days_left(row.deadline_at, now)
                if row.deadline_at is None:
                    deadline = "unknown"
                else:
                    local = row.deadline_at.astimezone(AMSTERDAM)
                    deadline = local.strftime(
                        "%Y-%m-%d %H:%M" if row.deadline_has_time else "%Y-%m-%d"
                    )
                    deadline += (
                        " (closed)"
                        if left is not None and left < 0
                        else f" ({left} working days left)"
                    )
                st.markdown(
                    plain(
                        f"{RECOMMENDATION_LABEL.get(row.recommendation, row.recommendation)}"
                        f" | fit {fit_text(row)} | confidence {row.confidence}"
                        f" | deadline {deadline}"
                        f" | citations {row.citations_verified}/{row.citations_total}"
                    )
                )
                tags = badges(row, now)
                if row.memo_decision:
                    tags.append(f"memo {row.memo_decision}")
                if tags:
                    st.caption(plain(", ".join(tags)))
                st.page_link(
                    Path(__file__).resolve().with_name("memo.py"),
                    label=f"Open memo {row.tender_id}",
                    query_params={"tender": row.tender_id},
                )
