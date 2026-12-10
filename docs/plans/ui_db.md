# Plan: Streamlit UI on the database (queue 16b)

Status: plan, 10 Dec 2026, decided by the decider as Arthur's proxy (APD21). Nothing in this file is built. It extends docs/plans/ui.md (the file-based UI, built in entry 16) and does not replace it.

Read first: CLAUDE.md; docs/ARCHITECTURE.md 2.1, 2.7, 2.8, 3; docs/DECISIONS.md APD7, APD8, APD8a, APD10, APD14, APD16, APD21; docs/plans/ui.md (rules 1–9, U1–U3, U6); docs/plans/database.md (rules 1–5, B6, B8, B9).

## 0. Scope

Entry 16b: "the Streamlit UI reads tenders, memos and approvals from the database through db/ instead of files; approve/reject writes an approvals row; the file-based mode stays available as a fallback flag for the demo. The UI shows an EU AI Act transparency notice. Tests for the approval write path against the test database."

| Part | Module | Status today |
|---|---|---|
| Transparency notice, data-source caption | app/notice.py, app/streamlit_app.py | an st.info text without the CRM sentence |
| Store protocol and mode flag | app/store.py (UiStore), app/services.py (UI_STORE) | FileStore only |
| Database read queries for the UI | db/ui_store.py | missing |
| Contacts queries | db/contacts.py | missing (database.md B6 planned TenderStore.contact_rows) |
| Approvals write | db/approvals.py | missing |
| Database store adapter | app/store_db.py (DbStore) | missing |
| Approval write path, both modes | app/approvals.py, app/crm_dry_run.py | file mode only |

In scope for database mode: inbox, memo view with the citation panel, versions, approve/reject, the CRM dry run, and the contacts page of an approved tender.

Not in scope for database mode (entry 13): chat and human scores/re-scoring. Both need the database search index and TenderStore.save_memo (database.md B5, B6, search.md S6–S8). In database mode they are switched off with a sentence, and database mode makes no model calls.

Not in scope: filling the database (B4–B6, entry 13), connecting to DATABASE_URL (APD8), HubSpot (entry 17), the Render preview (APD19 pending; untouched).

What fills the tables: nothing in 16b. Tests seed a throwaway test schema with tests/db_seed.py (synthetic tenders, memo content from tests/fixtures/ui_data/eval_memos/1001–1003, documents, pages and planted contacts). On real data the tables are filled by entry 13.

### Fixed rules for every step

1. All SQL lives in db/. app/ never imports sqlalchemy or psycopg. app/ imports from db/ only in app/store_db.py (amends ui.md rule 2). db/ never imports app/.
2. The flag: UI_STORE, read once in app/services.default_services. Unset or blank means "file"; "file" or "db" are the only valid values; anything else raises ServicesUnavailable("UI_STORE", "must be file or db"). Database mode reads its URL with db.engine.database_url("DATABASE_URL") inside app/store_db.open_db_store. Unset means ServicesUnavailable("DATABASE_URL"), naming the variable and never the value. There is no automatic fallback from database to files: a database error shows "The database is not reachable" and stops the page. The UI never shows file data under a database label.
3. Contacts (APD14/UI8, database.md rule 2). SQL that names contacts exists only in db/contacts.py (contact_rows, approved_contacts) and db/retention.py (purge_contacts). contact_rows returns org_name and contact_name only, for Redactor.from_contacts. The names never leave the Redactor, are never shown and are never sent. approved_contacts returns rows only when, in the same statement, an approvals row with decision 'approved' exists for a memo of that tender. No contact value goes into session_state, an st.cache_*, a log line, an error message, a model call or a tool result.
4. Database mode makes no model calls. app/chat.ask raises ChatRefused("chat_off") and app/human.save_and_rescore raises RescoreRefused("database_mode") when services.mode == "db". The pages show "Chat and human scores are available in file mode until the daily job fills the database (entry 13)."
5. The refusal rules of UI2 exist once, in a pure function in app/approvals.py, used by both modes.
6. The CRM stays a dry run (entry 17 builds HubSpot). No crm/ import in app/.
7. Untrusted-text rules (ui.md rule 5) apply unchanged to database content.
8. Tests that need Postgres carry the db marker and use the pg_engine/clean_db fixtures (TEST_DATABASE_URL, a database ending in _test). No test uses DATABASE_URL.
9. Done means for every step: make test (with TEST_DATABASE_URL set) passes and make lint is clean. File-mode behaviour and its tests are unchanged.

## 1. Dependencies

None. sqlalchemy, psycopg and pgvector are already locked (entry 12).

## 2. Decisions (APD21)

| # | Question | Decision |
|---|---|---|
| UD-a | Separate plan or a section in ui.md | Separate plan; ui.md gets a one-line amendment to rule 2 |
| UD-b | Fallback | An explicit flag, default file; no silent fallback |
| UD-c | What 16b builds in db/ | Read-only UI queries, one locked approvals insert, two contacts queries; no B4–B6 contract |
| UD-d | Memo identity in database mode | tender_id = tenders.id; memo_sha256 = sha256 of json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False) |
| UD-e | Race control in database mode | SELECT … FOR UPDATE on the tenders row inside the decision transaction; unique approvals(memo_id) as backstop |
| UD-f | CRM in database mode | crm_status pending/not_applicable; dry-run JSON at data/crm_dry_run/db/<tenders.id>.json |
| UD-g | Chat and re-scoring in database mode | Off until entry 13 |
| UD-h | Transparency notice | One constant, shown on every page, text below |

## 3. Build steps

### UD0. Notice, store protocol, mode flag

**Files.**
- app/notice.py (plain module, no Streamlit):
  - TRANSPARENCY_NOTICE = "SuitBid is an AI system. It screens public tenders and uses a language model to draft bid/no-bid memos and to answer questions about a tender, using the tender documents and Datalink's own evidence. It can be wrong: facts, scores and citations may be missing or incorrect, so check the cited pages before you decide. A person approves or rejects every memo, and nothing is written to the CRM before that approval."
  - DATA_SOURCE_LABEL = {"file": "Data source: files (demo mode)", "db": "Data source: database"}
- app/streamlit_app.py: st.info(TRANSPARENCY_NOTICE) replaces the inline text in the same place (before services and navigation, so every page shows it, error pages included). After services resolve: st.caption(DATA_SOURCE_LABEL[services.mode]). The DEMO_MODE caption is unchanged.
- app/store.py: class UiStore(Protocol) with inbox(), memo(tender_id, version=None), current_version(tender_id), versions(tender_id), tender_display(tender_id), docs(tender_id) (returns an object with pages(document_id) -> Sequence[PageText], the memo_view.PagesView shape), approvals_for_tender(tender_id). FileStore is unchanged and satisfies it. ApprovalRecord.crm_status widens to Literal["pending", "not_applicable", "created", "failed"]; file mode still writes only the first two.
- app/services.py: StoreMode = Literal["file", "db"]; store_mode(env) per rule 2; Services gets mode: StoreMode = "file" and store: UiStore | None. In UD0, mode "db" raises ServicesUnavailable("UI_STORE", "database mode is not built yet"); UD2 replaces this.
- .env.example: UI_STORE= (name only).

**Tests** (tests/test_ui_notice.py, tests/test_services.py additions):
- TRANSPARENCY_NOTICE contains "AI system", "draft", "can be wrong", "approves", "CRM".
- AppTest of the entry file: without services the notice is shown before the startup error. With injected file services, the notice and "Data source: files (demo mode)" are shown on the inbox, memo, chat and contacts pages.
- store_mode: unset → file; "db" → db; "DB " → db (stripped, lower-cased); "x" → ServicesUnavailable naming UI_STORE.
- isinstance(FileStore(paths), UiStore) with runtime_checkable.

**Done when.** Tests pass; file mode unchanged.

### UD1. Database queries: UI reads and contacts

**Files.**
- db/ui_store.py: frozen dataclasses TenderView (id, title, buyer_name, status, is_cancelled, deadline_at, deadline_has_time, documents_access, documents_url, tenderned_id), MemoRow (id, tender_id, version, is_current, created_at, content, rendered_md, recommendation, fit_score, fit_score_min, fit_score_max, citations_total, citations_verified, prompt_version, model), ApprovalRow (id, memo_id, tender_id, memo_version, recommendation, decision, decided_by, comment, decided_at, crm_status). Functions on a Connection:
  - inbox_rows(conn) -> list[tuple[TenderView, MemoRow]]: every tender with a current memo, ordered by tenders.id.
  - tender(conn, tender_id) -> TenderView | None
  - memos_for_tender(conn, tender_id) -> list[MemoRow], newest version first
  - memo(conn, tender_id, version: int | None) -> MemoRow | None: None for version means the current memo
  - approvals_for_tender(conn, tender_id) -> list[ApprovalRow]: approvals joined to memos on memo_id, ordered by decided_at, id
  - pages(conn, tender_id, document_id) -> list[PageText]: empty when the document is not this tender's; ordered by page_no
  - read(engine): context manager yielding a connection.
  - Explicit column lists only; never tenderned_detail, tenderned_rectification, raw_notice or eforms_gt; no INSERT, UPDATE or DELETE.
- db/contacts.py:
  - contact_rows(conn, tender_id) -> list[llm.redact.ContactRow]: SELECT org_name, contact_name FROM contacts WHERE tender_id = :t ORDER BY id. Database.md B6 TenderStore.contact_rows delegates to it.
  - approved_contacts(conn, tender_id) -> list[ApprovedContact(org_name, contact_name, email, phone, role)]: one statement, WHERE c.tender_id = :t AND EXISTS (SELECT 1 FROM approvals a JOIN memos m ON m.id = a.memo_id WHERE m.tender_id = :t AND a.decision = 'approved'), ORDER BY c.id.
- db/retention.py: docstring names db/contacts.py as the other module allowed to touch contacts.
- tests/db_seed.py: helpers that insert tenders, memos (content from tests/fixtures/ui_data/eval_memos/<id>/memo.json, with prompt_version set), documents, pages, approvals and planted contacts (agent.fakes.PLANTED_CONTACT) with sa.text.

**Tests** (db marker: tests/test_db_ui_store.py, tests/test_db_contacts.py; tests/test_db_contacts_rule.py runs without a database):
- inbox_rows returns only tenders with a current memo, with the current version; a tender with memo v1 and v2 returns v2.
- memo(version=None) gives the current memo; memo(version=1) the old one; unknown version gives None.
- approvals_for_tender carries memo_version and recommendation from the memo.
- pages: another tender's document gives []; pages ordered.
- The selected columns of TenderView never include the four excluded columns (a planted value in raw_notice is not in any returned value).
- contact_rows returns names and organisations only (no email or phone field on the dataclass).
- approved_contacts: no approval gives []; a rejected approval gives []; an approval on another tender gives []; an approved memo gives the planted rows with all five fields.
- Contacts rule (AST over db/*.py string constants, regex \b(from|join|into|update)\s+contacts\b, case-insensitive): matches only in db/contacts.py and db/retention.py.
- db/ui_store.py string constants contain no INSERT, UPDATE or DELETE.

**Done when.** Tests pass with TEST_DATABASE_URL.

### UD2. DbStore, services wiring, pages in database mode

**Files.**
- app/store_db.py, the only app/ module that imports db/:
  - open_db_store(env=os.environ) -> DbStore: database_url("DATABASE_URL") (a missing value becomes ServicesUnavailable("DATABASE_URL")), then make_engine(url, connect_timeout=5). Creating the engine does not connect.
  - class DbStore(UiStore): __init__(engine). It maps TenderView/MemoRow/ApprovalRow onto InboxRow, MemoRecord, VersionRow, TenderDisplay and ApprovalRecord:
    - status "memo_ready" when tenders.status = 'memo_ready', else "reanalysis_pending" (DB7)
    - is_cancelled from tenders.is_cancelled
    - documents_access defaults to "none" when null
    - confidence from content["confidence"]
    - memo_sha256 per UD-d
    - rendered_md from the column, or pipeline.memo_render.render_markdown(Memo) when null and the content validates, else ""
    - tenderned_url through pipeline.memo_input.tenderned_url
    - memo_decision and tender_approved from approvals_for_tender.
  - docs(tender_id) returns a lazy object whose pages(document_id) calls ui_store.pages once per document and keeps the result for the life of the object.
  - Extra methods: redactor(tender_id) -> Redactor (Redactor.from_contacts(contact_rows), organisations=(buyer_name,)); approved_contacts(tender_id) -> list[ContactView].
  - No caching between calls (ui.md rule 2: no data cache).
- app/services.py: mode "db" builds store=open_db_store() and mode="db". paths, gateway and kb are built as in file mode (paths are needed for the CRM dry run); chat and re-scoring are refused by rule 4.
- app/memo_view.py: redactor_for(services, tender_id): file mode calls build_redactor(paths, tender_id); database mode calls services.store.redactor(tender_id).
- app/contacts_view.py: contacts_for(services, tender_id): file mode calls contacts_for_approved_memo(paths, tender_id) (unchanged); database mode calls services.store.approved_contacts(tender_id).
- app/pages/memo.py, app/pages/contacts.py, app/pages/chat.py: use the two dispatchers. In database mode the human-scores form is hidden and chat shows the rule-4 sentence. File-mode output is unchanged.
- app/chat.py, app/human.py: the rule-4 refusals (new RescoreRefused code "database_mode"; ChatRefused reuses "chat_off").
- tests/test_ui_boundaries.py: test_no_db_imports_in_app becomes test_db_imported_only_in_store_db (an import from db is allowed only in app/store_db.py). FORBIDDEN_IMPORTS keeps sqlalchemy and psycopg for every app/ file, store_db.py included.
- docs/plans/ui.md rule 2: amendment line.

**Tests** (db marker unless noted: tests/test_ui_store_db.py, tests/test_ui_db_pages.py):
- DbStore over the seeded schema returns the same InboxRow fields for tenders 1001–1003 as FileStore over tests/fixtures/ui_data. Tender ids differ, and created_at and memo_sha256 are excluded from the comparison.
- DB7: a tender in status shortlisted with a current memo gives reanalysis_pending.
- memo_sha256 is stable across two reads and changes when the content changes.
- docs(t).pages(d) runs one query per document (SQLAlchemy event counter).
- redactor(t) replaces PLANTED_CONTACT's name in a page. approved_contacts(t) gives [] before approval.
- AppTest with database services: the inbox shows three tenders in DB9 order; the memo page shows the citation panel with redacted page text; no element is an image; the chat page shows the database-mode sentence; the memo page has no human-scores form; FakeProvider gets zero requests; PLANTED_CONTACT is in no element and nowhere in session_state.
- No database needed: services with UI_STORE=db and DATABASE_URL unset raise ServicesUnavailable naming DATABASE_URL, and the message contains no URL. With UI_STORE=db and a URL to an unused port, default_services returns mode "db" without connecting.
- The boundary test passes; a planted `import sqlalchemy` in a temporary copy of app/store_db.py fails it (test the checker function on a source string).

**Done when.** Tests pass; file mode unchanged.

### UD3. Approval write path in database mode, docs, headless walk-through

**Files.**
- db/approvals.py:
  - decision_transaction(engine): context manager over engine.begin()
  - lock_tender(conn, tender_id) -> bool: SELECT id FROM tenders WHERE id = :t FOR UPDATE
  - insert_approval(conn, *, memo_id, decision, decided_by, comment, decided_at, crm_status) -> int. A unique violation on memo_id raises ApprovalExists. The only INSERT reachable from app/.
- app/approvals.py: the checks of decide() move into build_decision(memo, existing, decision, *, version, name, text, now) -> tuple[ApprovalRecord, bool], which raises DecisionRefused in the existing order (unknown_memo, comment_required, stale_memo, cancelled, reanalysis_pending, already_decided, tender_approved, closed). decide(store, paths, ...) keeps its signature and input validation. With a FileStore it runs the existing flock path, unchanged. Otherwise it calls store.record_decision(tender_id, version, build). After the write: if approved and recommendation != "no_bid", it writes the CRM dry run (mode-dependent folder); a failed dry run raises DryRunNotWritten as today.
- app/store_db.py DbStore.record_decision(tender_id, version, build): inside decision_transaction, lock_tender (False gives build(None, []), which raises unknown_memo); read the memo and approvals with the same connection; record, dry = build(memo, existing); insert_approval(memo_id=…, crm_status="pending" if dry else "not_applicable"). ApprovalExists triggers a re-read and DecisionRefused("already_decided", first record). Returns the record after commit.
- app/crm_dry_run.py: write_crm_dry_run(paths, store: UiStore, tender_id, payload, *, subdir: str | None = None). The approved-record gate reads store.approvals_for_tender (FileStore in file mode, DbStore in database mode). Database mode writes data/crm_dry_run/db/<tenders.id>.json. The bytes rule (the same input gives the same bytes) is unchanged. The file-mode caller passes its FileStore.
- Write-path tests (tests/test_ui_boundaries.py): insert_approval is referenced only in app/store_db.py, inside record_decision; record_decision is called only from app/approvals.py. The file write allow-list is unchanged.
- docs/ARCHITECTURE.md:
  - 2.1 app/ row: file mode and database mode (UI_STORE), app/store_db.py the only db/ importer.
  - 2.7, the file-UI paragraph: in database mode approval is an approvals row written under a row lock on the tender; the CRM write stays a dry run until entry 17; contacts come from approved_contacts.
  - 2.8 first bullet: contacts SQL only in db/contacts.py and db/retention.py.
  - Doc change approved by APD21.
- docs/plans/database.md: rule 2 and the B6 contact_rows note (already amended with this plan, APD21).

**Tests** (db marker: tests/test_approvals_db.py, tests/test_ui_db_walkthrough.py):
- Approve a current memo_ready bid memo: one approvals row with the memo_id of the current memo, decided_by, comment, decided_at == now, crm_status pending; data/crm_dry_run/db/<id>.json written with the U2 payload keys.
- Reject with a comment: one row, not_applicable, no file.
- Approve on a no_bid memo with a comment: a row with not_applicable and no file.
- Each refusal code, one test each; the approvals row count is unchanged after each.
- The same memo twice gives already_decided with the first record.
- v1 approved, v2 current: deciding v2 gives tender_approved.
- v1 rejected, v2 current: v2 can be approved (two rows) and the dry run carries v2.
- Closed tender: approve gives closed; reject is allowed.
- Concurrency: two threads, two DbStore instances on the same test engine, threading.Barrier before decide. Exactly one row; the other thread gets already_decided.
- Backstop: insert_approval twice for one memo_id raises ApprovalExists.
- The dry-run gate: write_crm_dry_run with a DbStore and no approved row raises DryRunRefused.
- File-mode approvals tests pass unchanged.
- Headless walk-through (AppTest, database services on the seeded schema, scratch Paths): inbox → memo of tender A → approve with a comment → rerun writes no second row and no second file → contacts page of A shows the planted contact → contacts page of an unapproved tender B shows "Contacts are shown only for an approved memo." and no table → the notice and "Data source: database" are on every page → zero provider requests → PLANTED_CONTACT is nowhere in session_state.

**Manual check.** None against DATABASE_URL in 16b (APD8: first connect in entry 13; the database is empty until then). The headless walk-through above is the check. Arthur's browser walk-through of database mode follows entry 13-live.

**Done when.** Tests pass; docs updated.

## 4. Risks

| Risk | Handled in |
|---|---|
| Contact data shown before approval, or sent to a model | Rule 3; approved_contacts gate in SQL; contacts-rule test; rule 4 (no model calls in database mode); canary tests in UD2 and UD3 |
| Two tabs decide one tender | FOR UPDATE on the tenders row; unique memo_id backstop; Barrier test |
| Database outage hidden by file data | Rule 2: no silent fallback; the data-source caption on every page |
| Demo broken by database work | Default UI_STORE=file; file tests unchanged |
| Pre-empting entry 13 | No ingest, no save_memo, no status writes, no DocsView; B6 delegates contact_rows |
| Tender text in database rows | ui.md rule 5 unchanged; image/link AppTest in UD2 |
| memo_sha256 drift | Canonical JSON; stability test |

## 5. Still open after this plan

- Filling the database: entry 13 (B4–B6, P14). Database mode shows real tenders only after 13-live.
- Chat and human scores in database mode: entry 13 (search index, save_memo, memo_human_inputs). Add them as a follow-up step to this plan then.
- HubSpot from approvals with crm_status pending: entry 17.
- Named users (Q16) and the X-Forwarded-User header: entry 18.
