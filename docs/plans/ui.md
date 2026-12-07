# Plan: Streamlit UI (inbox, memo view, approval, human scores, chat, contacts)

Status: plan, 7 Dec 2026. Nothing in this file is built. Written for an implementer who follows it step by step. Every design choice is made here or listed under "Open decisions". The decisions in section 2 were taken by the decider as Arthur's proxy (APD10).

Read first: `CLAUDE.md`; `docs/ARCHITECTURE.md` 2.6, 2.7, 2.8, 3 (`memos`, `memo_human_inputs`, `approvals`, `contacts`), 4 (loop limits), 5.4, 5.5; `docs/DECISIONS.md` (Q16, Q17, DB7, DB9 in APD7, PD8, the agent loop, the prompts); `docs/plans/database.md` (rule 2, B1, B3, B5, B6, B8); `docs/plans/pipeline.md` P7, P9–P11, P13, P14; `docs/MEMO_TEMPLATE.md`.

## 0. Scope and what already exists

| Part | Module | Status today |
|---|---|---|
| Streamlit entry, navigation, config | `app/streamlit_app.py`, `app/pages/`, `.streamlit/config.toml` | missing (`app/main.py` is the FastAPI health check only) |
| Services (what the pages get: stores, gateway, clock, user) | `app/services.py` | missing |
| UI read protocol, records, in-memory store | `app/store.py` | missing |
| Inbox filters and order (DB9) | `app/inbox.py`, `app/pages/inbox.py` | missing |
| Postgres UI store | `db/ui_store.py` | missing (tables from database.md B1) |
| Approval write path | `app/approvals.py`, `UiStore.record_decision` | missing |
| Safe display of untrusted text | `app/safe_text.py` | missing |
| Memo view with citations | `app/memo_view.py`, `app/pages/memo.py` | missing (`pipeline/memo_render.py` is built: `render_markdown`, `source_tag`, `limitation_sentence`, the label tables) |
| Human scores and re-scoring | `app/human.py`, `UiStore.save_human_scores` | missing (`pipeline/memo_build.rescore` is built) |
| Chat per tender | `app/chat.py`, `app/pages/chat.py` | missing (`pipeline/chat.answer_question` is built) |
| Contacts view for an approved memo | `db/contacts_view.py`, `app/pages/contacts.py` | missing |

This plan builds on the following, unchanged unless a step says so:

- Built: `pipeline/chat.py` (`answer_question`, `ChatTurn`, `ChatResult`); `pipeline/memo_build.py` (`rescore`, `MemoResult`, `REASON_SENTENCES`); `pipeline/memo_input.py` (`HumanScores`, `tenderned_url`); `pipeline/memo_render.py`; `pipeline/citations.py` (`verify_redacted_citation`, `PageText`); `pipeline/inputs.py` (`tagged_documents`, `document_tags`); `pipeline/prompt_specs.py` (`prompt_refs`); `agent/tools.py` (`CHAT_TOOLS`, `contact_keys`); `agent/fakes.py` (`FakeBackend`, `PLANTED_CONTACT`, `INJECTION`); `llm/client.py` (`Gateway`, `CallContext.new_run`); `tests/fakes.py` (`FakeProvider`, `make_gateway`, `reply`); `tests/test_memo_build.py` (`memo_case`, `run`, `DRAFT`, `REASON`).
- Built in entry 12 (database.md): `db/engine.py` (B0), `db/tables.py` and the schema (B1), `db/migrate.py` (B2), `db/call_log.py` (`PgCallLog`, `cost_today`, B3), `db/tool_backend.py` (`DbToolBackend`, B8). The `pg_engine` and `clean_db` fixtures in `tests/conftest.py`.
- Built in entry 13: `jobs/store.py` (`TenderStore`, `TenderRow`, `MemoryStore`, `BackendFactory`; pipeline.md P13); `jobs/daily.py` (`redactor_for`, the only caller of `contact_rows`); `db/tender_store.py` (`PgTenderStore`, B6) with `docs` (B5 `docs_view`), `save_memo`, `human_scores`, `contact_rows`; the database searcher (search.md S6–S8) behind `DbToolBackend`; and the memos themselves, which only the daily job writes.

Not covered here: the HubSpot client and the "retry CRM" button (`docs/plans/crm.md`, entry 17); the compose `app` service (named in deploy.md), Caddy (HTTPS, basic auth, the user header) and the VM (`docs/plans/deploy.md`, entry 18).

### Fixed rules for every step

1. Streamlit is imported only in `app/streamlit_app.py` and `app/pages/*.py`. All logic lives in plain modules (`app/store.py`, `app/inbox.py`, `app/approvals.py`, `app/memo_view.py`, `app/human.py`, `app/chat.py`, `app/safe_text.py`, `app/services.py`) that tests import without a Streamlit runtime. A test walks the ASTs under `app/` and fails on any other `streamlit` import.
2. No SQL in `app/`. Database rule 1 holds: only `db/` imports `sqlalchemy` or `psycopg`. Pages reach the database only through the protocols in `app/store.py` and `jobs/store.py`, and only `app/services.py` imports from `db/`.
3. Model calls happen in two places only: chat (`pipeline.chat.answer_question`) and re-scoring (`pipeline.memo_build.rescore`). Both get a `StepEnv` whose gateway is `llm.client.Gateway`. `app/` imports no provider SDK and holds no prompt text. Prompts are loaded as `PromptRef`s from `prompts/` (`chat_v1`, `memo_reason_v2`, through `prompt_refs`). Their version is logged on every call and stored on every memo version.
4. Contacts. The pages read `contacts` only on the contacts page, through `db/contacts_view.contacts_for_approved_memo`. No contact value goes into `st.session_state`, a Streamlit cache, chat input or history, a log line or an error message. The tender's `Redactor` is built only by `jobs.daily.redactor_for`, which stays the single caller of `contact_rows`. The memo view and chat use it to redact page text and to re-check quotes. It never displays names.
5. Untrusted text means tender and page text, model output and staff comments. It is shown only through `app/safe_text.plain`, as escaped Markdown, or in `st.dataframe` / `st.text` cells as plain text. Never `unsafe_allow_html`, never `st.html`, never `st.markdown(memos.rendered_md)`. A link target is either built by code (`tenderned_url`) or passes `safe_url` (https only).
6. The UI writes exactly three things: an `approvals` row (`record_decision`), a `memo_human_inputs` row (`save_human_scores`), and a new memo version through `TenderStore.save_memo` after a re-score. `app/` never imports `crm/`. A test enforces this.
7. Streamlit reruns the whole script on every interaction. A model call or a database write runs only inside a form submit or a `chat_input` handler, and only once per submit. Each submit gets a key in `st.session_state`, so a rerun does not repeat it.
8. Tests use the memory stores, `FakeProvider` and `FakeBackend`, and they test pages with `streamlit.testing.v1.AppTest`. Services go in through `at.session_state["services"]` before `at.run()`. Tests for `db/` functions carry the `db` marker and run only with `TEST_DATABASE_URL` (DB4). One shared contract suite runs against `MemoryUiStore` and `PgUiStore`. No network, no keys. Data is synthetic (tender 42 / IDs from 9001), and the contact canary is `PLANTED_CONTACT`.
9. Done means for every step: `make test` passes (database tests are skipped without `TEST_DATABASE_URL`) and `make lint` is clean.

## 1. Dependencies to approve

Today is 7 Dec 2026, so "at least 14 days old" means uploaded on or before 23 Nov 2026. Upload dates and licence were read on pypi.org on 7 Dec 2026.

| Package | Version | Released | Licence | Needed for |
|---|---|---|---|---|
| streamlit | 1.67.0 | 5 Nov 2026 | Apache-2.0 | The UI (in the CLAUDE.md stack). Requires Python >= 3.11; `uvicorn<1` and `starlette<2` fit the locked 0.54.0 and 1.10.0 |

Lock mechanism. The global `[tool.uv] exclude-newer = "2026-10-30T00:00:00Z"` stays. Add a per-package cutoff, `exclude-newer-package = { streamlit = "2026-11-23T00:00:00Z" }` (uv 0.13.6 is installed). Every transitive package then still resolves under the 30 Oct cutoff, and `uv lock` must leave every already-locked version unchanged. The builder checks this in the lock diff. If uv rejects the key, pin `streamlit==1.66.1` instead (21 Oct 2026, Apache-2.0, inside the global cutoff) and record that.

New transitive packages, expected: pandas, pyarrow, altair, narwhals, pydeck, protobuf, pillow, requests, urllib3, charset-normalizer, idna, websockets, python-multipart, itsdangerous, jsonschema (+ referencing, rpds-py, attrs, jsonschema-specifications), python-dateutil, six, tzdata. watchdog is not installed on Darwin. Approved in advance when the licence is MIT, BSD, Apache-2.0, PSF, ISC, LGPL or MPL. Pillow's `MIT-CMU` is a permissive MIT-family licence and is approved here. The builder lists every new package with version and licence in the step report and stops on GPL, AGPL or an unknown licence. pyarrow must have a wheel for this Intel Mac (macOS 12, x86_64) and for linux x86_64. If the resolved version has none, pin the newest pyarrow `>=12, !=25.0.0` released before 30 Oct 2026 that has both (approved). If none exists, stop and report.

Considered, not recommended:

| Package | Version | Released | Why not |
|---|---|---|---|
| streamlit | 1.68.0 | 1 Dec 2026 | 6 days old |
| streamlit-authenticator | n/a | n/a | Q16 is one shared login. Caddy basic auth (deploy.md) does it without a dependency |
| FastAPI + Jinja pages | (installed) | n/a | No new package, but several times the code for forms, chat and tables. Arthur's stack names Streamlit |

## 2. Open decisions for Arthur

All decided by the decider as Arthur's proxy (APD10, 7 Dec 2026). The steps are written for these answers.

| # | Question | Recommendation | Consequence of each option | Step |
|---|---|---|---|---|
| UI1 (Decided APD10) | Streamlit version and how it gets past the 30 Oct lock cutoff. | 1.67.0 through `exclude-newer-package`; fallback 1.66.1. | **1.67.0:** what Arthur asked for (newest ≥ 14 days); transitive packages still resolve under the old cutoff. **Move the global cutoff to 23 Nov:** simpler, but `uv lock` may move other transitive versions. **1.66.1:** no lock-policy change, one release older. | U0 |
| DB9 (Decided APD10) | Inbox order while `fit_score` is null (open since 14 Nov). | Default order: `deadline_at` ascending (unknown last), then `fit_score_max` desc, then `fit_score_min` desc, then `tender_id`. A selector offers "Fit, best case" (`fit_score_max` desc, `fit_score_min` desc, deadline), "Fit, worst case" (`fit_score_min` desc, ...) and "Newest memo". The fit always shows as a range (`min–max`), or as the total once all seven dimensions are scored. | **Deadline first:** nearly every memo is `needs_review` with a null total until a human scores it (the range is 32 points wide), so the fit cannot order the inbox; the deadline is what the bid team works against, and the daily job uses the same order (P14 `stage2_order`). Once a total exists, min = max = total, so "best case" equals ordering by `fit_score` and needs no null rule. **`fit_score_max` first:** optimistic; tenders with no evidence sort high. **`fit_score` nulls last:** hides almost everything. | U1 |
| UI2 (Decided APD10) | What may be decided, and when. | Approve means "we bid; a CRM deal follows (entry 17)". Reject means "we do not bid". A decision is final per memo version (no undo). Once any memo version of a tender is approved, no further decision is possible on that tender (one tender, one deal). After a rejection, a later memo version (re-analysis after a Nota van Inlichtingen) can be decided again. Refused: a memo that is not current; a tender that is cancelled or not `memo_ready` (re-analysis pending or failed, DB7); approve once the known deadline has passed (reject stays allowed). A comment is required for reject, and for approve on a `no_bid` memo. The human may approve a `needs_review` or `no_bid` memo: the human decides, the copilot advises. | **Final and tender-level:** an audit trail that does not change, and at most one deal per tender, even across memo versions. **Undo while `crm_status` is pending:** friendlier, but races the CRM worker and rewrites `decided_at`. **Per memo version only:** a re-analysed tender could get two deals. | U3 |
| UI3 (Decided APD10) | Where `approvals.decided_by` comes from (Q16: one shared login, Proposed). | The `X-Forwarded-User` header that Caddy sets from the basic-auth user (deploy.md must overwrite any header the client sends and keep Streamlit unreachable except through Caddy). Without the header: env `UI_USER`, else `"local"`. Never a free-text field. | **Header:** the name means "who logged in", the same on every page, and works for named users later without a code change. **Text field:** anyone types anything. **Fixed constant:** honest for one login, useless later. | U3, U8 |
| UI4 (Decided APD10) | Which `[human]` memo items the UI edits in v1. | The three human fit scores (`win_probability`, `commercial`, `strategic_value`, 1–5 or not scored) with a rationale each (≤ 400 characters). Editable only while the tender is `memo_ready`, not cancelled, and no memo of the tender is approved. Saving re-scores (P10 `rescore`) and stores a new memo version. Other columns of `memo_human_inputs` (incumbent, milestones, owners, risk overrides, price to win, investment) stay empty; their template cells stay blank. | **Scores only:** the only human items that change the recommendation; no staff names or owners stored (personal data of staff). **All items:** a full bid-planning form; much more UI, and owner names to protect. | U5 |
| UI5 (Decided APD10) | Chat history: stored or session only? | Session only (`st.session_state`, per tender, per browser session). No new table. Cost and tool calls are still in `llm_calls` (stage `chat`). | **Session:** no schema change, no stored model text that could hold redaction misses. **Table:** history survives a reload and could become eval data; one migration and a retention rule. | U6 |
| UI6 (Decided APD10) | Chat spend control and model. | `CHAT_DAILY_CAP_USD` from the environment, no default. Unset means chat is off with a message (like PD10). Before each question, the stage-`chat` cost of today (Amsterdam; `cost_usd + failed_send_estimate_usd`) must be below the cap; the overshoot is at most one question. Model `CHAT_MODEL`, default `claude-sonnet-5-5` (Stage 2). Loop limits unchanged (8 steps, 80,000 tokens, about USD 0.20 worst case per question at the Sonnet price row). Questions are 1–2,000 characters. Re-scoring is not capped: at most one `memo_reason` call per human save. | **Required cap:** no surprise spend; chat counts in `cost_today` like every call. **Default cap:** works out of the box but sets a budget by stealth. **Haiku:** cheaper, weaker at multi-step search. | U6 |
| UI7 (Decided APD10) | How the memo is shown. | A structured view built from `memos.content` (`Memo`): metrics, `st.dataframe` tables, and text through `safe_text.plain`. A citation panel shows each quote with its source tag, the stored `verified` flag, a display-time re-check, and the redacted page text. `rendered_md` is offered as a download, never rendered. | **Structured:** model and tender text cannot form a Markdown image or link (no zero-click fetch to an attacker's server). Citations open their page. **`st.markdown(rendered_md)`:** one line, but `render_markdown` only escapes `|` and newlines, so a tender can make the model emit `![x](https://...)` and the browser fetches it. | U4 |
| UI8 (Decided APD10) | Contacts in the UI (Arthur, entry 16: "no contact data in the UI except through the contacts view for an approved memo"). | A separate Contacts page, opened from a memo version that has an approved `approvals` row. It shows `org_name`, `contact_name`, `email`, `phone`, `role` as plain text, with no cache and no session state. `db/contacts_view.contacts_for_approved_memo` checks the approval first (one query on `memos` and `approvals`), then reads `contacts` by `tender_id` (a second query; no join). It returns `[]` otherwise. Database rule 2 gets a third named reader. | **Separate page, approval-gated:** the bid team can reach the buyer after deciding to bid; nothing else can see the data. **Shown on every memo:** the data shows up for tenders nobody chose. **Not at all:** the team reads TenderNed by hand. | U7 |
| UI9 (Decided APD10) | Entry 16 lists "Depends on: 12, 15", but the UI needs entry 13. | Change entry 16 to "Depends on: 12, 13, 15". Entry 13 provides the memos (only the daily job writes them), `TenderStore` with `docs`, `save_memo` and `contact_rows`, `redactor_for` (needed for chat, page text and the re-check), the database searcher for `DbToolBackend`, and the `MemoInputs` the re-score needs. Entry 13 is already ahead of 16 in the queue, so the order does not change. | **Depend on 13:** every step can be finished and checked against real rows. **Build after 12 only:** the pages exist, but chat, re-scoring and the page panel would be built against protocols that do not exist yet. | all |

Decisions taken in this plan without asking:

- `approvals.crm_status` is `pending` for an approval and `not_applicable` for a rejection. Whether rejections also go to the CRM is Q17 (crm.md). The UI shows `crm_status` and `crm_deal_id` read-only. `crm_error` is shown only as "CRM write failed" (the text could hold an API reply).
- The UI's Postgres reads live in a new `db/ui_store.py` (rule 1), not in `db/tender_store.py`. The job store stays the job's.
- Inbox filtering and ordering happen in Python over `UiStore.inbox()` (tens to hundreds of rows), so the memory and Postgres stores behave the same. The DB9 index stays, cheap and unused for now.
- `TenderStore` gets one method, `row(tender_id) -> TenderRow | None`, which returns the row whatever its status, cancelled included. It is for display and redaction only; job steps keep using `tenders()`.
- The P14 code that builds `MemoInputs` for a tender is moved, if it is inline, into `jobs/daily.memo_inputs_for(tender, store, human)`, so the job and the re-score build the same inputs.
- `pipeline/filter._working_days_after` becomes public as `working_days_after` (the old name kept as an alias), so "working days left" uses the filter's own count (ARCHITECTURE 5.4: computed when the memo is shown).
- A stored memo whose JSON no longer validates against `Memo` (schema change) is shown as `rendered_md` in `st.text` (plain), with a warning. Decisions stay possible.

## 3. Build steps

Nine steps (U0–U8), one builder call and one review each, in order. They are built in queue entry 16, after entries 12 and 13 (UI9). U0–U7 can be written and tested with fakes even while the database is blocked. The `db` tests in U2, U3, U5 and U7 run when `TEST_DATABASE_URL` is set (Homebrew Postgres with pgvector, or CI). The manual check in U8 needs a `DATABASE_URL` database with at least one memo from entry 13.

### U0. Dependency, Streamlit config, entry file, boundary tests

**Files.**

- `pyproject.toml`: `"streamlit==1.67.0"`; `[tool.uv] exclude-newer-package = { streamlit = "2026-11-23T00:00:00Z" }` (UI1). `uv.lock` regenerated with `uv lock`. Install with `uv sync --locked --extra dev` (the only network call).
- `.streamlit/config.toml`:
  ```toml
  [browser]
  gatherUsageStats = false      # no telemetry: a host the project does not use
  [server]
  headless = true
  address = "127.0.0.1"         # deploy.md overrides it inside the compose network
  port = 8501
  enableXsrfProtection = true
  maxUploadSize = 1             # the UI takes no uploads
  [client]
  showErrorDetails = "none"     # no tracebacks with data in the browser
  toolbarMode = "viewer"
  [runner]
  magicEnabled = false
  ```
  Check the accepted value of `showErrorDetails` with `streamlit config show` (string or boolean, depending on the version).
- `app/streamlit_app.py`: `st.set_page_config(title="Tender Copilot")`. Then `services = st.session_state.get("services") or default_services()`, where `default_services` is wrapped in `st.cache_resource` (engine and gateway only, never data). Then `st.navigation` over `app/pages/inbox.py` (default), `memo.py`, `chat.py`, `contacts.py`, each a stub that says "not built yet". A `ServicesUnavailable` error shows "Database not configured: DATABASE_URL is not set" (the name, never a value) and stops.
- `app/services.py`: `class ServicesUnavailable(Exception)`; `default_services()` raises it for now (U8 fills it in).
- `Makefile`: `ui:  ## start the Streamlit UI` → `$(BIN)/streamlit run app/streamlit_app.py`.

**Tests** (`tests/test_ui_boundaries.py`, `tests/test_ui_app.py`):

- The config file parses with `tomllib`. `gatherUsageStats` is false, `enableXsrfProtection` true, `showErrorDetails` off.
- AST walk over `app/`: `streamlit` imported only in the entry and `app/pages/`. No `sqlalchemy`, `psycopg`, `anthropic`, `mistralai`, `openai` or `crm` import anywhere in `app/`. Only `app/services.py` imports `db`.
- `AppTest.from_file("app/streamlit_app.py")` without services and without `DATABASE_URL` shows the "not configured" message, raises no exception, and the message holds no URL.

**Done when.** Tests pass. `make ui` starts locally and shows the message. The step report lists every new locked package with version and licence, and shows that no existing locked version changed.

---

### U1. UI store protocol, memory store, inbox

**Files.** `app/store.py`:

```python
@dataclass(frozen=True, slots=True)
class InboxRow:
    tender_id: int
    memo_id: int
    memo_version: int
    memo_created_at: datetime
    title: str
    buyer_name: str
    status: str                    # tenders.status
    is_cancelled: bool
    deadline_at: datetime | None
    deadline_has_time: bool
    documents_access: str
    recommendation: str
    fit_score: int | None
    fit_score_min: int
    fit_score_max: int
    confidence: str                # memos.content ->> 'confidence'
    citations_total: int
    citations_verified: int
    memo_decision: str | None      # approvals row on this memo
    tender_approved: bool          # any memo version of the tender approved

@dataclass(frozen=True, slots=True)
class MemoRecord:
    memo_id: int; tender_id: int; version: int; is_current: bool; created_at: datetime
    content: Mapping[str, Any]     # memos.content, validated into Memo by memo_view
    rendered_md: str; prompt_version: str; model: str
    extraction_id: int | None; matching_id: int | None
    tender_status: str; is_cancelled: bool
    deadline_at: datetime | None; deadline_has_time: bool
    tenderned_id: str | None; documents_url: str | None

@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    id: int; memo_id: int; decision: Literal["approved", "rejected"]; decided_by: str
    comment: str | None; decided_at: datetime
    crm_status: str; crm_deal_id: str | None; crm_failed: bool

@dataclass(frozen=True, slots=True)
class VersionRow:
    memo_id: int; version: int; created_at: datetime; recommendation: str
    fit_score_min: int; fit_score_max: int; decision: str | None

class UiStore(Protocol):
    def inbox(self) -> list[InboxRow]: ...                 # every tender with a current memo
    def memo(self, memo_id: int) -> MemoRecord | None: ...
    def current_memo_id(self, tender_id: int) -> int | None: ...
    def versions(self, tender_id: int) -> list[VersionRow]: ...   # newest first
    def approvals(self, tender_id: int) -> list[ApprovalRecord]: ...  # all versions, oldest first
    # U3: record_decision; U5: human_inputs, save_human_scores

class MemoryUiStore: ...           # dicts; built on a jobs.store.MemoryStore, whose memos it reads
```

`app/inbox.py`:

```python
View = Literal["to_decide", "decided", "closed_or_cancelled", "all"]
Order = Literal["deadline", "fit_best", "fit_worst", "newest"]
def visible(rows, view: View, now: datetime) -> list[InboxRow]
def ordered(rows, order: Order) -> list[InboxRow]            # DB9
def working_days_left(deadline_at: datetime | None, now: datetime) -> int | None
def badges(row: InboxRow, now: datetime) -> list[str]
def fit_text(row: InboxRow) -> str                            # "64" or "47–79"
```

`app/services.py`: `@dataclass(frozen=True) class Services` with `ui: UiStore`, `tenders: TenderStore`, `backends: BackendFactory`, `gateway: Gateway | None`, `chat_cost_today: Callable[[], Decimal]`, `contacts: Callable[[int], list[ContactView]]`, `config: UiConfig`, `now: Callable[[], datetime]`, `user: Callable[[], str]`. Fields are filled in by later steps; tests pass fakes.

`app/pages/inbox.py`: view tabs, order selector, one row per tender: title (plain), buyer, recommendation label (`RECOMMENDATION_LABEL`), fit text, confidence, deadline (Amsterdam) with working days left, citations "verified/total", badges. Each row links to the memo page through `st.query_params` (`?memo=<id>`).

**Rules.**

- `to_decide`: not cancelled, deadline unknown or later than now, `tender_approved` false, `memo_decision` null. `decided`: `memo_decision` set or `tender_approved`. `closed_or_cancelled`: cancelled, or deadline passed.
- `ordered("deadline")` is DB9: `(deadline_at is None, deadline_at, -fit_score_max, -fit_score_min, tender_id)`.
- `badges`: "re-analysis pending" when status is not `memo_ready` and not `failed` (DB7); "re-analysis failed" for `failed`; "documents not accessible" when `documents_access != "tenderned"`; "awaiting human scores" when `fit_score` is null; "cancelled"; "closed".
- `working_days_left`: Monday to Friday from today (Amsterdam) to the deadline date, by `pipeline.filter.working_days_after` (made public). `None` for an unknown deadline; 0 on the closing day; negative becomes "closed".

**Tests** (`tests/test_ui_inbox.py`): the DB9 order on five rows (two without a deadline, two equal deadlines with different `fit_score_max`, one with a total); each view's membership, including a re-analysis-pending tender in `to_decide` with its badge and a tender approved in an earlier version in `decided`; working days across a weekend and on the closing day; `fit_text` for a total and a range. AppTest: the inbox page with a `MemoryUiStore` of three memos shows them in DB9 order. A title holding `![x](https://evil.example/a.png)` shows escaped (U4's `plain` is built here first; see U4).

**Done when.** Tests pass.

---

### U2. Postgres UI store (`db/ui_store.py`, reads)

**Class.** `PgUiStore(engine)` implements the read methods of `UiStore`.

**Rules.**

- `inbox`: `tenders` joined with `memos` (`is_current`), left joined with the `approvals` row of that memo, plus `exists (approved row on any memo of the tender)`. Explicit columns only: never `tenderned_detail`, `raw_notice`, `eforms_gt`, `filter_result` or anything from `contacts`. `confidence` read as `content->>'confidence'`. Ordered by `tender_id` (the UI orders, DB9).
- `memo`: one memo by ID with its tender's display columns. `versions`: all memos of a tender, newest first, with the decision of each. `approvals`: by `tender_id` through `memos`. `crm_failed = crm_status = 'failed'`; `crm_error` is never selected.

**Tests** (`tests/test_ui_store_contract.py`: one suite, parametrised over `MemoryUiStore` and `PgUiStore`, the latter `db`-marked on `clean_db`). Rows are seeded through a shared helper `tests/ui_seed.py`, which inserts through `db/tables.py` for Postgres and through the memory store otherwise. The tests: two tenders, one with memo versions 1 and 2 (v2 current) → `inbox` has two rows with v2; an approval on v1 sets `tender_approved` on the v2 row; `versions` is newest first; a cancelled tender is present with `is_cancelled`. A planted contact row exists for each tender, and no value of `PLANTED_CONTACT` appears in any returned record (`repr` scan). Rule-2 test: `db/ui_store.py` names no `contacts` table.

**Done when.** Tests pass; the `db` half runs in CI or locally with `TEST_DATABASE_URL`.

---

### U3. Approval write path

**Files.** `app/approvals.py`:

```python
COMMENT_MAX = 1_000
USER_MAX = 100
class DecisionRefused(Exception):
    code: Literal["unknown_memo", "stale_memo", "cancelled", "reanalysis_pending",
                  "already_decided", "tender_approved", "closed", "comment_required",
                  "bad_user", "comment_too_long"]
    existing: ApprovalRecord | None          # set for already_decided
def comment_required(decision: str, recommendation: str) -> bool
def decide(store: UiStore, memo_id: int, decision: Literal["approved", "rejected"], *,
           user: str, comment: str | None, recommendation: str, now: datetime) -> ApprovalRecord
```

`UiStore.record_decision(memo_id, decision, *, decided_by, comment, now) -> ApprovalRecord`, implemented in `MemoryUiStore` and `PgUiStore`.

**Rules (UI2).**

- `decide` checks the input before the store: `user` non-blank and ≤ `USER_MAX` (`bad_user`). `comment` is stripped of control characters other than newline, ≤ `COMMENT_MAX` (`comment_too_long`), and required for a rejection and for an approval of a `no_bid` memo (`comment_required`). Then it calls `record_decision`.
- `record_decision` in Postgres runs in one transaction:
  1. `SELECT ... FROM memos m JOIN tenders t ON t.id = m.tender_id WHERE m.id = :memo_id FOR UPDATE OF t`. The tender row is locked, so two decisions on one tender (two tabs, two users) run one after the other. Not found → `unknown_memo`.
  2. Refuse, in this order: `m.is_current` false → `stale_memo`; `t.is_cancelled` → `cancelled`; `t.status <> 'memo_ready'` → `reanalysis_pending`; a row for this memo → `already_decided` (with the record); an approved row on another memo of the tender → `tender_approved`; `decision = 'approved'` and `t.deadline_at <= now` → `closed`.
  3. Insert `memo_id`, `decision`, `decided_by`, `comment`, `decided_at = now`, `crm_status = 'pending'` for approved and `'not_applicable'` for rejected, `crm_deal_id` null.
  4. A unique violation on `memo_id` (a race past step 1 is impossible with the lock, but the index is the backstop) → roll back, read the row, `already_decided`.
- The memory store applies the same rules in the same order, under a `threading.Lock`.
- Nothing else is written. No CRM call, no import of `crm/`. The CRM worker (entry 17) picks up `pending` rows.

**Tests** (`tests/test_approvals.py`; the store part in the shared contract suite, memory and `db`):

- Approve a current `memo_ready` memo → one row, `crm_status pending`, `decided_by` the given user, `decided_at == now`. Reject with a comment → `not_applicable`.
- Each refusal code, one test each. Every refusal leaves the `approvals` count unchanged.
- A second approve on the same memo → `already_decided` with the first record; still one row.
- Approved v1, then v2 becomes current → deciding v2 gives `tender_approved`. Rejected v1, v2 current → v2 can be approved (two rows, one approved).
- Closed tender: approve → `closed`; reject → allowed.
- Comment rules: reject without a comment refused; approve on `bid` without a comment allowed; approve on `no_bid` without a comment refused; 1,001 characters refused; a NUL character stripped.
- Postgres only: two threads deciding the same memo at once (two connections) → exactly one row, the other gets `already_decided`.
- Boundary: `app/approvals.py` and the store write only to `approvals` (checked by statement-capture in the `db` test: one `INSERT INTO approvals`, no other DML).

**Done when.** Tests pass. This is the approval write-path test Arthur asked for in entry 16.

---

### U4. Memo view with citations (and the decision form)

**Files.**

- `app/safe_text.py`:
  ```python
  def plain(text: str) -> str          # backslash-escape \ ` * _ { } [ ] ( ) # + - . ! | < > ~ $ :
                                       # newlines kept as Markdown line breaks
  def safe_url(url: str | None) -> str | None   # https only, a host, no credentials, no whitespace
  ```
- `app/memo_view.py` (pure):
  ```python
  @dataclass(frozen=True, slots=True)
  class CitationView:
      tag: str                         # source_tag(...) of pipeline/memo_render
      quote: str
      stored_verified: bool | None
      recheck: Literal["passed", "failed", "page_missing"]
      page_label: str | None
      page_text: str | None            # redacted with the tender's Redactor
  def load_memo(record: MemoRecord) -> Memo | None             # None: stored JSON no longer validates
  def page_for(docs: DocsView, document_id: int, page_no: int) -> PageText | None   # loads one document's pages only
  def citation_views(memo: Memo, docs: DocsView, redactor: Redactor) -> list[CitationView]
  def sections(memo: Memo, now: datetime) -> MemoSections     # rows for each table, as plain strings
  ```
- `jobs/store.py` and `db/tender_store.py`: `TenderStore.row(tender_id) -> TenderRow | None`, any status (display and redaction only). `MemoryStore` likewise.
- `app/pages/memo.py`: reads `?memo=<id>`.
  - Header: title, buyer, TenderNed link (`tenderned_url`), version N of M with links to older versions (read-only), and the badges of U1. For `documents_access != "tenderned"`, a "documents not accessible" box with the buyer platform link when `safe_url(documents_url)` passes.
  - Section 1, advice: label, reason sentence, reasons; confidence; fit (total or range, "awaiting human scores").
  - Section 2, deadlines: the submission deadline in Amsterdam time with `[TenderNed API]`, date only when `deadline_date_only` is a limitation, working days left.
  - Section 3, the seven fit dimensions.
  - Sections 4 and 4b, the knock-out table and the commitments, labels from `STATUS_LABEL`.
  - Section 5, the award table. Section 6, risks. Section 7, Q&A questions (Dutch).
  - Limitations through `limitation_sentence`.
  - A "Citations" panel, one expander per `CitationView`: tag, quote, stored flag, re-check result, then the redacted page text in `st.text`.
  - The decision area (U3): current decision(s) per version with user, time and comment; `crm_status` read-only; otherwise two buttons in one `st.form` (Approve (bid) / Reject (no bid)) and a comment box, disabled with the refusal reason when `decide` would refuse. On submit, `decide(...)` with `services.user()` and `services.now()`; any `DecisionRefused` is shown as a sentence per code.
  - "Download memo (Markdown)" with `rendered_md` (`st.download_button`, `text/markdown`).

**Rules.**

- Every string from the memo, the page or a comment passes through `plain` before `st.markdown`, or is shown in `st.dataframe` / `st.text`. Source tags are built by code (`source_tag`) and pass through `plain` too.
- The redactor is `jobs.daily.redactor_for(services.tenders, services.tenders.row(tender_id))`. The test that `redactor_for` is the only caller of `contact_rows` now also reads `app/`.
- Re-check: `verify_redacted_citation(c, page_for(...), redactor)`. When the result differs from the stored flag, show "verification differs from when the memo was built". When the page is gone (DB6 purge, or a tender without documents), show `page_missing` and keep the stored flag. The re-check never changes the stored memo.
- `load_memo` returns `None` for an invalid stored memo. The page then shows the warning and `rendered_md` in `st.text`; decisions stay possible.

**Tests** (`tests/test_safe_text.py`, `tests/test_memo_view.py`, AppTest in `tests/test_ui_memo_page.py`, built from `tests/test_memo_build.memo_case` memos and `FakeBackend`-like docs):

- `plain` on hostile strings: `![x](https://evil.example/a.png)`, `[click](javascript:alert(1))`, `<img src=x onerror=alert(1)>`, `<script>`, `[a]: https://evil.example`, `:red[x]`, `$\href{https://evil.example}{x}$`. Afterwards, every `[ ] ( ) < > ! $` is preceded by a backslash. `safe_url` rejects `javascript:`, `http:`, `https://user:pw@host` and whitespace.
- AppTest: a memo whose summary, a risk text and a quote hold `![x](https://evil.example/a.png)`. No markdown element body contains an unescaped `](`, and no element is an image.
- `citation_views`: a verified quote passes the re-check; a quote whose page holds `PLANTED_CONTACT` email text shows `[EMAIL]` in `page_text`, never the address; a missing page gives `page_missing`; a stored `True` whose page text changed gives `failed` and the warning.
- `page_for` loads pages of one document only (a docs fake that counts `pages` accesses).
- AppTest of the decision form: approve with fakes writes one row; a rerun of the page (AppTest `run()` again) writes nothing more; a stale memo shows the "a newer memo exists" sentence; a cancelled tender shows no enabled buttons.
- AppTest: no value of `PLANTED_CONTACT` in any element or in `session_state`, after rendering a memo of a tender with planted contacts.
- An invalid stored memo shows the warning and the plain `rendered_md`.

**Done when.** Tests pass.

---

### U5. Human scores and re-scoring

**Files.**

- `UiStore.human_inputs(tender_id) -> HumanInputs | None` (`HumanScores` plus `updated_by`, `updated_at`). `UiStore.save_human_scores(tender_id, scores: HumanScores, *, updated_by, now)`: upsert on `tender_id` of `fit_win_probability`, `fit_commercial`, `fit_strategic_value`, `fit_rationale` (`{name: text}`), `updated_by`, `updated_at`. Memory and Postgres.
- `jobs/daily.py`: `memo_inputs_for(tender: TenderRow, store: TenderStore, human: HumanScores | None) -> MemoInputs` (extracted from P14, behaviour unchanged).
- `app/human.py`:
  ```python
  class RescoreRefused(Exception): code: Literal["locked", "reanalysis_pending", "inputs_changed"]
  def editable(record: MemoRecord, tender_approved: bool, decided: bool) -> bool
  def result_from_record(record: MemoRecord, memo: Memo) -> MemoResult
  def save_and_rescore(services: Services, memo_id: int, scores: HumanScores) -> int   # new memo id
  ```
- `app/pages/memo.py`: a "Human scores" form (three selects 1–5 or "not scored", three rationale boxes ≤ 400 characters), shown when `editable`. A banner "Human scores saved, memo not updated" with a "Re-score" button when `human_inputs.updated_at > record.created_at` and the memo is current.

**Rules (UI4).**

- `editable`: tender `memo_ready`, not cancelled, memo current, no decision on this memo, no approved memo on the tender.
- `save_and_rescore`, in order:
  1. Refuse unless `editable` (`locked` or `reanalysis_pending`).
  2. `tender = services.tenders.row(id)`; `inputs = memo_inputs_for(tender, services.tenders, scores)`.
  3. Refuse `inputs_changed` when the current extraction or matching assessment ID differs from `record.extraction_id` / `record.matching_id`: re-scoring needs the inputs the memo was built from (P10).
  4. `result = rescore(result_from_record(...), inputs, scores, env=StepEnv(gateway, config.stage2_model, prompts, CallContext.new_run(tender_id=id), redactor_for(...)))`. At most one `memo_reason` call, through the gateway, stage `memo`.
  5. `ui.save_human_scores(...)`, then `tenders.save_memo(id, result, extraction_id=..., matching_id=...)`. If step 5 fails after the scores are saved, the banner of the page offers the re-score.
- Human scores and rationales never reach the gateway (P9/P10 already guarantee it; tested again here).

**Tests** (`tests/test_ui_human.py`, `FakeProvider`, `MemoryStore` + `MemoryUiStore`; the store part also `db`):

- Scores that leave the recommendation unchanged → zero provider requests, a new memo version with the new fit range, the old version not current.
- Scores that move the band → exactly one request, prompt `memo_reason_v2`, stage `memo`, and the new memo's `prompt_version` ends with `memo_reason_v2`.
- The rationale canary `MENSKANARIE` and `PLANTED_CONTACT` are never in `sent_text()`.
- Refusals: an approved tender → `locked`; status `matched` → `reanalysis_pending`; a newer extraction assessment → `inputs_changed`. No write in each case.
- `save_memo` raising after `save_human_scores` → scores stored, old memo current, banner shown (AppTest).
- The upsert: a second save replaces the scores and keeps one `memo_human_inputs` row.

**Done when.** Tests pass.

---

### U6. Chat per tender

**Files.**

- `app/chat.py`:
  ```python
  QUESTION_MAX = 2_000
  @dataclass
  class ChatSession:
      tender_id: int
      context: CallContext               # CallContext.new_run(tender_id) once per session; never shown
      turns: list[ChatTurn]
      shown: list[ChatShown]             # what the page displays: answer text, citation views, KB items, note
  class ChatRefused(Exception): code: Literal["chat_off", "cap_reached", "empty", "too_long"]
  def ask(services: Services, session: ChatSession, question: str) -> ChatShown
  ```
- `db/call_log.py`: `cost_today(conn, *, now=None, stage: str | None = None)` (one optional filter; daily-job callers unchanged). `services.chat_cost_today = lambda: cost_today(conn, stage="chat")`.
- `app/pages/chat.py`: `?tender=<id>`. `st.chat_message` history from `session.shown`, `st.chat_input`. A line under the input: "Answers cite the tender documents; unverified citations are marked." The page shows the cap state.

**Rules (UI5, UI6).**

- `ask`: refuse `chat_off` when `config.chat_cap_usd` is None; `cap_reached` when `chat_cost_today() >= cap`; `empty` or `too_long` on the question. Otherwise `answer_question(question, session.turns, backend=services.backends(tender_id), pages=<lazy page lookup over services.tenders.docs(tender_id)>, env=StepEnv(services.gateway, config.chat_model, {"chat": <chat_v1 ref>}, session.context, redactor_for(...)))`.
- Display, all through `plain` or `st.text`:
  - Final and `in_scope`: answer text, then each citation with its source tag (`document_tags` over `tagged_documents(docs)`, `page_kind` from the docs) and "niet geverifieerd" when `verified` is not True, then KB evidence as `[KB <slug>] quote (not verified)`.
  - `in_scope` false: "This question is not about this tender, so it was not answered."
  - No answer: a sentence per stop reason (`step_limit`, `token_budget`, `tool_errors`, `model_error`).
  - Cost of the question from `ChatResult.cost_usd`.
- Only the answer text goes into `turns` (`ChatTurn`); `answer_question` trims history (P11).
- One provider sequence per submitted question (rule 7). The `chat_input` value is handled once, keyed by a counter in `session_state`.
- The chat module never imports or calls the contacts view (U7 test).

**Tests** (`tests/test_ui_chat.py`, `FakeProvider` scripts, `FakeBackend`, AppTest):

- One tool step then a final answer → two provider requests, stage `chat`, prompt `chat_v1`, the same `run_id` for two questions in one session, a fresh one in a new session.
- Cap unset → `chat_off`, zero requests. Cost at the cap → `cap_reached`, zero requests. Just below → allowed.
- Out-of-scope answer → the decline sentence, no citations shown. Step limit → the step-limit sentence.
- An unverified citation shows "niet geverifieerd". An answer text with `![x](https://evil.example/a.png)` and the `INJECTION` text is shown escaped, and the tool list on every request is `CHAT_TOOLS`.
- `PLANTED_CONTACT` never in `sent_text()`, never in `session_state`, never in an element.
- AppTest rerun after a question → still the same number of provider requests.

**Done when.** Tests pass.

---

### U7. Contacts view for an approved memo

**Files.**

- `db/contacts_view.py`:
  ```python
  @dataclass(frozen=True, slots=True)
  class ContactView:
      org_name: str | None; contact_name: str | None; email: str | None
      phone: str | None; role: str | None
  def contacts_for_approved_memo(conn, memo_id: int) -> list[ContactView]
  ```
  Two statements. First `SELECT m.tender_id FROM memos m JOIN approvals a ON a.memo_id = m.id WHERE m.id = :memo_id AND a.decision = 'approved'`; no row → `[]`. Then `SELECT org_name, contact_name, email, phone, role FROM contacts WHERE tender_id = :t ORDER BY id`. A memory equivalent works over `MemoryStore` contact rows.
- `docs/plans/database.md` rule 2 and its test: the allowed readers of `contacts` become `TenderStore.contact_rows`, `retention.purge_contacts` and `contacts_view.contacts_for_approved_memo` (doc change and test whitelist; approved by Arthur's entry 16 line, APD10).
- `app/pages/contacts.py`: `?memo=<id>`. If the list is empty because the memo is not approved: "Contacts are shown only for an approved memo." Otherwise an `st.dataframe` of the rows and a note: "Personal data of the buyer's staff. Use it only for this tender. Deleted after the deadline plus 6 months." No `st.cache_*`, no `session_state` writes, no download button. The memo page shows a "Contacts" link only on an approved version (and on later versions, a link to the approved one).

**Tests** (`tests/test_contacts_view.py`; memory and `db`):

- Approved memo → the planted rows. Rejected memo → `[]`. Undecided → `[]`. Unknown memo → `[]`. An approved v1 queried with the v2 ID → `[]` (strictly per approved memo).
- AST and grep test: `contacts_for_approved_memo` and `services.contacts` are referenced only in `db/contacts_view.py`, `app/services.py` and `app/pages/contacts.py`. `app/chat.py`, `app/memo_view.py`, `app/human.py`, `pipeline/`, `agent/` and `jobs/` never import `db.contacts_view`.
- The rule-2 test passes with the new whitelist and fails on a planted extra `contacts` select (meta-test with a temp file).
- AppTest, one session: open the contacts page of an approved memo (the planted email is shown), then the chat page and ask one question. The email is not in `session_state` (deep scan of values) and not in `sent_text()`.
- AppTest: the contacts page for a rejected memo shows the "only for an approved memo" sentence and no table.

**Done when.** Tests pass.

---

### U8. Wiring from the environment, documentation, manual check

**Files.**

- `app/services.py` `default_services()`:
  - `url = database_url()` (raises `ServicesUnavailable` naming `DATABASE_URL`); `engine = make_engine(url)`.
  - `ui = PgUiStore(engine)`, `tenders = PgTenderStore(engine)`, `backends` = the entry-13 `BackendFactory`.
  - `gateway = Gateway(default_providers(), PgCallLog(autocommit_engine(url)))`.
  - `config = UiConfig(chat_model=env CHAT_MODEL or "claude-sonnet-5-5", stage2_model=env STAGE2_MODEL or "claude-sonnet-5-5", chat_cap_usd=Decimal(env CHAT_DAILY_CAP_USD) or None, prompts=prompt_refs(...))`.
  - `user`: `st.context.headers.get("X-Forwarded-User")`, else env `UI_USER`, else `"local"`, cut to `USER_MAX` (read in the entry file and passed in, so `services.py` stays free of Streamlit).
  - `now = lambda: datetime.now(UTC)`.
- `docs/ARCHITECTURE.md`:
  - 2.1 `app/` row: the modules above.
  - 2.6: session-only history, the cap, Sonnet default.
  - 2.7: the decision rules of UI2 and `crm_status` values.
  - 3 `memos`: the DB9 sentence replaced by the decided order.
  - 3 `approvals`: `decided_by` from the Caddy header (UI3).
  - 5.4 known gaps: remove "inbox order".
  - Doc change, approved by APD10.
- `docs/DECISIONS.md`: the "Inbox order while `fit_score` is null" row (14 Nov) → "Decided via DB9 in APD10".
- `.env.example` (if present): `CHAT_DAILY_CAP_USD=`, `CHAT_MODEL=`, `UI_USER=`, names only.

**Tests.** `default_services()` without `DATABASE_URL` raises `ServicesUnavailable`, and its message holds the name but no value (`monkeypatch` a URL with a password into a bad host: the password is not in `str(exc)` or in the page). `UiConfig` parses the cap (`"0.5"` → `Decimal("0.5")`, empty → None, `"abc"` → a clear error naming the variable). The user function: header wins, then env, then `"local"`; a 300-character header is cut.

**Manual check** (Arthur, or the builder when the entry approves it), after entries 12 and 13, on the `DATABASE_URL` database with at least one memo:

1. `make ui`: the inbox lists the memos in deadline order.
2. Open a memo and open three citations: page text shown and redacted, re-check results shown.
3. Enter human scores: a new version appears.
4. Approve with a comment and reload: the decision stays; a second approve is impossible; `approvals.crm_status = pending`.
5. Contacts page shows rows; the contacts page of an unapproved memo does not.
6. With `CHAT_DAILY_CAP_USD=0.50`, ask one question.

Live model cost at most USD 0.50, inside the entry's USD 5 per-run limit; record it in `BUILD_LOG.md`.

**Done when.** Tests pass, the docs are updated, and the manual check is recorded (or listed as open while entry 13 is not done).

## 4. Risks and edge cases

| Source | Risk or edge case | Handled in |
|---|---|---|
| Tender text is untrusted | Markdown image or link injected through model output or page text, fetched by the browser (zero-click data exfiltration) | UI7; `safe_text.plain` everywhere; no `unsafe_allow_html`; `rendered_md` download only; U4 and U6 tests |
| CLAUDE.md privacy | Contact data in the UI outside the approved view, in session state, or sent to a model by chat | UI8; rule 4; AST and canary tests in U4, U6 and U7; redaction of page excerpts |
| Database rule 2 | A new reader of `contacts` | One named function, no join, whitelist test updated (U7) |
| 2.7 | Two decisions on one tender (double click, two tabs, two users) | Tender row lock, unique `(memo_id)`, the tender-level rule (U3) |
| DB7 | Approving a memo that is being replaced, or a stale page | `stale_memo`, `reanalysis_pending` (U3) |
| 2.7, CLAUDE.md | The approval path reaching the CRM or a model | The UI writes only `approvals`; no `crm/` import; the CRM worker reads `pending` (entry 17) |
| One tender, one deal | A re-analysed tender approved twice | `tender_approved` (UI2) |
| Q16 | `decided_by` trust | The header is trusted only behind Caddy, which overwrites it (deploy.md); locally `UI_USER`; README limitation |
| UI6 | Chat spend | Required cap, no default; overshoot at most one question (about USD 0.20) |
| Streamlit reruns | A model call or write repeated on rerun | Rule 7; rerun tests in U4 and U6 |
| Streamlit defaults | Telemetry to a host the project does not use; tracebacks with data in the browser | `.streamlit/config.toml`; U0 test |
| `st.cache_data` | Shared across sessions; would share data across users | Only `st.cache_resource` for engine and gateway; never data or contacts |
| DB6 retention | Pages purged after closing + 183 days for unapproved tenders | Citation panel: `page_missing`, stored flag kept |
| Schema drift | Old `memos.content` no longer validates | `load_memo` → plain `rendered_md` with a warning (U4) |
| P10 | Re-score on inputs other than the memo's | `inputs_changed` refusal (U5) |
| U5 partial failure | Scores saved, memo not re-scored | Banner and "Re-score" button |
| Time zones | Deadlines shown in UTC | Amsterdam display; date-only rule from `deadline_date_only` |
| Dependency | pyarrow without a wheel for this Intel macOS 12 Mac | U0 check; older pyarrow pin approved; stop if none |
| UI9 | Entry 16 started before entry 13 | Queue dependency changed; fakes keep U0–U7 testable |

## 5. What is still open after this plan

- Q16 (named users) stays Proposed; the UI works with either answer.
- Q17 and the "retry CRM" button: `docs/plans/crm.md`, entry 17.
- The compose `app` service (named in deploy.md), Caddy basic auth and the `X-Forwarded-User` header, binding Streamlit to the internal network only: `docs/plans/deploy.md`, entry 18.
- The other `[human]` items of the memo template (incumbent, milestones, owners, risk overrides, price to win, bid investment): not in v1 (UI4).
- Stored chat history, and using chat or approval disagreements as eval data: not in v1 (UI5).
- An access log for the contacts view (GDPR accountability): not in v1; README limitation.
- Q8 (one memo per lot) is unchanged; the UI shows one memo per tender.
- Entry 16's queue line: change "Depends on: 12, 15" to "Depends on: 12, 13, 15" (UI9).
