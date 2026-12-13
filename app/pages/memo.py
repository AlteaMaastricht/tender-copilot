"""Memo page: structured memo, citation panel and decision form (plan U3, UI7)."""

from datetime import UTC, datetime
from pathlib import Path

import streamlit as st
from streamlit.errors import StreamlitPageNotFoundError

from app.approvals import DecisionRefused, DryRunNotWritten, decide
from app.chat import DB_MODE_TEXT
from app.human import (
    RATIONALE_MAX,
    RescoreRefused,
    ScoresInvalid,
    editable,
    read_human_scores,
    save_and_rescore,
    scores_pending,
)
from app.memo_view import (
    AWARD_HEADERS,
    COMMITMENT_HEADERS,
    DEADLINE_HEADERS,
    FIT_HEADERS,
    KNOCKOUT_HEADERS,
    QUESTION_HEADERS,
    REFUSAL_TEXT,
    RISK_HEADERS,
    ContactsUnreadable,
    citation_views,
    load_memo,
    redactor_for,
    refusal_code,
    sections,
)
from app.safe_text import plain, safe_url
from app.store import ApprovalRecord
from crm.http import CrmHttp, hubspot_token
from crm.hubspot import HubSpot, SyncOutcome, sync_approval
from ingest.parsing import AMSTERDAM
from llm.env import read_key
from llm.redact import Redactor
from pipeline.memo_input import HumanScores


def _table(headers: tuple[str, ...], rows) -> None:
    if rows:
        st.dataframe([dict(zip(headers, row, strict=True)) for row in rows], hide_index=True)
    else:
        st.caption("None.")


def _int_param(name: str) -> int | None:
    raw = st.query_params.get(name)
    return int(raw) if isinstance(raw, str) and raw.isdigit() else None


def _decision_lines(approvals: list[ApprovalRecord]) -> None:
    for a in approvals:
        when = a.decided_at.astimezone(AMSTERDAM).strftime("%Y-%m-%d %H:%M")
        st.markdown(
            plain(
                f"Version {a.memo_version}: {a.decision} by {a.decided_by} at {when}"
                f" (CRM status: {a.crm_status})"
            )
        )
        if a.comment:
            st.markdown(plain(a.comment))


st.title("Memo")
services = st.session_state.get("services")
store = getattr(services, "store", None)
tender_id = _int_param("tender")
if store is None or tender_id is None:
    st.info("Open a memo from the inbox.")
    st.stop()

paths = services.paths
now = services.now() if getattr(services, "now", None) else datetime.now(UTC)
version = _int_param("version")
record = store.memo(tender_id, version)
if record is None:
    st.warning("No memo found for this tender.")
    st.stop()

display = store.tender_display(tender_id)
versions = store.versions(tender_id)
approvals = store.approvals_for_tender(tender_id)

# -- header -------------------------------------------------------------------------------
title = display.title if display else ""
st.subheader(plain(title))
if display:
    st.markdown(plain(display.buyer_name))
tenderned_url = safe_url(display.tenderned_url if display else None)
if tenderned_url:
    st.link_button("Open on TenderNed", tenderned_url)
if any(a.decision == "approved" for a in approvals):
    try:
        st.page_link(
            Path(__file__).resolve().with_name("contacts.py"),
            label="Contacts",
            query_params={"tender": tender_id},
        )
    except StreamlitPageNotFoundError:  # the page is not registered (page run on its own)
        st.caption("Contacts: open the Contacts page from the menu.")
numbers = sorted((v.version for v in versions), reverse=True)
st.caption(f"Version {record.version} of {len(numbers)} (newest first: {numbers})")
for number in numbers:
    if number != record.version and st.button(
        f"Show version {number} (read-only)", key=f"v{number}"
    ):
        st.query_params["version"] = str(number)
        st.rerun()
if not record.is_current:
    st.warning("This is an older version. It is read-only.")

tags: list[str] = []
if record.tender_status != "memo_ready":
    tags.append("re-analysis pending")
if record.documents_access != "tenderned":
    tags.append("documents not accessible")
if record.is_cancelled:
    tags.append("cancelled")
if record.deadline_at is not None and record.deadline_at <= now:
    tags.append("closed")
if tags:
    st.caption(plain(", ".join(tags)))
if record.documents_access != "tenderned":
    st.warning("The tender documents are not accessible; this memo rests on the notice only.")
    buyer_url = safe_url(record.documents_url)
    if buyer_url:
        st.link_button("Open the buyer platform", buyer_url)

memo = load_memo(record)
if memo is None:
    st.warning(
        "This memo no longer matches the current schema. The stored Markdown is shown as text."
    )
    st.text(record.rendered_md)
else:
    s = sections(memo, now)
    st.header("1. Advice")
    st.markdown(f"**{plain(s.label)}**  \n{plain(s.reason)}")
    for reason in s.reasons:
        st.markdown(f"- {plain(reason)}")
    for condition in s.conditions:
        st.markdown(f"- Condition: {plain(condition)}")
    st.markdown(plain(f"Confidence: {s.confidence}. Fit: {s.fit_text}"))
    st.markdown(plain(memo.summary))

    st.header("2. Deadlines")
    _table(DEADLINE_HEADERS, s.deadlines)
    if s.working_days_left is not None:
        left = s.working_days_left
        st.caption("Closed." if left < 0 else f"{left} working days left.")

    st.header("3. Fit")
    _table(FIT_HEADERS, s.fit)
    st.header("4. Knock-out requirements")
    _table(KNOCKOUT_HEADERS, s.knockouts)
    if s.commitments:
        st.header("4b. Commitments: check you can deliver this")
        _table(COMMITMENT_HEADERS, s.commitments)
    st.header("5. Award criteria")
    st.markdown(plain(f"Award basis: {s.award_basis}"))
    _table(AWARD_HEADERS, s.awards)
    if s.price_quality_tradeoff:
        st.markdown(plain(f"Quality versus price: {s.price_quality_tradeoff}"))
    st.header("6. Risks")
    _table(RISK_HEADERS, s.risks)
    st.header("7. Questions for the Nota van Inlichtingen")
    _table(QUESTION_HEADERS, s.questions)
    if s.limitations:
        st.header("Limitations")
        for sentence in s.limitations:
            st.markdown(f"- {plain(sentence)}")

    st.header("Citations")
    try:
        redactor, show_text = redactor_for(services, tender_id), True
    except ContactsUnreadable:  # names unknown: do not show page text
        redactor, show_text = Redactor([]), False
        st.warning("The contact list of this tender cannot be read, so page text is hidden.")
    for view in citation_views(memo, store.docs(tender_id), redactor, show_text=show_text):
        with st.expander(plain(f"{view.tag} {view.quote[:60]}")):
            st.markdown(plain(f"Source: {view.tag}"))
            st.text(view.quote)
            st.markdown(plain(f"Stored flag: {view.stored_verified}. Re-check: {view.recheck}"))
            if view.differs:
                st.warning("Verification differs from when the memo was built.")
            if view.page_text is not None:
                st.text(view.page_text)
            else:
                st.caption("The page text is not available.")

# -- CRM helpers --------------------------------------------------------------------------


def _make_hubspot() -> HubSpot | None:
    """Create a HubSpot client from the token at call time, or None when unset."""
    token = hubspot_token()
    if token is None:
        return None
    return HubSpot(CrmHttp(token))


def _crm_store_for_services(svc):  # noqa: ANN001, ANN201
    """Return a PgCrmStore for the current db-mode services, or None.

    Uses the ``crm_store_for`` factory in ``app/store_db.py`` so that this
    page does not import ``db/crm_store.py`` directly.
    """
    if getattr(svc, "mode", "file") != "db":
        return None
    store_ = getattr(svc, "store", None)
    if store_ is None:
        return None
    try:
        from app.store_db import crm_store_for  # noqa: PLC0415

        return crm_store_for(store_)
    except Exception:  # noqa: BLE001
        return None


def _show_crm_outcome(outcome: SyncOutcome | None, crm_store, approval_id: int | None) -> None:  # noqa: ANN001
    """Render the CRM sync outcome as an st.info / st.success / st.warning / st.error."""
    if outcome is None:
        return
    # Try to load the deal id from the store (best-effort; display only).
    deal_id = ""
    if crm_store is not None and approval_id is not None:
        try:
            item = crm_store.load(approval_id)
            if item is not None and item.crm_deal_id:
                deal_id = item.crm_deal_id
        except Exception:  # noqa: BLE001
            pass

    if outcome == SyncOutcome.CREATED:
        st.success(plain(f"Deal created in HubSpot: {deal_id}"))
    elif outcome == SyncOutcome.RECOVERED:
        st.success(plain(f"Deal already exists in HubSpot: {deal_id}"))
    elif outcome == SyncOutcome.ALREADY_CREATED:
        st.info(plain(f"Deal already in HubSpot: {deal_id}"))
    elif outcome == SyncOutcome.NOT_CONFIGURED:
        st.info("CRM not configured (HUBSPOT_TOKEN not set)")
    elif outcome == SyncOutcome.FAILED:
        st.error("HubSpot sync failed — use the retry button")
    elif outcome == SyncOutcome.NOT_APPLICABLE:
        st.info("No HubSpot deal needed")
    elif outcome == SyncOutcome.BUSY:
        st.warning("Another sync in progress — try again")


# -- decision -----------------------------------------------------------------------------
st.header("Decision")
notice = st.session_state.pop("decision_notice", None)
if notice:
    {"success": st.success, "warning": st.warning, "error": st.error}[notice[0]](notice[1])

# CRM state keys (per-tender so they survive version switches on the same page).
_crm_outcome_key = f"crm_outcome_{tender_id}"
_crm_appr_id_key = f"crm_appr_id_{tender_id}"
_crm_retry_key = f"crm_retry_{tender_id}"

# Show CRM outcome stored from the last decide() call (popped so it shows only once).
_crm_outcome: SyncOutcome | None = st.session_state.pop(_crm_outcome_key, None)
_crm_approval_id: int | None = st.session_state.get(_crm_appr_id_key)
_crm_store_disp = _crm_store_for_services(services)
if _crm_outcome is not None:
    _show_crm_outcome(_crm_outcome, _crm_store_disp, _crm_approval_id)

_decision_lines(approvals)
recommendation = str(record.content.get("recommendation", ""))
decided_here = any(a.memo_sha256 == record.memo_sha256 for a in approvals)
reason_approve = refusal_code(record, approvals, now, "approved")
reason_reject = refusal_code(record, approvals, now, "rejected")

# Retry HubSpot sync button (db mode, last outcome was FAILED).
_retry_approval_id: int | None = st.session_state.get(_crm_retry_key)
if (
    services.mode == "db"
    and _retry_approval_id is not None
    and st.button("Retry HubSpot sync", key=f"crm_retry_btn_{tender_id}")
):
    _hs_retry = _make_hubspot()
    _cs_retry = _crm_store_for_services(services)
    if _cs_retry is not None:
        _domain_retry = read_key("DEPLOY_DOMAIN")
        _retry_outcome = sync_approval(
            _retry_approval_id, store=_cs_retry, hubspot=_hs_retry, domain=_domain_retry
        )
        st.session_state[_crm_outcome_key] = _retry_outcome
        st.session_state[_crm_appr_id_key] = _retry_approval_id
        if _retry_outcome != SyncOutcome.FAILED:
            # Clear the retry state once it no longer fails.
            st.session_state.pop(_crm_retry_key, None)
        st.rerun()

if decided_here:
    st.caption("This memo has been decided. A decision cannot be changed here.")
else:
    with st.form("decision"):
        comment = st.text_area("Comment (required for a rejection, or approving a no-bid)")
        approve = st.form_submit_button("Approve (bid)", disabled=reason_approve is not None)
        reject = st.form_submit_button("Reject (no bid)", disabled=reason_reject is not None)
    for code in dict.fromkeys(c for c in (reason_approve, reason_reject) if c):
        st.caption(plain(REFUSAL_TEXT[code]))
    if approve or reject:
        _crm_store = _crm_store_for_services(services) if services.mode == "db" else None
        _hubspot = _make_hubspot() if services.mode == "db" else None
        _domain = read_key("DEPLOY_DOMAIN") if services.mode == "db" else None
        try:
            _record, _new_appr_id = decide(
                store,
                paths,
                tender_id,
                record.version,
                "approved" if approve else "rejected",
                user=services.user(),
                comment=comment,
                now=now,
            )
        except DryRunNotWritten:
            st.session_state["decision_notice"] = (
                "warning",
                "The decision is recorded, but the CRM dry run is missing. "
                "The CRM status stays pending.",
            )
        except DecisionRefused as refused:
            st.session_state["decision_notice"] = (
                "error",
                REFUSAL_TEXT.get(refused.code, "The decision was refused."),
            )
        else:
            st.session_state["decision_notice"] = ("success", "Decision recorded.")
            # CRM sync: separate try/except so the approval row is always saved (CR7).
            # The page (not decide()) calls sync_approval so that app/approvals.py
            # does not import crm.
            _sync_outcome: SyncOutcome | None = None
            if services.mode == "db" and _new_appr_id is not None and _crm_store is not None:
                try:
                    _sync_outcome = sync_approval(
                        _new_appr_id,
                        store=_crm_store,
                        hubspot=_hubspot,
                        domain=_domain,
                    )
                except Exception as _exc:  # noqa: BLE001
                    import sys as _sys

                    print(
                        f"sync_approval unexpected error: {type(_exc).__name__}",
                        file=_sys.stderr,
                    )
                    _sync_outcome = SyncOutcome.FAILED
            if _sync_outcome is not None:
                st.session_state[_crm_outcome_key] = _sync_outcome
                if _new_appr_id is not None:
                    st.session_state[_crm_appr_id_key] = _new_appr_id
                    if _sync_outcome == SyncOutcome.FAILED:
                        st.session_state[_crm_retry_key] = _new_appr_id
        st.rerun()

# -- human scores -------------------------------------------------------------------------
_DIMENSIONS = (
    ("win_probability", "Win probability"),
    ("commercial", "Commercial"),
    ("strategic_value", "Strategic value"),
)
_NOT_SCORED = "not scored"
_RESCORE_TEXT = {
    "locked": "The scores can no longer be changed: the memo is decided, cancelled or not current.",
    "reanalysis_pending": "The tender needs a new analysis before it can be re-scored.",
    "inputs_changed": "The analysis files changed after this memo was written. Run it again.",
    "database_mode": "Human scores are not available in database mode.",
}


def _rescore(scores: HumanScores) -> None:
    try:
        number = save_and_rescore(services, tender_id, scores)
    except RescoreRefused as refused:
        st.session_state["scores_notice"] = ("error", _RESCORE_TEXT[refused.code])
    except ScoresInvalid as invalid:
        st.session_state["scores_notice"] = ("error", plain(str(invalid)))
    except Exception:  # noqa: BLE001 - shown by type only; the text may hold tender text
        st.session_state["scores_notice"] = (
            "warning",
            "The memo was not updated. Try again.",
        )
    else:
        st.session_state["scores_notice"] = ("success", f"Scores saved. New memo version {number}.")
    st.rerun()


approved_tender = any(a.decision == "approved" for a in approvals)
decided_memo = any(a.memo_sha256 == record.memo_sha256 for a in approvals)
if services.mode == "db":
    st.caption(DB_MODE_TEXT)
elif memo is not None and editable(record, approved_tender, decided_memo):
    st.header("Human scores")
    scores_notice = st.session_state.pop("scores_notice", None)
    if scores_notice:
        {"success": st.success, "warning": st.warning, "error": st.error}[scores_notice[0]](
            scores_notice[1]
        )
    saved = read_human_scores(paths, tender_id)
    if scores_pending(paths, store, tender_id) and saved is not None:
        st.warning("Human scores saved, memo not updated")
        if st.button("Re-score", key="rescore"):
            _rescore(saved.scores())
    options = [_NOT_SCORED, 1, 2, 3, 4, 5]
    with st.form("human_scores"):
        chosen: dict[str, int | None] = {}
        reasons: dict[str, str] = {}
        for name, label in _DIMENSIONS:
            current = getattr(saved, name, None) if saved else None
            pick = st.selectbox(
                label,
                options,
                index=options.index(current) if current in options else 0,
                key=f"score_{name}",
            )
            chosen[name] = None if pick == _NOT_SCORED else int(pick)
            reasons[name] = st.text_area(
                f"{label}: rationale",
                value=(saved.rationale.get(name, "") if saved else ""),
                max_chars=RATIONALE_MAX,
                key=f"rationale_{name}",
            )
        submitted = st.form_submit_button("Save scores and re-score")
    if submitted:
        _rescore(
            HumanScores(
                win_probability=chosen["win_probability"],
                commercial=chosen["commercial"],
                strategic_value=chosen["strategic_value"],
                rationale={k: v for k, v in reasons.items() if v},
            )
        )

if record.rendered_md:
    st.download_button(
        "Download memo (Markdown)",
        record.rendered_md,
        file_name=f"memo_{tender_id}_v{record.version}.md",
        mime="text/markdown",
    )
