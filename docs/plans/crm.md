# Plan: HubSpot deal from an approved memo

Status: plan, 7 Dec 2026. Nothing in this file is built. Written by the decider (Arthur-proxy, Opus) for queue entry 15. Queue entry 17 builds it. The open decisions in section 2 are decided as APD11; a change needs a new entry in `docs/DECISIONS.md`.

Scope comes from `CLAUDE.md` ("CRM writes are application code", privacy, untrusted tender text), `ARCHITECTURE.md` 1 (principle 5), 2.7 (approval and CRM), 2.8 (privacy), section 3 (`approvals`, `tenders`, `memos`, `contacts`), section 8 Q17, and queue entries 16 and 17.

Read first: `CLAUDE.md`; `docs/ARCHITECTURE.md` 2.7, 2.8, 3 (`tenders`, `memos`, `approvals`, `contacts`); `docs/DECISIONS.md` Q14, Q16, Q17, APD7; `docs/plans/database.md` rules 1–2, B1, B6; `docs/plans/ui.md` (the approve and retry buttons); `ingest/http.py` (the pattern for the HTTP client); `llm/env.py` (`read_key`); `llm/redact.py` (`Redactor`).

**HubSpot API assumptions.** HubSpot's documentation wasn't read for this plan. Each assumption is tested with saved fixtures. Step C6 confirms it live, and the fixtures are replaced with the recorded responses if any differ:
- deals are created with `POST /crm/v3/objects/deals` `{"properties": {...}}` and the reply is 201 with `id`;
- a custom deal property can be created with `hasUniqueValue: true`. A second deal with the same value is refused with a 4xx (409 expected);
- `GET /crm/v3/objects/deals/{value}?idProperty=<unique property>` reads a deal by that property. This read doesn't use the eventually consistent search index;
- the default pipeline id is `default`, with stage ids such as `qualifiedtobuy`;
- `GET /account-info/v3/details` returns `portalId` and `accountType`;
- a private app token (now called a "legacy private app" in HubSpot) is a Bearer token whose scopes can be limited to deals;
- the rate limit for free accounts is about 100 requests per 10 seconds per app, and a 429 reply may carry `Retry-After`;
- the API host is `api.hubapi.com`. EU-hosted accounts may need `api-eu1.hubapi.com`, which would go into the allowlist after C6.

## 0. Scope and what already exists

| Part | Module | Status today |
|---|---|---|
| Package | `crm/__init__.py` | exists, empty |
| HTTP client for HubSpot (POST/GET JSON, one host, token header) | `crm/http.py` | missing (`ingest/http.py` is the GET-only client for TED and TenderNed; it is not reused, see CR8) |
| Deal builder (pure: database fields → HubSpot properties) | `crm/deal.py` | missing |
| One-time account setup (property group, custom properties, pipeline check) | `crm/setup.py` | missing |
| Sync store over `approvals` (claim, record, sweep) | `db/crm_store.py`, migration `db/migrations/NNNN_approvals_crm.sql` | missing (`approvals` table is created by database.md B1) |
| In-memory sync store for tests | `crm/fakes.py` | missing |
| HubSpot API calls and the sync | `crm/hubspot.py` | missing |
| Fake HubSpot server for tests, saved responses | `tests/hubspot_fake.py`, `tests/fixtures/hubspot/*.json` | missing |
| Wiring: approve and retry buttons, daily-job sweep | `app/` (ui.md), `jobs/daily.py` | missing |
| Live check against the demo account | `scripts/crm_live_check.py` | missing |

Not covered: the approve and reject buttons and the `approvals` insert (`ui.md`); the `approvals` table itself (`database.md` B1); deployment of the token on the VM (`deploy.md`).

### Fixed rules for every step

1. **Write path.** HubSpot is written only by `crm/hubspot.py` `sync_approval`, and only for an `approvals` row with `decision = 'approved'`. The function reads that decision from the database itself; it never trusts a caller's flag. No model, prompt, tool or agent code can reach it. An import test fails if `agent/`, `pipeline/`, `llm/` or `prompts/` import `crm`, or if `crm/` imports `llm.client`, `llm.providers` or `agent`.
2. **What can be sent.** Only the fields in CR3. They are built by code from database columns: notice fields (title and buyer, already the redacted copies used for model input), TenderNed dates, the code-decided recommendation and the code-computed fit score. No free text written by a model is sent: no summary, reasons or quotes. Tender text is untrusted. It reaches HubSpot only as the sanitised title and buyer name (rule 4).
3. **No personal data.** Nothing from `contacts` and no `decided_by` (the UI username) is sent. There are no HubSpot contact or company objects and no associations. The token has no contact scopes (CR9), so even a bug can't write contacts. Tests check every payload with `agent.tools.contact_keys` and against planted contact values.
4. **Text hygiene.** Every string sent is passed through `Redactor.from_contacts(rows, organisations=[buyer_name])` for the tender (best effort, as for model input). Control characters are removed, whitespace is collapsed and the string is cut to its length cap. The contact rows are read only through the existing `TenderStore.contact_rows` (database.md rule 2). They are used for local matching and never leave the process.
5. **Idempotency.** One memo gives at most one deal, and one tender gives at most one deal (CR1, CR2). A create is never sent before checking whether the deal exists. A create whose outcome is unknown (timeout, 5xx) is followed by a lookup, never by a blind repeat.
6. **Secrets.** `HUBSPOT_TOKEN` is read with `llm.env.read_key` at call time. It is sent only in the `Authorization` header to the allowlisted host over HTTPS. It is never printed, logged, stored or put in an exception, `repr`, `crm_error` or a fixture. A planted-token test covers every error path.
7. **SQL lives in `db/`** (database.md rule 1). `crm/` talks to a `CrmStore` protocol, implemented by `db/crm_store.py` and `crm/fakes.py`, and one contract test suite runs against both.
8. **Tests never touch the network.** Every HubSpot reply in tests comes from `tests/hubspot_fake.py` and `tests/fixtures/hubspot/`. Only C6 calls HubSpot, and only when `HUBSPOT_TOKEN` is set.
9. Done means for every step: `make test` passes (database tests are skipped locally without `TEST_DATABASE_URL` and run in CI), and `make lint` is clean.

## 1. Dependencies to approve

None. `crm/http.py` uses the standard library (`urllib.request`, `json`), like `ingest/http.py`. `httpx` stays a dev-only dependency.

Considered, not recommended:

| Package | Why not |
|---|---|
| hubspot-api-client (official SDK) | It covers hundreds of endpoints we don't use, ties us to the SDK's retry behaviour (a hidden retry on POST would break CR1), and adds a dependency. We need four endpoints. |
| httpx as a runtime dependency | It is already in the lock as a dev dependency, but urllib with an injected transport is enough and matches `ingest/http.py`. |

## 2. Open decisions for Arthur

| # | Question | Recommendation | Consequence of each option | Step |
|---|---|---|---|---|
| CR1 (Decided APD11) | Idempotency key: a `crm_syncs` table, or a deal property holding the memo id? | Both layers, no new table. **Local:** the `approvals` row is the sync record (`crm_status`, `crm_deal_id`, `crm_error`, plus `crm_attempts` and `crm_updated_at` from the C3 migration). It has unique `(memo_id)` and unique `(crm_deal_id)`, and a session advisory lock per approval during a sync. **Remote:** a unique HubSpot deal property `tc_memo_id`. Before every create, and after any create whose outcome is unknown, the deal is read with `GET ...?idProperty=tc_memo_id`. | **Both:** a crash between HubSpot's 201 and the database write is recovered on the next run; a double click is stopped by the lock; a lost reply can't make a second deal because HubSpot refuses the duplicate. **Local only:** simpler, but a crash after create gives a duplicate on retry. **Remote via search:** the search index lags by seconds, so a quick retry still duplicates. **`crm_syncs` table:** a second copy of the columns `approvals` already has. | C2, C3, C4 |
| CR2 (Decided APD11) | A re-analysed tender (new Nota van Inlichtingen) gets memo v2, which is approved again. A second deal? | No. One deal per tender. If another approval of the same tender already has `crm_status = 'created'`, the new approval is set to `not_applicable` with `crm_error = 'deal_exists_for_tender:<deal id>'` and nothing is sent. The UI shows the existing deal. Updating the deal is a later feature. | **Skip:** no duplicates and no update path that could carry later model output; the deal keeps its v1 values. **Update (PATCH) the deal:** current values, but a second write path to test, and the unique `(crm_deal_id)` index would have to go. **Second deal:** duplicates in the sales pipeline. | C4 |
| CR3 (Decided APD11) | Which deal fields (Q17, part 1), and does any contact data go to HubSpot? | `dealname` = `<title> \| <buyer_name>`, at most 200 characters (the title is cut with "…"). `pipeline` and `dealstage` from CR4. `amount` = `tenders.estimated_value` when `currency = 'EUR'`, else left out. `closedate` = `deadline_at` (the submission deadline, UTC ISO 8601), left out when unknown. `description` = a fixed code template (below). Custom properties in group `tender_copilot`: `tc_memo_id` (string, unique), `tc_tender_ref` (string, the TED notice number), `tc_recommendation` (enumeration: bid, bid_conditional, no_bid, needs_review), `tc_fit_score` (number, left out while `fit_score` is null). **No contact data, no `decided_by`, no associations, no model free text.** | **Recommended:** every value is either code-decided or a structured notice field; the deal is filterable by recommendation and fit; nothing personal leaves the system. **Add the memo summary:** richer deal, but model text then reaches a write path; the link gives the same information. **Associate the buyer as a HubSpot company:** nicer CRM, but needs dedupe and a companies scope; later. | C1, C2 |
| CR4 (Decided APD11) | Pipeline and stage. | `pipeline = "default"`, `dealstage = "qualifiedtobuy"` ("approved to bid"), as constants in `crm/deal.py`. `crm.setup --check` fails if either is missing in the account. | **Constants:** no config to set; the demo account uses the default pipeline. **A setting per environment:** flexible, but a new variable in `.env`, which Arthur must add. | C1, C2 |
| CR5 (Decided APD11) | Record rejected memos in HubSpot (Q17, part 2)? | No. A rejected approval gets `crm_status = 'not_applicable'` when the UI writes it, and `sync_approval` sends nothing. The rejection stays in `approvals` for audit. | **No:** the CRM holds only pursued opportunities; one write path. **Yes, as a closed-lost deal:** a pipeline report of no-bids, but twice the deals and a second rule to test. | C3, C4 |
| CR6 (Decided APD11) | What does Approve mean when the copilot advised `no_bid` or `needs_review`? | Approve is the human's decision to bid, whatever the recommendation. A deal is created for any recommendation. `tc_recommendation` shows what the copilot advised, so overrides are visible in HubSpot. `ui.md` must label the buttons this way ("Approve: bid, create deal" / "Reject: no bid"). | **Go decision:** a clear human-in-the-loop meaning; overrides become measurable. **Approve means agree with the memo:** approving a no-bid memo would then have to create no deal, which is confusing. | C1, C5 |
| CR7 (Decided APD11) | When does the sync run, and how does it retry? | Right after the UI commits the approval (separate transaction, so the approval is saved even if HubSpot is down); again from the UI retry button; and in a sweep at the end of the daily job (`sync_pending`) for `pending` or `failed` rows with `crm_attempts < 3`. Inside one sync, a 429, 5xx or network error is retried at most twice after 1 s and 4 s (`Retry-After` honoured up to 10 s). Any other 4xx goes to `failed` with no automatic retry. A POST is repeated only after a lookup shows no deal. | **Recommended:** immediate feedback in the UI, self-healing overnight, bounded load. **Sweep only:** simpler UI, but a deal can appear a day late. **Immediate only:** an outage leaves rows `failed` until someone clicks. | C4, C5 |
| CR8 (Decided APD11) | HTTP client: reuse `ingest/http.py`, add a library, or a small client of its own? | A small client of its own in `crm/http.py`: GET, POST and PATCH JSON; allowlist `{"api.hubapi.com"}`; HTTPS only; no redirects; 30 s timeout; 1 MB reply cap; the error body is kept (capped at 2 KB) for status and category. It follows the injected-transport design of `ingest/http.py`. | **Own client:** the ingest client stays GET-only to public sites, which is a safety property; no dependency. **Generalise the ingest client:** less code, but one client would then carry both a write token and public scraping. **httpx or the SDK:** see section 1. | C0 |
| CR9 (Decided APD11) | Which account and token? | A HubSpot account used only for this demo: a free developer test account or a free CRM account named for the demo, with no real customer data. Use the EU data centre if signup offers it. A private ("legacy") app with only the scopes `crm.objects.deals.read`, `crm.objects.deals.write`, `crm.schemas.deals.read` and `crm.schemas.deals.write`. Arthur creates the account and app and puts `HUBSPOT_TOKEN` in `.env` (queue 17 "Needs"). | **Deal scopes only:** least privilege, and the token can't touch contacts. **Broader scopes:** no benefit. Developer test accounts may expire after a period without use **(confirm)**; a plain free account doesn't. | C2, C6 |
| CR10 (Decided APD11) | The memo link in the deal. | `https://{DEPLOY_DOMAIN}/?memo_id={memo_id}` when `DEPLOY_DOMAIN` is set (already listed for queue 18); otherwise no link, and the description says "Memo <id> in Tender Copilot". `ui.md` must open a memo from the `memo_id` query parameter. | **Recommended:** no new setting. **A separate `APP_BASE_URL`:** works before deployment, but it is a new variable in `.env`. | C1 |

The description template (plain text, built by code, every line from database fields):

```
Tender Copilot memo <memo_id> (version <version>), approved on <decided_at, Amsterdam date>.
Copilot recommendation: <BID | BID ONDER VOORWAARDEN | NO-BID | TER BEOORDELING>.
Fit score: <n>/100 | not complete (range <min>–<max>).
Submission deadline: <YYYY-MM-DD HH:MM Europe/Amsterdam | YYYY-MM-DD | unknown>.
TED notice: <notice_id>. TenderNed: <tenderned_url or "not on TenderNed">.
Memo: <memo url or "Memo <id> in Tender Copilot">.
```

The labels come from `pipeline/memo_render.py` `RECOMMENDATION_LABEL`. `tenderned_url` comes from `pipeline/memo_input.py` `tenderned_url`.

Decisions taken in this plan without asking:

- A forward migration (next free number, `NNNN_approvals_crm.sql`) adds `approvals.crm_attempts int not null default 0` and `approvals.crm_updated_at timestamptz`. It also adds two `CHECK` constraints: `crm_status <> 'created' OR crm_deal_id IS NOT NULL`, and `decision <> 'rejected' OR crm_status = 'not_applicable'`. `ARCHITECTURE.md` 3 (`approvals`) is updated in the same step. No new `crm_status` value: concurrency is handled by the advisory lock.
- A tender cancelled before its approval is synced gets no deal: `not_applicable`, `crm_error = 'tender_cancelled'`. A deal created before a cancellation stays; closing it is a human task in HubSpot.
- The approved memo doesn't have to be the current one. The approval names the memo, and the deal reflects that memo.
- `crm_error` is `<http status or 'network'>:<HubSpot category or exception class>`, at most 200 characters. It never holds a reply body, a header or the token.
- Log lines (stderr) carry only the approval id, memo id, outcome, HubSpot deal id and HTTP status.

## 3. Build steps

Seven steps (C0–C6). Queue 17 builds them in order, each one reviewed (Reviewer on Opus) and committed. C3 needs database.md B1 (the `approvals` table) and B6 (`TenderStore.contact_rows`). C5 needs the UI of queue 16. P14 of queue 13 will wire `sync_pending` next to the real pipeline steps in entry 13; under AP12 (9 Dec 2026) entry 17 runs before entry 13, so C5 adds `sync_pending` to the current `jobs/daily.py` stub and entry 13 keeps it when it builds P14 (APD11a). C6 needs `HUBSPOT_TOKEN`.

### C0. HTTP client (`crm/http.py`)

**Files.** `crm/http.py`:

```python
HUBSPOT_TOKEN_ENV = "HUBSPOT_TOKEN"
ALLOWED_HOSTS = frozenset({"api.hubapi.com"})
TIMEOUT_SECONDS = 30
MAX_REPLY_BYTES = 1024 * 1024
MAX_ERROR_BODY_BYTES = 2048

class CrmHttpError(Exception):            # .status (int | None), .category (str | None); message: method, path, status only
@dataclass(frozen=True) class CrmResponse: status: int; headers: Mapping[str, str]; body: Any  # parsed JSON or None
Transport = Callable[[urllib.request.Request, float, int], tuple[int, Mapping[str, str], bytes]]

def hubspot_token(env_file: Path | None = None) -> str | None     # read_key(HUBSPOT_TOKEN_ENV)
class CrmHttp:
    def __init__(self, token: str, *, transport: Transport | None = None,
                 sleep=time.sleep, retries: int = 2) -> None
    def get(self, path: str, params: Mapping[str, str] | None = None) -> CrmResponse
    def post(self, path: str, body: Mapping[str, Any]) -> CrmResponse   # never retried here
    def patch(self, path: str, body: Mapping[str, Any]) -> CrmResponse  # used by setup only
```

**Rules.** The base URL is fixed (`https://api.hubapi.com`); a path is joined to it and must start with `/`. Any other host, `http`, or a redirect is refused. `GET` retries on 429, 5xx and network errors (CR7 timings, `Retry-After` up to 10 s). `POST` and `PATCH` are not retried here: the caller decides (CR1). Non-2xx replies are returned as `CrmResponse` with the parsed error body. The caller turns them into `CrmHttpError` through `raise_for(resp, method, path)`. The token is held in a private attribute and is not in `repr`.

**Tests** (`tests/test_crm_http.py`, fake transport):

- Bearer header set; `Content-Type: application/json`; body round-trips.
- Host other than `api.hubapi.com`, an `http://` URL or a 3xx → refused before the transport is called.
- GET retried on 429 (with `Retry-After: 3` → sleep 3), 503 and a network error, at most twice. POST is never retried (one transport call on 503).
- A reply over the cap → `CrmHttpError`.
- Planted token `pat-eu1-PLANTED-0000`: absent from `str()` and `repr()` of every exception, the client and `CrmResponse`, and from captured stderr, on every error path.
- `hubspot_token()` returns None when unset; it never raises with a value.

**Done when.** Tests pass; nothing imports `crm.http` outside `crm/`.

---

### C1. Deal builder (`crm/deal.py`)

**Files.** `crm/deal.py`:

```python
PIPELINE = "default"
DEAL_STAGE = "qualifiedtobuy"
PROPERTY_GROUP = "tender_copilot"
MEMO_ID_PROPERTY = "tc_memo_id"
CUSTOM_PROPERTIES: tuple[PropertySpec, ...]     # tc_memo_id (unique), tc_tender_ref, tc_recommendation, tc_fit_score
DEALNAME_MAX = 200
DESCRIPTION_MAX = 2000

@dataclass(frozen=True, slots=True)
class DealInput:                                # every field from tenders, memos, approvals; nothing else
    approval_id: int; memo_id: int; memo_version: int; tender_id: int
    notice_id: str; title: str; buyer_name: str
    deadline_at: datetime | None; deadline_has_time: bool
    estimated_value: Decimal | None; currency: str | None; tenderned_id: str | None
    recommendation: str; fit_score: int | None; fit_score_min: int; fit_score_max: int
    decided_at: datetime; is_cancelled: bool

def memo_url(memo_id: int, domain: str | None) -> str | None
def clean_text(text: str, limit: int, redactor: Redactor) -> str
def build_properties(inp: DealInput, *, redactor: Redactor, domain: str | None) -> dict[str, str]
```

**Rules.** A pure function, with no I/O and no database. It builds the CR3 properties and the description template. `amount` is a plain decimal string (`"125000.00"`). `closedate` is UTC ISO 8601 with `Z` **(confirm the accepted format in C6)**. Every value is a string, as the HubSpot API expects. Unknown values are left out, never sent as empty strings. `clean_text` redacts, removes C0/C1 control characters, collapses whitespace and cuts at a word boundary with "…".

**Tests** (`tests/test_crm_deal.py`):

- A golden test: one `DealInput` → `tests/fixtures/hubspot/deal_properties.json`, exactly.
- The `DealInput` field names equal the list above (a field added later fails the test and has to be reviewed for privacy).
- `contact_keys(build_properties(...)) == []`. With a Redactor built from planted contacts ("Jan de Vries", `j.devries@gemeente.nl`, `06 12345678`) that also appear inside the title, none of the planted values appear in any property.
- A title of 2,000 characters with newlines, a tab and `\x07` → one line of at most 200 characters.
- Non-EUR or null value → no `amount`. Null deadline → no `closedate` and "unknown" in the description. `deadline_has_time` false → a date only.
- Null `fit_score` → no `tc_fit_score`; the description says "not complete (range a–b)".
- All four recommendations map to their labels and enumeration values.
- No `DEPLOY_DOMAIN` → no link, and the description has the fallback text.

**Done when.** Tests pass.

---

### C2. Account setup (`crm/setup.py`, `python -m crm.setup --check | --apply`)

**Behaviour.**

- `--check` (read-only). `GET /account-info/v3/details` prints `portalId`, `accountType` and the data-centre host. These aren't secrets, but the token never is printed. Then `GET /crm/v3/pipelines/deals/default` confirms that `DEAL_STAGE` exists. Then `GET /crm/v3/properties/deals/<name>` for each custom property: present with the right type and unique flag, missing, or different. The exit code is non-zero on any problem.
- `--apply`. Creates the property group (`POST /crm/v3/properties/deals/groups`) and each missing property (`POST /crm/v3/properties/deals`, `tc_memo_id` with `hasUniqueValue: true`). It never changes or deletes an existing property: a property with a different definition stops the run with its name.
- `--apply` asks for confirmation unless `--yes` is given. It refuses to run when `--check` fails on anything other than missing properties.

**Tests** (`tests/test_crm_setup.py`, `tests/hubspot_fake.py`): an empty account → `--apply` creates the group and 4 properties, and a second `--apply` creates none. Wrong stage → `--check` fails, naming the stage. An existing `tc_memo_id` without the unique flag → stops, nothing created. A missing token → exit 2 with "HUBSPOT_TOKEN is not set", no request.

`tests/hubspot_fake.py` (also used by C4): an in-memory HubSpot behind the `Transport` signature. It covers the endpoints above plus `POST /crm/v3/objects/deals` and `GET /crm/v3/objects/deals/{v}?idProperty=tc_memo_id`, enforces unique `tc_memo_id` (409 on a duplicate, with the fixture body) and loads canned bodies from `tests/fixtures/hubspot/*.json`. Faults can be injected per call: `timeout_after_commit` (the deal is stored, then the transport raises), `timeout_before_commit`, 429 with `Retry-After`, 500, and a 400 validation error. It counts requests per method and path.

**Done when.** Tests pass. The fixtures are hand-written from the assumptions at the top and marked `"_source": "hand-written, replace in C6"`.

---

### C3. Sync store (`db/crm_store.py`, `crm/fakes.py`, migration)

**Files.**

- `db/migrations/NNNN_approvals_crm.sql`: the columns and checks from section 2.
- `crm/store.py` (protocol), `db/crm_store.py` (`PgCrmStore`), `crm/fakes.py` (`MemoryCrmStore`):

```python
class CrmStore(Protocol):
    def lock(self, approval_id: int) -> ContextManager[bool]           # pg_try_advisory_lock(hashtext('crm'), approval_id)
    def load(self, approval_id: int) -> SyncItem | None                 # decision, crm_status, crm_deal_id, crm_attempts, DealInput
    def contact_rows(self, tender_id: int) -> Sequence[ContactRow]      # delegates to TenderStore.contact_rows (db rule 2)
    def deal_of_tender(self, tender_id: int, *, excluding: int) -> str | None   # crm_deal_id of another 'created' approval
    def begin_attempt(self, approval_id: int) -> None                   # crm_attempts + 1, crm_updated_at = now()
    def record_created(self, approval_id: int, deal_id: str) -> None    # WHERE decision='approved' AND crm_deal_id IS NULL
    def record_failed(self, approval_id: int, error: str) -> None
    def record_not_applicable(self, approval_id: int, reason: str) -> None
    def pending(self, max_attempts: int) -> list[int]                   # approved, crm_status in (pending, failed), attempts < max
```

**Rules.** `load` uses one explicit `SELECT` over `approvals`, `memos` and `tenders` (named columns only; never `contacts`, `tenderned_detail`, `raw_notice`, `eforms_gt` or `memos.content`). `record_created` on a row that already has a deal id raises `AlreadyRecorded` instead of overwriting. Every `record_*` is one short transaction.

**Tests** (`tests/test_crm_store.py`: a contract suite against both stores; the Postgres run is marked `db`):

- `pending` returns approved `pending` and `failed` rows under the attempt limit; never `rejected`, `created` or `not_applicable`.
- `record_created` twice → `AlreadyRecorded`. Two approvals with the same deal id → `IntegrityError` (Postgres).
- The checks: `created` without a deal id fails; `rejected` with `pending` fails.
- Lock: a second `lock(id)` while the first is held → False; a different id → True.
- `load` returns a `DealInput` whose values equal the inserted rows, and no planted contact value appears in `repr(item)`.
- The database.md rule 2 test still passes: `contacts` is named only in the allowed functions and the migration.

**Done when.** Tests pass in CI; `ARCHITECTURE.md` 3 `approvals` lists the two new columns and checks.

---

### C4. HubSpot calls and the sync (`crm/hubspot.py`)

**Files.** `crm/hubspot.py`:

```python
class HubSpot:
    def __init__(self, http: CrmHttp) -> None
    def find_deal_by_memo(self, memo_id: int) -> str | None        # GET /crm/v3/objects/deals/{memo_id}?idProperty=tc_memo_id; 404 -> None
    def create_deal(self, properties: Mapping[str, str]) -> CreateOutcome   # created(id) | duplicate | unknown | rejected(error)

class SyncOutcome(StrEnum):
    CREATED = "created"; RECOVERED = "recovered"; ALREADY_CREATED = "already_created"
    NOT_APPLICABLE = "not_applicable"; FAILED = "failed"; BUSY = "busy"; NOT_CONFIGURED = "not_configured"

def sync_approval(approval_id: int, *, store: CrmStore, hubspot: HubSpot | None,
                  domain: str | None) -> SyncOutcome
def sync_pending(*, store, hubspot, domain, max_attempts: int = 3) -> dict[SyncOutcome, int]
def main(argv=None) -> int          # python -m crm.hubspot --approval ID | --pending
```

**Algorithm of `sync_approval`.**

1. `hubspot is None` (no token) → `NOT_CONFIGURED`. The row stays `pending`, no attempt is counted, no request is made.
2. `with store.lock(approval_id) as got`: not got → `BUSY`.
3. `item = store.load(approval_id)`. Missing → `FAILED` (logged). `decision != 'approved'` → `NOT_APPLICABLE`, no request (with rule 1, this is the write guard). `crm_status == 'created'` → `ALREADY_CREATED`, no request. `crm_status == 'not_applicable'` → `NOT_APPLICABLE`.
4. `item.deal.is_cancelled` → `record_not_applicable('tender_cancelled')`. `store.deal_of_tender(...)` returns an id → `record_not_applicable('deal_exists_for_tender:<id>')` (CR2).
5. `store.begin_attempt`.
6. `find_deal_by_memo(memo_id)`. Found → `record_created(id)`, `RECOVERED`.
7. Build properties (C1, with the tender's Redactor from `store.contact_rows`), then `create_deal`:
   - `created(id)` → `record_created(id)`, `CREATED`;
   - `duplicate` (409, or any 4xx whose body names `tc_memo_id`) → lookup → `record_created`, `RECOVERED`;
   - `unknown` (timeout, network, 429, 5xx) → wait (CR7) → lookup. Found → `RECOVERED`. Not found → repeat the POST, at most 2 repeats in total; still unknown → `record_failed`;
   - `rejected` (another 4xx) → one lookup (in case the API reports duplicates differently than assumed), then `record_failed('<status>:<category>')`.
8. `record_created` raises `AlreadyRecorded` (a concurrent writer) → `ALREADY_CREATED`.

**Tests** (`tests/test_crm_sync.py`, `MemoryCrmStore` and `tests/hubspot_fake.py`):

- Happy path: one approved row → one POST, one deal in the fake, `crm_status = 'created'`, the deal id stored. Second call → `ALREADY_CREATED`, **zero requests**.
- Rejected approval → zero requests, whatever the caller passes. No token → `NOT_CONFIGURED`, zero requests, attempts unchanged.
- Crash after create: `record_created` raises once → the next call finds the deal by `tc_memo_id` → `RECOVERED`, still one deal in the fake.
- `timeout_after_commit` on POST → lookup → `RECOVERED`, one deal. `timeout_before_commit` → lookup misses → one repeated POST → one deal.
- 409 → `RECOVERED`. 400 validation → `FAILED`; `crm_error` = `400:VALIDATION_ERROR`, under 200 characters, without the token or the body.
- 429 with `Retry-After: 2` on the lookup → slept 2, then success.
- The lock held by another holder → `BUSY`, zero requests.
- Second memo of the same tender, approved after the first deal exists → `NOT_APPLICABLE`, `deal_exists_for_tender:<id>`, zero POSTs. Cancelled tender → `NOT_APPLICABLE`, zero POSTs.
- `sync_pending`: three rows (pending, failed with 2 attempts, failed with 3 attempts) → two synced, the third skipped; the counts are returned.
- Every POST body seen by the fake: `contact_keys == []` and no planted contact value (from contacts loaded into the memory store).
- The import-graph test for rule 1 (walk the AST of every `.py` file under `agent/`, `pipeline/`, `llm/` and `crm/`).

**Done when.** Tests pass. `python -m crm.hubspot --pending` without a token prints "HUBSPOT_TOKEN is not set; nothing sent" and exits 0.

---

### C5. Wiring

**Changes.**

- `app/` (the approve handler from `ui.md`): after the `approvals` row is committed with `crm_status = 'pending'`, call `sync_approval` and show the outcome ("Deal created in HubSpot: <id>", "CRM not configured", "Failed: <crm_error>, retry"). The retry button calls `sync_approval` again for the same row (ARCHITECTURE 2.7 step 3). The reject handler writes `crm_status = 'not_applicable'` and calls nothing. The UI shows a link to the deal (`https://app.hubspot.com/contacts/<portalId>/deal/<id>` **(confirm)**) only when the portal id is known from `crm.setup --check`. Otherwise it shows the id.
- `jobs/daily.py`: after the memo steps, `sync_pending(max_attempts=3)` when `HUBSPOT_TOKEN` is set. The counts go in the daily report. A HubSpot failure never fails the job.

**Tests.** The UI approve path with a memory store and a fake HubSpot: approve → one deal; double click (two calls) → one deal; HubSpot down → the approval is still saved and shows `failed`, then a retry → `created`. The daily job with a fake → the counts are in the report; HubSpot raising → the job still exits 0.

**Done when.** Tests pass.

---

### C6. Live check (gated on `HUBSPOT_TOKEN`; queue 17, Reviewer on Opus)

**Preconditions.** Arthur has created the demo account and the private app (CR9) and put `HUBSPOT_TOKEN` in `.env`. Without it, this step stops and the queue entry stays blocked. Network: `api.hubapi.com` only. No model calls (cost USD 0).

**Run.**

1. `python -m crm.setup --check`, then `--apply --yes`, then `--check` again (all green). Record `portalId` and `accountType` in `docs/BUILD_LOG.md` (not secrets) so Arthur can confirm it is the demo account.
2. `scripts/crm_live_check.py` against the test database (`TEST_DATABASE_URL`, a `_test` database). It inserts one synthetic tender, memo and approved approval, with the title prefixed `[TEST] Tender Copilot live check <date>`, the buyer "Gemeente Voorbeeld" and planted contacts in `contacts`.
   - Run 1: `sync_approval` → `CREATED`, deal id D.
   - Run 2: `sync_approval` → `ALREADY_CREATED`, zero requests (counted by a recording transport around the real one).
   - Run 3: set the row back to `pending` with a null deal id (simulates a lost write) → `RECOVERED` with D, zero POSTs.
   - Run 4: a direct POST with the same `tc_memo_id` → expect a 4xx refusal (records the real status and category; confirms the unique-property assumption).
   - Read D back. Its properties equal the C1 output, and no planted contact value is in any property.
3. Save the real replies of each endpoint (bodies only; headers dropped; checked for the token) over the hand-written fixtures in `tests/fixtures/hubspot/`. Then run `make test`. If any assumption at the top was wrong (status code, date format, host), fix the code and tests in this step and note it in `docs/BUILD_LOG.md`.
4. Leave deal D in the demo account as evidence. Record its id in the build log.

**Done when.** One approved memo created exactly one deal, a second run created none (zero POSTs), the recovery run found the same deal, and `make test` passes with the recorded fixtures.

## 4. Risks and edge cases

| Source | Risk or edge case | Handled in |
|---|---|---|
| CLAUDE.md, ARCH 1.5 | A model or tool reaches the CRM write. | Rule 1 import test; the write guard reads `decision` from the database; no model tool |
| CLAUDE.md | Untrusted tender text (prompt injection in a title) reaches HubSpot. | No model in the path; only title and buyer, cleaned and cut (C1); no model free text (CR3) |
| 2.8 privacy | Contact data sent to HubSpot. | CR3, rule 3, deal-only token scopes (CR9), planted-contact tests in C1, C4 and C6 |
| 2.8 | A contact name inside a notice title. | The title is already the redacted copy; the Redactor is applied again in C1 |
| Q16 | `decided_by` is a staff username (personal data). | Not sent (CR3) |
| 2.7 | Double click, two tabs, the UI and the daily sweep at once. | Advisory lock per approval (C3); conditional `record_created` |
| 2.7 | Crash between HubSpot's 201 and the database write. | Lookup by unique `tc_memo_id` before every create (CR1); C4 and C6 test it |
| Network | POST timeout with an unknown outcome. | Lookup before any repeat; the unique property refuses a duplicate |
| HubSpot | The search index lags, so a search-based dedupe misses. | Search not used; read by `idProperty` (CR1) |
| HubSpot | An assumption about the API is wrong (409 vs 400, date format, EU host). | Any 4xx on create triggers a lookup; C6 confirms and replaces the fixtures |
| HubSpot | Rate limit (429). | At most 2 or 3 requests per sync; `Retry-After` honoured; the sweep is bounded by `max_attempts` |
| HubSpot | A setup property was edited by hand in HubSpot. | `--check` reports it; `--apply` never changes an existing property |
| Secrets | The token in logs, errors, fixtures or `crm_error`. | Rule 6; the planted-token test (C0); fixtures checked in C6 |
| Secrets | The wrong (production) portal. | Demo-only account (CR9); `--check` prints portal id and type; Arthur confirms in the build log |
| DB7 | A re-analysed tender gets a second approved memo. | CR2: one deal per tender, `not_applicable` with the existing deal id |
| D8 | The tender is cancelled before the sync. | `tender_cancelled`, no deal; a deal created earlier is closed by a human |
| CR6 | The human approves a `no_bid` memo. | A deal is created; `tc_recommendation` shows the override |
| Retention (DB6) | An approved memo keeps its documents forever (DB6 exception). | Unchanged; the deal holds no document text |
| HubSpot outage | Approvals pile up. | They stay `pending` or `failed`; the daily sweep retries up to 3 attempts; then manual retry |

## 5. What is still open after this plan

- `ui.md` must: label Approve and Reject as in CR6; write `crm_status` `pending` or `not_applicable` with the approval; open a memo from the `?memo_id=` query parameter (CR10); call `sync_approval` and offer the retry button (C5).
- `deploy.md` must put `HUBSPOT_TOKEN` and `DEPLOY_DOMAIN` into the VM's `.env` (copied by Arthur, never through git) and run the daily sweep with the job.
- The HubSpot API assumptions at the top are confirmed only in C6.
- Updating an existing deal after a re-analysis (CR2), associating the buyer as a company (CR3) and recording no-bids (CR5) are deferred.
- Arthur must create the demo account and the private app and add `HUBSPOT_TOKEN` (queue 17 "Needs"). The decider can't do this.
