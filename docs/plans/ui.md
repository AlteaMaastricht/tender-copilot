# Plan: Streamlit UI (inbox, memo view, approval, human scores, chat, contacts) - file-based

Status: plan, 8 Dec 2026, rewrite of the 7 Dec database-based plan. Nothing in this file is built. Written for an implementer who follows it step by step. Every design choice is made here or listed under "Open decisions". The decisions in section 2 were taken by the decider as Arthur's proxy (APD10, 7 Dec 2026 and 8 Dec 2026).

Read first: `CLAUDE.md`; `docs/ARCHITECTURE.md` 2.1, 2.5, 2.6, 2.7, 2.8, 5.4 and 5.5; `docs/DECISIONS.md` (APD10 and the entries for the agent loop, the prompts, and the redactor); `docs/plans/pipeline.md` P7-P11, P13, P14; `docs/MEMO_TEMPLATE.md`. This plan replaces the earlier database-based ui.md; the database is deferred (AP10, 7 Dec 2026), so the UI reads directly from the files that `scripts/run_tender.py` already writes to `data/eval_memos/<tender_id>/` and from the frozen tender data in `data/snapshot/tenders/<tender_id>/`. Entries 12, 13, 14, 17 and 18 are deferred (roadmap); entry 16 depends on entry 15 only.

## 0. Scope and what already exists

| Part | Module | Status today |
|---|---|---|
| Streamlit entry, navigation, config | `app/streamlit_app.py`, `app/pages/`, `.streamlit/config.toml` | missing (`app/main.py` is the FastAPI health check only) |
| Services (what the pages get: store, gateway, clock, user, cost) | `app/services.py` | missing |
| UI read protocol over `data/eval_memos/` and `data/snapshot/` | `app/store.py` (`FileStore`), `app/paths.py` | missing |
| Inbox filters and order (DB9) | `app/inbox.py`, `app/pages/inbox.py` | missing |
| Approval write path (`data/approvals.jsonl`) and CRM dry run | `app/approvals.py`, `app/crm_dry_run.py` | missing |
| Safe display of untrusted text | `app/safe_text.py` | missing |
| Memo view with citations | `app/memo_view.py`, `app/pages/memo.py` | missing (`pipeline/memo_render.py` is built: `render_markdown`, `source_tag`, `limitation_sentence`, the label tables) |
| Human scores and re-scoring | `app/human.py` | missing (`pipeline/memo_build.rescore` is built) |
| Chat per tender | `app/chat.py`, `app/pages/chat.py` | missing (`pipeline/chat.answer_question` is built) |
| Contacts view for an approved memo | `app/contacts_view.py`, `app/pages/contacts.py` | missing |

This plan builds on the following, unchanged unless a step says so:

- Built: `pipeline/chat.py` (`answer_question`, `ChatTurn`, `ChatResult`); `pipeline/memo_build.py` (`rescore`, `MemoResult`, `REASON_SENTENCES`); `pipeline/memo_input.py` (`HumanScores`, `MemoInputs`, `tenderned_url`); `pipeline/memo_render.py`; `pipeline/citations.py` (`verify_redacted_citation`, `PageText`, `PageLookup`); `pipeline/inputs.py` (`DocsView`, `tagged_documents`, `document_tags`, `page_lookup`); `pipeline/prompt_specs.py` (`prompt_refs`); `pipeline/filter.py` (`working_days_after` is public); `agent/tools.py` (`CHAT_TOOLS`, `contact_keys`, `ToolBackend`); `agent/fakes.py` (`FakeBackend`, `PLANTED_CONTACT`, `INJECTION`); `llm/client.py` (`Gateway`, `CallContext.new_run`); `llm/redact.py` (`Redactor.from_contacts`); `tests/fakes.py` (`FakeProvider`, `make_gateway`, `reply`); `tests/test_memo_build.py` (`memo_case`, `run`, `DRAFT`, `REASON`).
- Data on disk, written by `scripts/run_tender.py` (not by this plan). Per tender in `data/eval_memos/<tender_id>/`:
  - `run.json`: `tender_id`, `snapshot_version`, `snapshot_sha256`, `kb_version`, `search_mode`, `stage1_model`, `stage2_model`, `run_id`, `stages_completed`, `recommendation`, `cost_by_stage`, `cost_usd`.
  - `extraction.json`: an `ExtractionOutput`.
  - `matching.json`: a `MatchingOutput`.
  - `memo.json`: a `Memo` (section 5.4 of ARCHITECTURE).
  - `memo.md`: the rendered Markdown.
  Per tender in `data/snapshot/tenders/<tender_id>/`:
  - `tenderned.json`: the publication detail, source of `sluitingsDatum` and `nationaalOfEuropeesCode`.
  - `documents.json`: `documents_access` and a list of `{document_id, doc_key, filename, doc_type, is_current, published_at, extraction_status, page_kind, language}`.
  - `pages/<doc_key>.jsonl`: one line per page, `{page_no, text}`; `page_label` is absent for PDFs and present for XLSX and PPTX (see 2.10 of ARCHITECTURE).
  - `contacts.json`: `[{org_name, contact_name, email, phone, role}]`. Personal data.
  - `notice.xml`: the notice XML, not read by the UI.

Not covered here: the daily job (`jobs/daily.py`), the Postgres schema (`docs/plans/database.md`, roadmap), HubSpot (`docs/plans/crm.md`, roadmap), the compose `app` service, Caddy and the VM (`docs/plans/deploy.md`, roadmap). This UI runs locally against the frozen snapshot and the already-written memo runs.

### Fixed rules for every step

1. Streamlit is imported only in `app/streamlit_app.py` and `app/pages/*.py`. All logic lives in plain modules (`app/store.py`, `app/paths.py`, `app/inbox.py`, `app/approvals.py`, `app/crm_dry_run.py`, `app/memo_view.py`, `app/human.py`, `app/chat.py`, `app/safe_text.py`, `app/contacts_view.py`, `app/services.py`) that tests import without a Streamlit runtime. A test walks the ASTs under `app/` and fails on any other `streamlit` import.
2. No database. `app/` does not import `sqlalchemy`, `psycopg` or anything from `db/`. A test enforces this. The only disk writes the UI makes are the approvals file (U2), the CRM dry-run JSON (U2), the human-scores file (U4), a new memo-version JSON and a current pointer (U4). Every path is under `data/` and is git-ignored (U0). Amended 10 Dec 2026 (APD21, docs/plans/ui_db.md): app/ may import from db/ only in app/store_db.py, which is used only when UI_STORE=db; sqlalchemy and psycopg stay forbidden in every app/ file. File mode is unchanged.
3. Model calls happen in two places only: chat (`pipeline.chat.answer_question`) and re-scoring (`pipeline.memo_build.rescore`). Both get a `StepEnv` whose gateway is `llm.client.Gateway`. `app/` imports no provider SDK and holds no prompt text. Prompts are loaded as `PromptRef`s from `prompts/` (`chat_v1`, `memo_reason_v2`, through `prompt_refs`). Their version is logged on every call and recorded on every new memo version.
4. Contacts. The pages read `contacts.json` only on the contacts page, through `app/contacts_view.contacts_for_approved_memo`. No contact value goes into `st.session_state`, a Streamlit cache, chat input or history, a log line or an error message. The tender's `Redactor` is built once per page through `Redactor.from_contacts(contacts.json rows)` and used by the memo view and the chat to redact page text and to re-check quotes. It never displays names.
5. Untrusted text means tender and page text, model output and staff comments. It is shown only through `app/safe_text.plain`, as escaped Markdown, or in `st.dataframe` / `st.text` cells as plain text. Never `unsafe_allow_html`, never `st.html`, never `st.markdown(memo.md body)`. A link target is either built by code (`pipeline.memo_input.tenderned_url`) or passes `safe_url` (https only).
6. The UI writes exactly four things: one line appended to `data/approvals.jsonl` (`append_decision`), a `data/eval_memos/<tender_id>/human_scores.json` upsert (`save_human_scores`), a new `data/eval_memos/<tender_id>/memo_v<N>.json` plus a `memo_current.json` update after a re-score (`save_memo_version`), and a `data/crm_dry_run/<tender_id>.json` file after an approved line is written for a bid memo (`write_crm_dry_run`). No network write, no `crm/` import, no HubSpot call. A test enforces the write-path list.
7. Streamlit reruns the whole script on every interaction. A model call or a file write runs only inside a form submit or a `chat_input` handler, and only once per submit. Each submit gets a key in `st.session_state`, so a rerun does not repeat it.
8. Tests use the fake file tree in `tests/fixtures/eval_memos/` and `tests/fixtures/snapshot/`, `FakeProvider` and `FakeBackend`, and test pages with `streamlit.testing.v1.AppTest`. Services go in through `at.session_state["services"]` before `at.run()`. No network, no keys. Data is synthetic (tender 42, IDs from 9001) and the contact canary is `PLANTED_CONTACT`.
9. Done means for every step: `make test` passes and `make lint` is clean. No step depends on `TEST_DATABASE_URL`.

## 1. Dependencies to approve

Today is 8 Dec 2026, so "at least 14 days old" means uploaded on or before 24 Nov 2026. Upload dates and licence were read on pypi.org on 7 Dec 2026 and are still valid.

| Package | Version | Released | Licence | Needed for |
|---|---|---|---|---|
| streamlit | 1.67.0 | 5 Nov 2026 | Apache-2.0 | The UI (in the CLAUDE.md stack). Requires Python >= 3.11; `uvicorn<1` and `starlette<2` fit the locked 0.54.0 and 1.10.0 |

Lock mechanism. The global `[tool.uv] exclude-newer = "2026-10-30T00:00:00Z"` stays. Add a per-package cutoff, `exclude-newer-package = { streamlit = "2026-11-23T00:00:00Z" }` (uv 0.13.6 is installed). Every transitive package then still resolves under the 30 Oct cutoff, and `uv lock` must leave every already-locked version unchanged. The builder checks this in the lock diff. If uv rejects the key, pin `streamlit==1.66.1` instead (21 Oct 2026, Apache-2.0, inside the global cutoff) and record that.

New transitive packages, expected: pandas, pyarrow, altair, narwhals, pydeck, protobuf, pillow, requests, urllib3, charset-normalizer, idna, websockets, python-multipart, itsdangerous, jsonschema (+ referencing, rpds-py, attrs, jsonschema-specifications), python-dateutil, six, tzdata. watchdog is not installed on Darwin. Approved in advance when the licence is MIT, BSD, Apache-2.0, PSF, ISC, LGPL or MPL. Pillow's `MIT-CMU` is a permissive MIT-family licence and is approved here. The builder lists every new package with version and licence in the step report and stops on GPL, AGPL or an unknown licence. pyarrow must have a wheel for this Intel Mac (macOS 12, x86_64) and for linux x86_64. If the resolved version has none, pin the newest pyarrow `>=12, !=25.0.0` released before 30 Oct 2026 that has both (approved). If none exists, stop and report.

Considered, not recommended:

| Package | Version | Released | Why not |
|---|---|---|---|
| streamlit | 1.68.0 | 1 Dec 2026 | 7 days old on 8 Dec |
| streamlit-authenticator | n/a | n/a | One shared login, no user table; a password check adds a dependency for nothing |
| FastAPI + Jinja pages | (installed) | n/a | No new package, but several times the code for forms, chat and tables. Arthur's stack names Streamlit |

## 2. Open decisions for Arthur

All decided by the decider as Arthur's proxy (APD10, 7 Dec 2026, and 8 Dec 2026 for the file-based rewrite). The steps are written for these answers.

| # | Question | Recommendation | Consequence of each option | Step |
|---|---|---|---|---|
| UI1 (Decided APD10) | Streamlit version and how it gets past the 30 Oct lock cutoff. | 1.67.0 through `exclude-newer-package`; fallback 1.66.1. | **1.67.0:** what Arthur asked for (newest >= 14 days); transitive packages still resolve under the old cutoff. **Move the global cutoff to 23 Nov:** simpler, but `uv lock` may move other transitive versions. **1.66.1:** no lock-policy change, one release older. | U0 |
| DB9 (Decided APD10) | Inbox order while `fit_score` is null. | Default: `deadline_at` ascending (unknown last), then `fit_score_max` desc, then `fit_score_min` desc, then `tender_id`. A selector offers "Fit, best case", "Fit, worst case" and "Newest memo". The fit shows as `min-max`, or as the total once all seven dimensions are scored. | **Deadline first:** every memo in the eval set is `needs_review` with a null total, so the fit cannot order the inbox; the deadline is what the bid team works against. **`fit_score_max` first:** optimistic. **Nulls last:** hides almost everything. | U1 |
| UI2 (Decided APD10) | What may be decided, and when. | Approve means "we bid"; a CRM write is a dry run only (no HubSpot call in entry 16). Reject means "we do not bid". A decision is final per memo version (no undo). Once any memo version of a tender is approved, no further decision is possible on that tender. After a rejection, a later memo version can be decided again. Refused: a memo that is not current; a tender that is cancelled; the extraction says the tender is not `memo_ready`; approve once the known deadline has passed (reject stays allowed). A comment is required for reject, and for approve on a `no_bid` memo. The human may approve a `needs_review` or `no_bid` memo. | **Final and tender-level:** an audit trail that does not change, and at most one dry-run deal per tender. **Undo:** rewrites the record. **Per-version:** a re-analysed tender could be approved twice. | U2 |
| UI3 (Decided APD10) | Where `decided_by` comes from. | The `X-Forwarded-User` header (set to one shared name by Caddy once the VM exists, roadmap); without the header, env `UI_USER`, else `"local"`. Never a free-text field. | **Header:** works for named users later without a code change. **Text field:** anyone types anything. **Fixed constant:** honest for one login, useless later. | U2, U6 |
| UI4 (Decided APD10) | Which `[human]` memo items the UI edits in v1. | The three human fit scores (`win_probability`, `commercial`, `strategic_value`, 1-5 or not scored) with a rationale each (<= 400 characters). Editable only while the tender is `memo_ready`, not cancelled, and no memo of the tender is approved. Saving re-scores (P10 `rescore`) and writes a new memo-version JSON. Other `[human]` columns stay empty. | **Scores only:** the only human items that change the recommendation; no staff names stored. **All items:** a full bid-planning form, owner names to protect. | U4 |
| UI5 (Decided APD10) | Chat history: stored or session only. | Session only (`st.session_state`, per tender, per browser session). No file on disk. Cost stays in the gateway's `llm_calls` log. | **Session:** no schema change, no stored model text that could hold redaction misses. **File:** would need a retention rule and a redaction policy. | U5 |
| UI6 (Decided APD10) | Chat spend control and model. | `CHAT_DAILY_CAP_USD` from the environment, no default. Unset means chat is off with a message. Before each question, the sum of today's chat-stage `cost_usd + failed_send_estimate_usd` must be below the cap; overshoot is at most one question. Model `CHAT_MODEL`, default `claude-sonnet-5-5`. Loop limits unchanged (8 steps, 80,000 tokens, about USD 0.20 worst case per question). Questions are 1-2,000 characters. Re-scoring is not capped: at most one `memo_reason` call per human save. | **Required cap:** no surprise spend. **Default cap:** sets a budget by stealth. **Haiku:** cheaper, weaker. | U5 |
| UI7 (Decided APD10) | How the memo is shown. | A structured view built from `memo.json` (`Memo`): metrics, `st.dataframe` tables, text through `safe_text.plain`. A citation panel shows each quote with its source tag, the stored `verified` flag, a display-time re-check, and the redacted page text. `memo.md` is a download only, never rendered. | **Structured:** model and tender text cannot form a Markdown image or link. **Render memo.md:** one line, but `render_markdown` only escapes `|` and newlines, so a tender can make the browser fetch an image URL. | U3 |
| UI8 (Decided APD10) | Contacts in the UI. | A separate Contacts page, opened from a memo whose tender has an approved line in `data/approvals.jsonl`. It shows `org_name`, `contact_name`, `email`, `phone`, `role` as plain text, with no cache and no session state. `contacts_for_approved_memo(tender_id)` checks the approvals file first; `[]` otherwise. | **Approval-gated:** the bid team can reach the buyer after deciding to bid. **On every memo:** data shows for tenders nobody chose. **Not at all:** the team reads TenderNed by hand. | U6 |

Decisions taken in this plan without asking:

- The approvals file is `data/approvals.jsonl`, one JSON object per line, append-only, UTF-8, no trailing comma. Schema: `{"schema":"approval.v1","tender_id":int,"memo_version":int,"memo_sha256":str,"decision":"approved"|"rejected","decided_by":str,"comment":str|null,"decided_at":iso8601,"recommendation":str,"crm_status":"pending"|"not_applicable"}`. `memo_sha256` is the sha256 of the bytes of the memo-version JSON used for the decision; re-scoring writes a new version and so a new sha, which is how we know a stored decision belongs to the exact memo text that was seen. Writes take a POSIX advisory lock (`fcntl.flock`) on the file for the duration of the append; reads do not lock. `pending` on an approval means "a CRM dry run is due"; U2 writes the dry run inside the same submit, after the append succeeds. The race window is: two tabs could pass the "already decided" check before either appends. Under one shared login this is unlikely; the file layout plus the lock guarantee a single line is ever written per tender once the first appender wins, because every reader scans by `tender_id` and the first approval blocks later ones. A test exercises this (U2).
- The CRM dry-run file is `data/crm_dry_run/<tender_id>.json`. Schema: `{"schema":"crm_dry_run.v1","tender_id":int,"memo_version":int,"decided_at":iso8601,"deal":{...}}`. The `deal` is built by `app/crm_dry_run.build_payload`, which reads `MemoRecord` and `tenderned.json` for title, buyer, deadline, value, fit score and recommendation, and the memo's TenderNed URL. No contact data. One file per tender; a second approval cannot happen, so the file is written at most once (idempotent by overwrite with the same content; the step tests that a rerun writes identical bytes).
- `app/paths.Paths` is the one place that holds the data roots: `DATA_ROOT` (default `data/`), `EVAL_MEMOS = DATA_ROOT/eval_memos`, `SNAPSHOT = DATA_ROOT/snapshot`, `APPROVALS = DATA_ROOT/approvals.jsonl`, `CRM_DRY_RUN = DATA_ROOT/crm_dry_run`. The services object carries one `Paths` instance; tests override it with a temp dir.
- Memo versions in the file layout. `scripts/run_tender.py` today writes a single `memo.json`. The UI never overwrites it. A re-score writes `memo_v<N>.json` (N = 2, 3, ...) and a `memo_current.json` pointer `{"version":N,"filename":"memo_v<N>.json","sha256":"..."}`; `memo.json` is treated as version 1 when no `memo_current.json` exists. `FileStore.versions(tender_id)` returns every memo file, newest first, by `(version, filename)`. The old `memo.json` and its `rendered_md` stay unchanged on disk; its `memo.md` download still works.
- `extraction.json` tells the UI the tender is `memo_ready` by its presence (together with `run.json.stages_completed` containing `"memo"`). A `run.json` whose `stages_completed` omits `"memo"` is listed in the inbox as "re-analysis pending" and is not approvable.
- `TenderStatus` is derived from `run.json.stages_completed` (`memo_ready` if `"memo"` is in the list, else `"reanalysis_pending"`). `is_cancelled` is derived from a top-level `cancelled: true` key in `run.json` when present, else `false`. (Nothing in the current snapshot sets it; the flag is kept so the UI can show cancellations when the daily job writes them later.)
- A memo whose JSON no longer validates against `Memo` (schema change) is shown as `memo.md` in `st.text` (plain) with a warning. Decisions stay possible.
- `pipeline/filter.working_days_after` is already public; the UI calls it directly for "working days left" (ARCHITECTURE 5.4).
- The UI's gateway and call log run against `data/llm_calls/<date>.jsonl` (one file per UTC date, append-only). `app/services.cost_today(stage)` reads today's file (and only today's, so files from older runs are ignored), sums `cost_usd + failed_send_estimate_usd` for the given stage, and returns a `Decimal`. This stays inside the "no database" rule and is the only state the chat cap needs.

## 3. Build steps

Seven steps (U0-U6), one builder call and one review each, in order. They are built in queue entry 16. No step depends on a database. The manual check in U6 needs a tender with `memo.json` on disk (the `data/eval_memos/427081/` tender is a working example).

### U0. Dependency, Streamlit config, entry file, boundary tests, git-ignore

**Files.**

- `pyproject.toml`: `"streamlit==1.67.0"`; `[tool.uv] exclude-newer-package = { streamlit = "2026-11-23T00:00:00Z" }` (UI1). `uv.lock` regenerated with `uv lock`. Install with `uv sync --locked --extra dev` (the only network call).
- `.streamlit/config.toml`:
  ```toml
  [browser]
  gatherUsageStats = false      # no telemetry: a host the project does not use
  [server]
  headless = true
  address = "127.0.0.1"
  port = 8501
  enableXsrfProtection = true
  maxUploadSize = 1             # the UI takes no uploads
  [client]
  showErrorDetails = "none"     # no tracebacks with data in the browser
  toolbarMode = "viewer"
  [runner]
  magicEnabled = false
  ```
  Check the accepted value of `showErrorDetails` with `streamlit config show`.
- `.gitignore`: add `data/approvals.jsonl`, `data/crm_dry_run/`, `data/llm_calls/`, `data/eval_memos/*/human_scores.json`, `data/eval_memos/*/memo_v*.json`, `data/eval_memos/*/memo_current.json`. (The existing `data/raw/` and `data/run_queue.log` entries stay. `data/snapshot/` and `data/eval_memos/<id>/{run,extraction,matching,memo}.json`/`memo.md` are not git-ignored: they are produced by `scripts/run_tender.py`, which Arthur commits.)
- `app/streamlit_app.py`: `st.set_page_config(title="Tender Copilot")`. Then `services = st.session_state.get("services") or default_services()`. `default_services()` is wrapped in `st.cache_resource` for the gateway only, never for data. Then `st.navigation` over `app/pages/inbox.py` (default), `memo.py`, `chat.py`, `contacts.py`, each a stub that says "not built yet". A `ServicesUnavailable` error shows a message that names the missing env variable (never its value) and stops.
- `app/services.py`: `class ServicesUnavailable(Exception)`; `default_services()` raises it for now (U6 fills it in). The dataclass `Services` is defined here (U1 adds its fields).
- `app/paths.py`: `Paths` dataclass as above. `default_paths()` returns `Paths(DATA_ROOT=Path("data"))`.
- `Makefile`: `ui:  ## start the Streamlit UI` -> `$(BIN)/streamlit run app/streamlit_app.py`.

**Tests** (`tests/test_ui_boundaries.py`, `tests/test_ui_app.py`):

- The config file parses with `tomllib`. `gatherUsageStats` is false, `enableXsrfProtection` true, `showErrorDetails` off.
- AST walk over `app/`: `streamlit` imported only in the entry and `app/pages/`. No `sqlalchemy`, `psycopg`, `anthropic`, `mistralai`, `openai` or `crm` import anywhere in `app/`, and no import from `db/`.
- The write-path AST test: only `app/approvals.py`, `app/crm_dry_run.py` and `app/human.py` contain write calls (`open(..., "a")`, `open(..., "w")`, `Path.write_text`, `Path.write_bytes`, `fcntl.flock`). No other module in `app/` writes.
- `AppTest.from_file("app/streamlit_app.py")` without services and without any env variable shows the stub message, raises no exception, and the message holds no path or secret.
- `.gitignore` contains every entry added above.

**Done when.** Tests pass. `make ui` starts locally and shows the stub. The step report lists every new locked package with version and licence, and shows that no existing locked version changed.

---

### U1. File store, inbox

**Files.** `app/store.py`:

```python
@dataclass(frozen=True, slots=True)
class InboxRow:
    tender_id: int
    memo_version: int                  # highest memo_v<N> if any, else 1 (memo.json)
    memo_sha256: str
    memo_created_at: datetime          # file mtime of the memo version
    title: str
    buyer_name: str
    status: str                        # "memo_ready" | "reanalysis_pending"
    is_cancelled: bool
    deadline_at: datetime | None       # tenderned.json sluitingsDatum, Amsterdam
    deadline_has_time: bool
    documents_access: str
    recommendation: str                # from memo.json "recommendation"
    fit_score: int | None              # from memo.json "fit.total"
    fit_score_min: int
    fit_score_max: int
    confidence: str                    # memo.json "confidence"
    citations_total: int
    citations_verified: int
    memo_decision: str | None          # from approvals.jsonl for this memo_sha256
    tender_approved: bool              # any approved line for this tender_id

@dataclass(frozen=True, slots=True)
class MemoRecord:
    tender_id: int
    version: int
    is_current: bool
    created_at: datetime
    memo_sha256: str
    content: Mapping[str, Any]         # the memo.json dict, validated into Memo by memo_view
    rendered_md: str                   # memo.md when version == 1, else the re-rendered md
    prompt_version: str
    model: str
    tender_status: str
    is_cancelled: bool
    deadline_at: datetime | None
    deadline_has_time: bool
    tenderned_id: str | None
    documents_url: str | None
    documents_access: str

@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    tender_id: int
    memo_version: int
    memo_sha256: str
    decision: Literal["approved", "rejected"]
    decided_by: str
    comment: str | None
    decided_at: datetime
    recommendation: str
    crm_status: Literal["pending", "not_applicable"]

@dataclass(frozen=True, slots=True)
class VersionRow:
    version: int
    created_at: datetime
    recommendation: str
    fit_score_min: int
    fit_score_max: int
    memo_sha256: str
    decision: str | None

class FileStore:
    """Reads from data/eval_memos/ and data/snapshot/. No cache (Streamlit cache_resource is for
    gateway only, rule 2). Each call opens the files it needs."""
    def __init__(self, paths: Paths) -> None: ...
    def inbox(self) -> list[InboxRow]: ...                       # one row per tender with a memo
    def memo(self, tender_id: int, version: int | None = None) -> MemoRecord | None: ...
    def current_version(self, tender_id: int) -> int | None: ...
    def versions(self, tender_id: int) -> list[VersionRow]: ...  # newest first
    def tender_display(self, tender_id: int) -> TenderDisplay | None: ...  # buyer, title, docs, deadline
    def docs(self, tender_id: int) -> DocsView: ...              # pipeline/inputs.DocsView over pages/*.jsonl
    def approvals_for_tender(self, tender_id: int) -> list[ApprovalRecord]: ...
```

Reading rules, all in `FileStore`:

- `inbox`: walk `paths.EVAL_MEMOS.iterdir()`, keep every directory with a numeric name that holds `memo.json` or `memo_current.json`. For each, read `run.json`, `tenderned.json` and the current memo JSON. Status is `memo_ready` when `run.json["stages_completed"]` includes `"memo"`, else `reanalysis_pending`. `is_cancelled` from `run.json.get("cancelled", False)`. `deadline_at` is parsed from `tenderned.json["sluitingsDatum"]` with Europe/Amsterdam; `deadline_has_time` is True when the parsed value has a non-zero time component (fallback: if `sluitingsDatum` is a date without a time, `deadline_has_time=False` and the parser fills 23:59). `documents_access` from `data/snapshot/tenders/<id>/documents.json` (`documents_access` key). The memo fields come straight from the memo JSON; `memo_sha256` is `sha256(file_bytes).hexdigest()`. `memo_decision`/`tender_approved` are derived from `approvals_for_tender`.
- `memo`: when `version is None`, read `memo_current.json` to get the current filename, else `memo.json`. Otherwise read the matching `memo_v<N>.json` (or `memo.json` for N=1 when no `memo_current.json` exists). `is_current` is True when the file matches the current pointer.
- `versions`: list `memo.json` and all `memo_v*.json` with `(version, mtime, recommendation, fit, sha256)`; add the decision from `approvals_for_tender`.
- `approvals_for_tender`: open `data/approvals.jsonl` read-only, scan every line, keep those with the given `tender_id`. Validate each line against `ApprovalRecord`; a malformed line is logged once and skipped.
- `docs`: returns a lazy `DocsView` whose `pages(document_id)` opens `data/snapshot/tenders/<id>/pages/<doc_key>.jsonl` once and reads only the needed line. Document metadata comes from `documents.json`.

`app/inbox.py`:

```python
View = Literal["to_decide", "decided", "closed_or_cancelled", "all"]
Order = Literal["deadline", "fit_best", "fit_worst", "newest"]
def visible(rows, view: View, now: datetime) -> list[InboxRow]
def ordered(rows, order: Order) -> list[InboxRow]            # DB9
def working_days_left(deadline_at: datetime | None, now: datetime) -> int | None
def badges(row: InboxRow, now: datetime) -> list[str]
def fit_text(row: InboxRow) -> str                            # "64" or "47-79" or "unscored"
```

`app/pages/inbox.py`: view tabs, order selector, one row per tender: title (plain), buyer, recommendation label (`RECOMMENDATION_LABEL`), fit text, confidence, deadline (Amsterdam) with working days left, citations "verified/total", badges. Each row links to the memo page through `st.query_params` (`?tender=<id>` or `?tender=<id>&version=<N>`).

**Rules.**

- `to_decide`: not cancelled, deadline unknown or later than now, `tender_approved` false, `memo_decision` null. `decided`: `memo_decision` set or `tender_approved`. `closed_or_cancelled`: cancelled, or deadline passed.
- `ordered("deadline")` is DB9: `(deadline_at is None, deadline_at, -fit_score_max, -fit_score_min, tender_id)`.
- `badges`: "re-analysis pending" when status is `reanalysis_pending`; "documents not accessible" when `documents_access != "tenderned"`; "awaiting human scores" when `fit_score` is null; "cancelled"; "closed".
- `working_days_left`: Monday to Friday from today (Amsterdam) to the deadline date, by `pipeline.filter.working_days_after`. `None` for an unknown deadline; 0 on the closing day; negative becomes "closed".

**Tests** (`tests/test_ui_inbox.py`):

- The DB9 order on five fixture rows (two without a deadline, two equal deadlines with different `fit_score_max`, one with a total); each view's membership, including a `reanalysis_pending` tender in `to_decide` with its badge and a tender approved in an earlier version in `decided`; working days across a weekend and on the closing day; `fit_text` for a total, a range and "unscored".
- `FileStore.inbox` over a fixture tree with three tenders (one with `memo.json` only, one with `memo_current.json` pointing at `memo_v2.json`, one with `stages_completed` not containing `"memo"`): three rows with the right `memo_version` and `status`, in `(tender_id)` order.
- `FileStore.approvals_for_tender` reads `data/approvals.jsonl` and ignores a malformed line (a JSON with the wrong fields).
- `FileStore.docs(tender).pages(doc_id)` opens exactly one `.jsonl` file (a fake counting accesses).
- AppTest: the inbox page with a `FileStore` on the fixture tree shows the three tenders in DB9 order. A title holding `![x](https://evil.example/a.png)` shows escaped (U3's `plain` is used here first; U3 builds the actual function and the AppTest references it).

**Done when.** Tests pass.

---

### U2. Approval write path and CRM dry run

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
def decide(store: FileStore, paths: Paths, tender_id: int, version: int,
           decision: Literal["approved", "rejected"], *, user: str,
           comment: str | None, now: datetime) -> ApprovalRecord
def append_decision(paths: Paths, record: ApprovalRecord) -> None    # fcntl-locked append
```

`app/crm_dry_run.py`:

```python
def build_payload(record: MemoRecord, tender: TenderDisplay, approval: ApprovalRecord) -> dict
def write_crm_dry_run(paths: Paths, tender_id: int, payload: dict) -> Path
```

**Rules (UI2).**

- `decide` validates input before writing: `user` non-blank and <= `USER_MAX` (`bad_user`); `comment` stripped of control characters other than `\n`, <= `COMMENT_MAX` (`comment_too_long`), required for a rejection and for an approval of a `no_bid` memo (`comment_required`).
- Then, in one locked section (`fcntl.flock(approvals.jsonl, LOCK_EX)`):
  1. `record = store.memo(tender_id, version)`. Not found -> `unknown_memo`.
  2. Refuse in order: `is_current` false -> `stale_memo`; `is_cancelled` -> `cancelled`; `status != "memo_ready"` -> `reanalysis_pending`; a line with the same `memo_sha256` already in the file -> `already_decided` (return the existing record); an approved line on any memo of the tender -> `tender_approved`; `decision == "approved"` and the deadline is in the past -> `closed`.
  3. Append one JSON line with the record, fsync, release the lock.
- After the append, still inside the submit handler:
  - If approved and `recommendation != "no_bid"`: `write_crm_dry_run(paths, tender_id, build_payload(record, tender, approval))`. For an approve on a `no_bid` memo, no dry run is written (the memo says no bid; the human overrode but the CRM deal is for bids). A second approval cannot happen, so the file is written at most once; on re-run (AppTest `run()` again) it is already there and is not rewritten.
  - If rejected, nothing more is written. `crm_status = "not_applicable"`.
- `app/approvals.py` and `app/crm_dry_run.py` are the only modules that open `approvals.jsonl` for write or `crm_dry_run/*.json` for write (U0 AST test). Neither imports `crm/`.
- `crm_dry_run.build_payload` reads only `MemoRecord`, `TenderDisplay` and `ApprovalRecord` fields; no contact data. The payload keys are `tender_id`, `memo_version`, `title`, `buyer_name`, `deadline_at`, `estimated_value_eur`, `fit_score`, `fit_score_min`, `fit_score_max`, `recommendation`, `tenderned_url`, `memo_sha256`, `decided_at`, `decided_by`, `comment`. A test exercises every key.

**Tests** (`tests/test_approvals.py`, `tests/test_crm_dry_run.py`, over a temp `Paths`):

- Approve a current `memo_ready` memo -> one line in `approvals.jsonl`, `crm_status=pending`, `decided_by` the given user, `decided_at==now`, and `data/crm_dry_run/<tender>.json` written with the expected payload. Reject with a comment -> one line, `not_applicable`, no CRM dry-run file.
- Each refusal code, one test each. Every refusal leaves the file unchanged.
- A second approve on the same memo (same `memo_sha256`) -> `already_decided` with the first record; still one line.
- Approved v1, then v2 becomes current -> deciding v2 gives `tender_approved`. Rejected v1, v2 current -> v2 can be approved (two lines, one approved; the v2 approval writes the CRM dry-run file with the v2 payload).
- Closed tender: approve -> `closed`; reject -> allowed.
- Comment rules: reject without a comment refused; approve on `bid` without a comment allowed; approve on `no_bid` without a comment refused; 1,001 characters refused; a NUL character stripped.
- Concurrency: two threads with two `FileStore` instances calling `decide` for the same memo in parallel (both pass step 1 and 2 before either appends). Exactly one line is written; the other thread raises `already_decided` with the first record. (The test uses a `threading.Barrier` to force the race; the `fcntl.flock` under step 3 makes it deterministic.)
- Rerun in the same session (AppTest `run()` twice after one submit) writes no second line and no second CRM file.
- `build_payload` with a tender missing the TenderNed detail still works: `deadline_at` is null, `estimated_value_eur` is null; the payload still validates.
- AST test: `app/approvals.py` and `app/crm_dry_run.py` import nothing from `crm/`.

**Done when.** Tests pass.

---

### U3. Memo view with citations and the decision form

**Files.**

- `app/safe_text.py`:
  ```python
  def plain(text: str) -> str         # backslash-escape \ ` * _ { } [ ] ( ) # + - . ! | < > ~ $ :
                                      # newlines kept as Markdown line breaks
  def safe_url(url: str | None) -> str | None   # https only, a host, no credentials, no whitespace
  ```
- `app/memo_view.py`:
  ```python
  @dataclass(frozen=True, slots=True)
  class CitationView:
      tag: str                         # pipeline.memo_render.source_tag(...)
      quote: str
      stored_verified: bool | None
      recheck: Literal["passed", "failed", "page_missing"]
      page_label: str | None
      page_text: str | None            # redacted with the tender's Redactor
  def load_memo(record: MemoRecord) -> Memo | None             # None: stored JSON no longer validates
  def citation_views(memo: Memo, docs: DocsView, redactor: Redactor) -> list[CitationView]
  def sections(memo: Memo, now: datetime) -> MemoSections     # rows for each table, plain strings
  def build_redactor(paths: Paths, tender_id: int) -> Redactor  # reads contacts.json; not shown
  ```
- `app/pages/memo.py`: reads `?tender=<id>` and optional `?version=<N>`.
  - Header: title, buyer, TenderNed link (`tenderned_url`), version N of M with links to older versions (read-only), and the badges of U1. For `documents_access != "tenderned"`, a "documents not accessible" box with the buyer platform link when `safe_url(documents_url)` passes.
  - Section 1, advice: label, reason sentence, reasons; confidence; fit (total or range, "awaiting human scores").
  - Section 2, deadlines: submission deadline in Amsterdam, `[TenderNed API]`, date only when `deadline_has_time` is false, working days left.
  - Section 3, the seven fit dimensions.
  - Sections 4 and 4b, the knock-out table and the commitments, labels from `STATUS_LABEL`.
  - Section 5, the award table. Section 6, risks. Section 7, Q&A questions (Dutch).
  - Limitations through `pipeline.memo_render.limitation_sentence`.
  - A "Citations" panel, one expander per `CitationView`: tag, quote, stored flag, re-check result, then the redacted page text in `st.text`.
  - The decision area (U2): current decision(s) per version with user, time and comment; `crm_status` read-only; otherwise two buttons in one `st.form` (Approve (bid) / Reject (no bid)) and a comment box, disabled with the refusal reason when `decide` would refuse. On submit, `decide(...)` with `services.user()` and `services.now()`; any `DecisionRefused` is shown as a sentence per code.
  - "Download memo (Markdown)" with `rendered_md` (`st.download_button`, `text/markdown`).

**Rules.**

- Every string from the memo, the page or a comment passes through `plain` before `st.markdown`, or is shown in `st.dataframe` / `st.text`. Source tags are built by code (`pipeline.memo_render.source_tag`) and pass through `plain` too.
- `build_redactor` reads `data/snapshot/tenders/<id>/contacts.json`, builds `Redactor.from_contacts(rows)`, and returns it. Contact values stay inside the Redactor; nothing is shown and nothing is written to session state. A test checks that the Redactor replaces `PLANTED_CONTACT` in a page.
- Re-check: `verify_redacted_citation(c, docs.pages(document_id)[page], redactor)`. When the result differs from the stored flag, show "verification differs from when the memo was built". When the page is gone (an evictable snapshot or a tender without documents), show `page_missing` and keep the stored flag. The re-check never changes the stored memo.
- `load_memo` returns `None` for an invalid stored memo. The page then shows a warning and `rendered_md` in `st.text`; decisions stay possible.

**Tests** (`tests/test_safe_text.py`, `tests/test_memo_view.py`, AppTest in `tests/test_ui_memo_page.py`):

- `plain` on hostile strings: `![x](https://evil.example/a.png)`, `[click](javascript:alert(1))`, `<img src=x onerror=alert(1)>`, `<script>`, `[a]: https://evil.example`, `:red[x]`, `$\href{https://evil.example}{x}$`. Afterwards, every `[ ] ( ) < > ! $` is preceded by a backslash. `safe_url` rejects `javascript:`, `http:`, `https://user:pw@host` and whitespace.
- AppTest: a memo whose summary, a risk text and a quote hold `![x](https://evil.example/a.png)`. No markdown element body contains an unescaped `](`, and no element is an image.
- `citation_views`: a verified quote passes the re-check; a quote whose page holds `PLANTED_CONTACT` email text shows `[EMAIL]` in `page_text`, never the address; a missing page gives `page_missing`; a stored `True` whose page text changed gives `failed` and the warning.
- `FileStore.docs(tender).pages(doc_id)` loads pages of one document only (a docs fake counts accesses).
- AppTest of the decision form: approve with fakes writes one line in `approvals.jsonl`; a rerun of the page (AppTest `run()` again) writes nothing more; a stale memo shows the "a newer memo exists" sentence; a cancelled tender shows no enabled buttons.
- AppTest: no value of `PLANTED_CONTACT` in any element or in `session_state`, after rendering a memo of a tender with planted contacts.
- An invalid stored memo shows the warning and the plain `rendered_md`.

**Done when.** Tests pass.

---

### U4. Human scores and re-scoring

**Files.**

- `app/human.py`:
  ```python
  class RescoreRefused(Exception): code: Literal["locked", "reanalysis_pending", "inputs_changed"]
  def editable(record: MemoRecord, tender_approved: bool, decided: bool) -> bool
  def result_from_record(record: MemoRecord, memo: Memo) -> MemoResult
  def read_human_scores(paths: Paths, tender_id: int) -> HumanScoresOnDisk | None
  def save_human_scores(paths: Paths, tender_id: int, scores: HumanScores, *, updated_by: str, now: datetime) -> None
  def save_memo_version(paths: Paths, tender_id: int, new_result: MemoResult) -> int   # the new N
  def save_and_rescore(services: Services, tender_id: int, scores: HumanScores) -> int   # new version N
  ```
- `pipeline/memo_input.memo_inputs_from_files(paths: Paths, tender_id: int, human: HumanScores | None) -> MemoInputs` (extracted and moved into `pipeline/memo_input.py` so the UI and `scripts/run_tender.py` build inputs the same way; its logic is a straight port of what `scripts/run_tender.py` does to assemble `MemoInputs` from `extraction.json`, `matching.json`, `tenderned.json` and the snapshot docs). The step builds this function and a unit test for it.
- `app/pages/memo.py`: a "Human scores" form (three selects 1-5 or "not scored", three rationale boxes <= 400 characters), shown when `editable`. A banner "Human scores saved, memo not updated" with a "Re-score" button when the human-scores file is newer than the current memo-version file.

File layout written by U4:

- `data/eval_memos/<tender_id>/human_scores.json`: `{"schema":"human_scores.v1","tender_id":int,"win_probability":int|null,"commercial":int|null,"strategic_value":int|null,"rationale":{...},"updated_by":str,"updated_at":iso8601}`. Upsert by overwrite (atomic: write to a `.tmp` and `os.replace`).
- `data/eval_memos/<tender_id>/memo_v<N>.json`: the full `Memo` JSON, same shape as `memo.json`. `N = current+1`.
- `data/eval_memos/<tender_id>/memo_current.json`: `{"version":N,"filename":"memo_v<N>.json","sha256":"..."}`, atomic.

**Rules (UI4).**

- `editable`: tender `memo_ready`, not cancelled, memo is current, no decision on the current memo, no approved memo on the tender.
- `save_and_rescore`, in order:
  1. Refuse unless `editable` (`locked` or `reanalysis_pending`).
  2. Build `inputs = memo_inputs_from_files(services.paths, tender_id, scores)`.
  3. Refuse `inputs_changed` when the on-disk extraction or matching file has a sha that differs from what the current memo's `MemoRecord` carries. (The memo JSON carries no sha of its inputs today; U4 records them on new versions and uses the mtime check as a fallback for v1 memos written before this step: if `extraction.json.mtime > memo.json.mtime` or `matching.json.mtime > memo.json.mtime`, refuse.)
  4. `result = rescore(result_from_record(record, memo), inputs, scores, env=StepEnv(gateway, services.config.stage2_model, prompts, CallContext.new_run(tender_id=tender_id), build_redactor(services.paths, tender_id)))`. At most one `memo_reason` call, through the gateway, stage `memo`.
  5. `save_human_scores(...)`, then `save_memo_version(...)`, then update `memo_current.json`. If the memo write fails after the scores are saved, the banner of the page offers the re-score.
- Human scores and rationales never reach the gateway (P9/P10 already guarantee it; tested again here).

**Tests** (`tests/test_ui_human.py`, `FakeProvider`, temp `Paths`):

- Scores that leave the recommendation unchanged -> zero provider requests, a new memo version with the new fit range, `memo_current.json` updated.
- Scores that move the band -> exactly one request, prompt `memo_reason_v2`, stage `memo`, and the new memo's `prompt_version` ends with `memo_reason_v2`.
- The rationale canary and `PLANTED_CONTACT` are never in `sent_text()`.
- Refusals: an approved tender -> `locked`; `stages_completed` without `"memo"` -> `reanalysis_pending`; a newer `extraction.json` mtime -> `inputs_changed`. No write in each case.
- `save_memo_version` raising after `save_human_scores` -> scores stored on disk, `memo_current.json` unchanged, banner shown (AppTest).
- The upsert: a second save of `human_scores.json` replaces the first and keeps one file.
- `memo_inputs_from_files` roundtrip: run on the fixture tender 9001, the result equals the `MemoInputs` the test helper builds inline (regression check that nothing in the pipeline went missing).

**Done when.** Tests pass.

---

### U5. Chat per tender

**Files.**

- `app/chat.py`:
  ```python
  QUESTION_MAX = 2_000
  @dataclass
  class ChatSession:
      tender_id: int
      context: CallContext               # CallContext.new_run(tender_id) once per session
      turns: list[ChatTurn]
      shown: list[ChatShown]             # answer text, citation views, KB items, note
  class ChatRefused(Exception): code: Literal["chat_off", "cap_reached", "empty", "too_long"]
  def ask(services: Services, session: ChatSession, question: str) -> ChatShown
  ```
- `app/services.py`: `cost_today(stage: str) -> Decimal` reads `data/llm_calls/<utc_date>.jsonl`, sums `cost_usd + failed_send_estimate_usd` for the given stage and returns a Decimal. (The gateway must be configured to append to that file; U6 wires it.) `chat_cost_today = lambda: services.cost_today("chat")`.
- `app/pages/chat.py`: `?tender=<id>`. `st.chat_message` history from `session.shown`, `st.chat_input`. A line under the input: "Answers cite the tender documents; unverified citations are marked." The page shows the cap state.

**Rules (UI5, UI6).**

- `ask`: refuse `chat_off` when `config.chat_cap_usd is None`; `cap_reached` when `services.chat_cost_today() >= cap`; `empty` or `too_long` on the question. Otherwise `answer_question(question, session.turns, backend=ChatBackend(services, tender_id), pages=lambda doc,page: services.store.docs(tender_id).pages(doc).get(page), env=StepEnv(services.gateway, config.chat_model, {"chat": chat_v1_ref}, session.context, build_redactor(services.paths, tender_id)))`.
- `ChatBackend` wraps the existing `agent/tools.py` tool implementations against `FileStore.docs(tender_id)`, the KB (`FileKb` over `kb/`) and `pipeline.inputs.tagged_documents`. It is a `ToolBackend` as `agent/fakes.FakeBackend` is in tests. It never returns any field named `contact`, `email` or `phone` (the existing `contact_keys` guard).
- Display, all through `plain` or `st.text`:
  - Final and `in_scope`: answer text, then each citation with its source tag (`document_tags` over `tagged_documents(docs)`, `page_kind` from the docs) and "niet geverifieerd" when `verified` is not True, then KB evidence as `[KB <slug>] quote (not verified)`.
  - `in_scope` false: "This question is not about this tender, so it was not answered."
  - No answer: a sentence per stop reason (`step_limit`, `token_budget`, `tool_errors`, `model_error`).
  - Cost of the question from `ChatResult.cost_usd`.
- Only the answer text goes into `turns` (`ChatTurn`); `answer_question` trims history (P11).
- One provider sequence per submitted question (rule 7). The `chat_input` value is handled once, keyed by a counter in `session_state`.
- The chat module never imports or calls the contacts view (test).

**Tests** (`tests/test_ui_chat.py`, `FakeProvider` scripts, `FakeBackend`-over-FileStore, AppTest):

- One tool step then a final answer -> two provider requests, stage `chat`, prompt `chat_v1`, the same `run_id` for two questions in one session, a fresh one in a new session.
- Cap unset -> `chat_off`, zero requests. Cost at the cap (`data/llm_calls/<today>.jsonl` seeded to the cap) -> `cap_reached`, zero requests. Just below -> allowed.
- Out-of-scope answer -> the decline sentence, no citations shown. Step limit -> the step-limit sentence.
- An unverified citation shows "niet geverifieerd". An answer text with `![x](https://evil.example/a.png)` and the `INJECTION` text is shown escaped, and the tool list on every request is `CHAT_TOOLS`.
- `PLANTED_CONTACT` never in `sent_text()`, never in `session_state`, never in an element.
- AppTest rerun after a question -> still the same number of provider requests.

**Done when.** Tests pass.

---

### U6. Contacts view for an approved memo, services wiring, docs and manual check

**Files.**

- `app/contacts_view.py`:
  ```python
  @dataclass(frozen=True, slots=True)
  class ContactView:
      org_name: str | None; contact_name: str | None; email: str | None
      phone: str | None; role: str | None
  def contacts_for_approved_memo(paths: Paths, tender_id: int) -> list[ContactView]
  ```
  Logic: read `data/approvals.jsonl`; if no approved line exists for `tender_id`, return `[]`. Otherwise read `data/snapshot/tenders/<tender_id>/contacts.json` and map rows to `ContactView`. A missing or malformed contacts file returns `[]` with a warning in the step report (not shown to the user).
- `app/pages/contacts.py`: `?tender=<id>`. If the list is empty because no approval exists: "Contacts are shown only for an approved memo." Otherwise an `st.dataframe` of the rows and a note: "Personal data of the buyer's staff. Use it only for this tender. Deleted after the deadline plus 6 months." No `st.cache_*`, no `session_state` writes, no download button. The memo page shows a "Contacts" link only on a memo whose tender is approved.
- `app/services.py` `default_services(paths: Paths | None = None)`:
  - `paths = paths or default_paths()` (the manual check passes a scratch root, APD16).
  - `store = FileStore(paths)`.
  - `gateway = Gateway(default_providers(), JsonlCallLog(paths.DATA_ROOT / "llm_calls"))` (a plain file sink that writes one JSON line per call into `data/llm_calls/<utc_date>.jsonl`; no db). The sink is built in U6 as `app/call_log_jsonl.py`, a 40-line class that implements the gateway's `CallLog` protocol.
  - `config = UiConfig(chat_model=env CHAT_MODEL or "claude-sonnet-5-5", stage2_model=env STAGE2_MODEL or "claude-sonnet-5-5", chat_cap_usd=Decimal(env CHAT_DAILY_CAP_USD) or None, prompts=prompt_refs(...))`.
  - `user`: `st.context.headers.get("X-Forwarded-User")`, else env `UI_USER`, else `"local"`, cut to `USER_MAX` (read in the entry file and passed in, so `services.py` stays free of Streamlit).
  - `now = lambda: datetime.now(UTC)`.
- `docs/ARCHITECTURE.md`:
  - 2.1 `app/` row: the modules above, file-based.
  - 2.6: session-only history, the cap, Sonnet default.
  - 2.7: approval is a file append and the CRM write is a dry-run JSON; a full HubSpot client is roadmap (`docs/plans/crm.md`, entry 17).
  - 5.4 known gaps: remove "inbox order".
  - Doc change, approved by APD10 (8 Dec 2026).
- `docs/DECISIONS.md`: the "Inbox order while `fit_score` is null" row -> "Decided via DB9 in APD10". Add the 8 Dec entry for the file-based UI.
- `.env.example` (if present): `CHAT_DAILY_CAP_USD=`, `CHAT_MODEL=`, `STAGE2_MODEL=`, `UI_USER=`, names only.

**Tests** (`tests/test_contacts_view.py`, `tests/test_services.py`):

- `contacts_for_approved_memo` with no approvals file -> `[]`. With a rejected line -> `[]`. With an approved line and `contacts.json` present -> the planted rows. With an approved line but no `contacts.json` -> `[]`.
- A planted extra read of `contacts.json` from any module other than `app/contacts_view.py` fails a grep test (`contacts.json` appears only in `app/contacts_view.py` and `app/memo_view.build_redactor` and in `pipeline/` tests; a whitelist test enforces this).
- AppTest, one session: open the contacts page of an approved memo (the planted email is shown), then the chat page and ask one question. The email is not in `session_state` (deep scan of values) and not in `sent_text()`.
- AppTest: the contacts page for a rejected memo shows the "only for an approved memo" sentence and no table.
- `default_services()` with no `CHAT_DAILY_CAP_USD` yields `chat_cap_usd=None`; `CHAT_DAILY_CAP_USD=0.5` yields `Decimal("0.5")`; `CHAT_DAILY_CAP_USD=abc` raises a clear error naming the variable.
- The user function: header wins, then env, then `"local"`; a 300-character header is cut.
- `JsonlCallLog` writes one line, parseable, with no secret and no provider key.

**Manual check** (the builder, headless with AppTest on a scratch DATA_ROOT: a copy of `data/eval_memos/` and a read-only symlink to `data/snapshot/`; `make ui` checked by a health-endpoint smoke start; a browser walk-through by Arthur before the demo, APD16), with at least one tender that has a `memo.json` (tender 427081 is a working example):

1. `make ui`: the inbox lists the tenders in deadline order.
2. Open tender 427081 and open three citations: page text shown and redacted, re-check results shown.
3. Enter human scores on a tender that is `memo_ready`: a new `memo_v2.json` appears and `memo_current.json` points at it.
4. Approve with a comment and reload: the decision stays; a second approve is impossible; `data/approvals.jsonl` has one line; `data/crm_dry_run/427081.json` holds the dry-run payload.
5. Contacts page shows rows for the approved tender; the contacts page of an unapproved tender shows the sentence and no table.
6. With `CHAT_DAILY_CAP_USD=0.50`, ask one question.

Live model cost at most USD 0.50 in total (one memo_reason call, one chat question, failed-send estimates included, no retries), inside the entry's USD 5 per-run limit; record it in `BUILD_LOG.md`. Nothing is written to the real `data/` (APD16).

**Done when.** Tests pass, the docs are updated, and the manual check is recorded.

## 4. Risks and edge cases

| Source | Risk or edge case | Handled in |
|---|---|---|
| Tender text is untrusted | Markdown image or link injected through model output or page text, fetched by the browser (zero-click data exfiltration) | UI7; `safe_text.plain` everywhere; no `unsafe_allow_html`; `memo.md` download only; U1, U3 and U5 tests |
| CLAUDE.md privacy | Contact data in the UI outside the approved view, in session state, or sent to a model by chat | UI8; rule 4; AST and canary tests in U3, U5 and U6; redaction of page excerpts |
| Append-only file race | Two tabs decide the same memo at once | `fcntl.flock` around the lookup+append (U2); unit test with threads |
| 2.7 | Two decisions on one tender (double click, two tabs, two users) | The lock plus the tender-level check (U2); one shared login is the common case |
| DB7 | Approving a memo that is being replaced, or a stale page | `stale_memo`, `reanalysis_pending` (U2) |
| 2.7, CLAUDE.md | The approval path reaching real HubSpot or a model | The UI writes only the approvals file, the human scores file, the memo version file and the CRM dry-run JSON; no `crm/` import; the actual HubSpot client is roadmap (entry 17) |
| One tender, one dry-run deal | A re-analysed tender approved twice | `tender_approved` (UI2) |
| UI3 | `decided_by` trust | The header is trusted only behind Caddy (roadmap deploy.md); locally `UI_USER`; README limitation |
| UI6 | Chat spend | Required cap, no default; overshoot at most one question (about USD 0.20) |
| Streamlit reruns | A model call or write repeated on rerun | Rule 7; rerun tests in U3, U4 and U5 |
| Streamlit defaults | Telemetry to a host the project does not use; tracebacks with data in the browser | `.streamlit/config.toml`; U0 test |
| `st.cache_data` | Shared across sessions; would share data across users | Only `st.cache_resource` for gateway; never data, never contacts |
| Schema drift | Old `memo.json` no longer validates | `load_memo` -> plain `memo.md` with a warning (U3) |
| P10 | Re-score on inputs other than the memo's | `inputs_changed` refusal (U4) |
| U4 partial failure | Scores saved, memo not re-scored | Banner and "Re-score" button |
| Time zones | Deadlines shown in UTC | Amsterdam display; `deadline_has_time` rule |
| Dependency | pyarrow without a wheel for this Intel macOS 12 Mac | U0 check; older pyarrow pin approved; stop if none |
| Missing contacts.json | An approved tender whose snapshot has no `contacts.json` | `[]` with the "only for an approved memo" sentence is not shown (approval exists); an empty `st.dataframe` with the retention note |
| Approvals file grows | Many decisions over time | One line per decision; a scan per page is O(file length). At thousands of decisions this stays under 10 ms. No index needed before the database roadmap lands |

## 5. What is still open after this plan

- Q16 (named users) stays Proposed; the UI works with either answer.
- The real HubSpot client and the "retry CRM" button: `docs/plans/crm.md`, entry 17 (roadmap).
- The compose `app` service, Caddy basic auth and the `X-Forwarded-User` header, binding Streamlit to the internal network only: `docs/plans/deploy.md`, entry 18 (roadmap).
- The database and the daily job (`docs/plans/database.md`, entries 12-14): roadmap after the 11 Dec deadline (AP10).
- The other `[human]` items of the memo template (incumbent, milestones, owners, risk overrides, price to win, bid investment): not in v1 (UI4).
- Stored chat history, and using chat or approval disagreements as eval data: not in v1 (UI5).
- An access log for the contacts view (GDPR accountability): not in v1; README limitation.
- Q8 (one memo per lot) is unchanged; the UI shows one memo per tender.
