"""Texts shown on every page (plan UD0, APD21). Plain module: no Streamlit."""

from __future__ import annotations

TRANSPARENCY_NOTICE = (
    "SuitBid is an AI system. It screens public tenders and uses a language model to draft "
    "bid/no-bid memos and to answer questions about a tender, using the tender documents and "
    "Datalink's own evidence. It can be wrong: facts, scores and citations may be missing or "
    "incorrect, so check the cited pages before you decide. A person approves or rejects every "
    "memo, and nothing is written to the CRM before that approval."
)

DATA_SOURCE_LABEL = {
    "file": "Data source: files (demo mode)",
    "db": "Data source: database",
}
