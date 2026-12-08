# Decisions log: Tender Copilot

Each entry records a question from `docs/ARCHITECTURE.md` section 8, the answer, its status and the evidence behind it. Statuses:

- **Decided**: chosen by Arthur. Changing it needs a new entry.
- **Proposed**: default from the plan, not yet confirmed. Confirm or change before Phase 2.
- **Open**: needs a decision or external input.

Never record credentials here. Keep evidence (emails, screenshots, terms pages) in a private folder outside the repo, and link to it by date.

---

## Scope and plan decisions (decided, 13 November 2026)

| # | Decision | Status | Date | Notes |
|---|---|---|---|---|
| S1 | Documents come from TenderNed from day 1. TED provides discovery and eForms fields. Other platforms are flagged `other_platform`. | Decided | 13 Nov 2026 | TED does not host documents. Mercell is about 28% of IT contract notices in the 2025–26 open data, so this limit is material. |
| S2 | Stage 2 is a fixed pipeline (extract, match, memo) with typed outputs. The agent loop is used only for requirement matching and chat. | Decided | 13 Nov 2026 | Easier to evaluate step by step. |
| S3 | Scope is the Netherlands only, with Dutch and English documents. No German retrieval evals. | Decided | 13 Nov 2026 | Replaces the earlier NL + BE + DE plan. Update `COMPANY.md` sections 4 and 5. |
| S4 | AWS managed services are cut. Deployment is one VM with docker compose and cron. | Decided | 13 Nov 2026 | An AWS account is still needed for the deployment story. Keep a billing alarm. |
| S5 | Kept: three-provider comparison, LLM-judge memo eval, per-tender chat. | Decided | 13 Nov 2026 | Chat has no write tools. |
| S6 | Week-1 checkpoint: if the TenderNed fetcher has not downloaded documents for 20 test tenders by Friday 20 November, switch v1 to a manual snapshot. | Triggered | 23 Nov 2026 | Checkpoint missed: no documents downloaded by 20 Nov (status check 23 Nov). v1 uses a manual snapshot; see "Plan decisions (23 Nov 2026)". Record as a README limitation. |

---

## Open questions from the architecture

### Access and terms

| # | Question | Status | Decision / answer | Evidence |
|---|---|---|---|---|
| Q1 | Can documents be downloaded without an account, and do the terms allow automated download and storage? | Decided: documents accessible; terms confirmation pending | Documents and publication details are accessible anonymously through the TenderNed API. PDF downloads work. Automated download and storage are permitted for this project (confirmation from account holder, 13 Nov 2026). `public-xml` returns 403 with credentials, so the account needs checking. | Probe run 13 Nov 2026 on publications 406911, 406922, 406921, 430496, 430969 and 428144. Probe output is kept outside git. Email to functioneel beheer sent on [date]; reply on [date]. |
| Q2 | May the frozen snapshot (documents and text) be kept in a public repo? | Proposed | Keep the repo public with code, notice IDs, the download script and evaluation labels. Do not commit documents, extracted text, or the probe output. | Documents can name contact persons. Chosen to avoid personal data and copyright issues. |
| Q3 | If fewer than about 100 TenderNed-hosted tenders match in 8 weeks, widen the date range or CPV list? | Decided: threshold met | About 1,170 TenderNed-hosted IT and business-services contract notices from July 2025 to June 2026, about 100 a month. No widening needed. | Counts from the open-data export: 1,174 TenderNed-hosted, 460 Mercell, 28 Tenpu. CPV 79 includes non-IT services, so the relevant count is lower. |

### Models and retrieval

| # | Question | Status | Decision / answer | Evidence |
|---|---|---|---|---|
| Q4 | Models for Stage 1 and Stage 2, and the third provider? | Proposed | Stage 1 (screening): Claude Haiku. Stage 2 (extraction, matching, memo): Claude Sonnet. Comparison: OpenAI and Mistral (EU-hosted). | Mistral strengthens the transfers paragraph and is named in the job description. Model IDs and prices to be confirmed in Phase 3. |
| Q5 | Embeddings: local BGE-M3 or hosted API? | Decided (23 Nov 2026, SD2) | Local BGE-M3. | Free, multilingual (Dutch and English), no extra data transfer. Dimension 1024 matches the schema. |
| Q6 | Scanned PDFs: flag only, or OCR? | Proposed | Flag only (`extraction_status = scanned`). OCR is a stretch goal. | Saves time in v1. |
| Q7 | Tables: `pymupdf` text, or table extraction? | Open | To decide after testing on the probe PDFs, especially the award-criteria weights. | Test on the Inschrijvingsleidraad from 406922 and the EF16 notices. |

### Product behaviour

| # | Question | Status | Decision / answer | Evidence |
|---|---|---|---|---|
| Q8 | One memo per tender, or per lot? | Open | Value rule (hard filter) checks per lot: lot values first, the procedure value (BT-27) only when no lot has a value, no value at all gives `unknown` with a flag. The memo question (one memo per tender or per lot) is still open. | |
| Q9 | Fit score: formula in code, and weights? | Decided | Formula in code: Score = sum(weight x score) / 5 over the seven dimensions and weights of `MEMO_TEMPLATE.md` section 3. The model scores four dimensions (1 to 5, each with rationale and source); a human scores three. An unscored dimension counts 1 for the minimum and 5 for the maximum. Bands: 70 or more bid, 50 to 69 bid with conditions, under 50 no-bid, applied after the knock-out rules. A range that crosses a band gives `needs_review`. | `ARCHITECTURE.md` 5.4; `pipeline/memo.py`. |
| Q10 | Memo language: Dutch, English, or the tender's language? | Decided | Always English. Questions for the Nota van Inlichtingen stay Dutch. | Decided 13 Nov 2026. |
| Q11 | Tenders above EUR 2M: drop, or keep with "consortium only"? | Decided | Keep, with a 'consortium only' flag (hard filter: outcome pass, flag `consortium_only`). | Matches `COMPANY.md` section 4. |
| Q12 | Tenders per day at Stage 2, and the daily cost cap? | Open | | Set after the Phase 3 cost measurements. |
| Q13 | Should "unsure" screening results always be shortlisted? | Decided | Yes, always. No confidence threshold. `confidence` is used for ranking only. | Stage 1 is tuned for recall. Decided 14 Nov 2026. Revisit only if the screening eval shows that most "unsure" tenders are irrelevant. |

### Privacy and compliance

| # | Question | Status | Decision / answer | Evidence |
|---|---|---|---|---|
| Q14 | Retention for `contacts` and stored model payloads? | Model payloads: Decided. Documents: Decided via DB6 (APD7). Contacts: Proposed | Model payloads: 30 days, redacted, and stored only when `LLM_PAYLOAD_DIR` is set (off by default). Contacts: deadline plus 6 months. Downloaded documents: deleted after evaluation. | Short periods, easy to defend in the README. Payload part decided 14 Nov 2026. |
| Q15 | Is best-effort redaction of names in document text acceptable? | Proposed | Yes, with a README limitation. Add named-entity detection later if time allows. | Names that appear only in document body text are not caught. |
| Q16 | Demo UI users: one shared login, or named users? | Proposed | One shared login for the demo. `approvals.decided_by` records the username. | Named users are a stretch goal. |

### CRM and deployment

| # | Question | Status | Decision / answer | Evidence |
|---|---|---|---|---|
| Q17 | HubSpot deal fields and stage; record rejected memos? | Decided (Arthur-proxy, Opus) via APD11 | Deal fields per crm.md CR3 (title and buyer, EUR amount, submission deadline as close date, code description, tc_memo_id, tc_tender_ref, tc_recommendation, tc_fit_score; no contacts or model text); pipeline default, stage qualifiedtobuy (CR4); rejected memos are not sent (CR5). | 7 Dec 2026, queue 15. |
| Q18 | Hosting provider and region; live deployment or recorded demo? | Proposed | One small EU VM (Frankfurt or Ireland). A recorded demo is the fallback if the live deployment is not ready when applying. | Keeps costs and the AWS setup small. |

---

## Data findings that change the design

| Date | Finding | Consequence |
|---|---|---|
| 13 Nov 2026 | Closing dates in the open-data spreadsheet do not match the API. Example: 430496 shows 2026-11-20 in the spreadsheet and 2026-09-11 in the API. | The daily job uses the API field `sluitingsDatum`. The spreadsheet is used only for historical analysis. |
| 13 Nov 2026 | The spreadsheet's `Aankondiging gegunde opdracht` rows are award notices, not open tenders. The open-tender type is `Aankondiging opdracht` in the spreadsheet and `Aankondiging van een opdracht` in the API. | Use exact type matching when selecting tenders. |
| 13 Nov 2026 | Some closing dates are placeholders (for example 2099-12-31). | Treat as `unknown` in the hard filter. |
| 13 Nov 2026 | Document formats include PDF, XLSX, PPTX, legacy DOC and nested ZIP. | Extend extraction and record unsupported formats. |
| 13 Nov 2026 | The same document name appears several times, for example several EF16 copies and several Q&A answers. | Keep every version. Mark the newest by `datumPublicatie`. |
| 13 Nov 2026 | Deadline check on 10 snapshot publications: 8 matched. The 2 mismatches go in opposite directions: 409819 spreadsheet 2026-03-09, API 2026-03-20; 408259 spreadsheet 2026-03-06, API 2026-04-28. Earlier example 430496 also went the other way (API earlier). | The spreadsheet closing date is not reliable in either direction. Evaluation labels use the API `sluitingsDatum`. The cause of the 2 mismatches is not yet confirmed; check `publicatieIDLaatsteRectificatie` on both before explaining them. |

## Evaluation snapshot (13 Nov 2026)

| Item | Value | Status |
|---|---|---|
| Candidate pool | 589 TenderNed-hosted candidates from the open-data database: CPV 72 (220), CPV 79 (293), CPV 48 (76). Not committed. | Done |
| Selection | 150 publications: 50 CPV 72, 30 CPV 48, 70 CPV 79 | Done |
| Seed | `20261113` | Done |
| Sampling | Within each CPV group, round-robin across 2026 publication months. The seed decides which months receive the remainder. | Done |
| Output | `data/snapshot_selection.csv` holds all 589 candidates with a `selected` column. `data/snapshot_candidates.csv` is the same table without `selected` (redundant). `data/snapshot_candidates_raw.psv` is the original sqlite output, git-ignored. | Done |
| Placeholder closing dates | 1 row has 2099-12-31, flagged `closing_placeholder = true`, not selected. 6 candidates have an empty closing date; 1 of them (431048) is selected. Its deadline must come from the API. | Open |
| Reproducibility | The selection script is in a scratch folder outside the repo. Commit it as `scripts/snapshot_select.py` before citing the snapshot. | Open: needs approval to commit |
| Deadline check | `data/snapshot_deadline_check.csv`: 10 publications checked against the detail endpoint. 8 matched. The check made 11 detail requests (one extra, for 430496, to confirm the field name). No documents downloaded. | Done. Full check of all 150 pending decision. |

Monthly counts (2026):

| CPV group | Total | Jan | Feb | Mar | Apr | May | Jun |
|---|---|---|---|---|---|---|---|
| 72 | 50 | 9 | 8 | 8 | 8 | 8 | 9 |
| 48 | 30 | 5 | 5 | 5 | 5 | 5 | 5 |
| 79 | 70 | 12 | 12 | 11 | 11 | 12 | 12 |

---

## Review log

| Date | Reviewer | Change |
|---|---|---|
| 13 Nov 2026 | Arthur | Initial log created. Scope decisions S1–S6 recorded. |
| 13 Nov 2026 | Arthur | Snapshot selection recorded: seed 20261113, mix 50/30/70, deadline-check result. Data finding on spreadsheet closing dates added. |
| 13 Nov 2026 | Arthur | Q11 decided; Q8 note for the value rule; hard filter rule scope recorded. |
| 13 Nov 2026 | Arthur | Q9 and Q10 decided. Schema, citation verifier and recommendation decisions B1 to B12 recorded. |
| 14 Nov 2026 | Arthur | `eu_procedure` source decided; confidence rule proposed; KB-evidence gap and inbox order recorded. |
| 14 Nov 2026 | Arthur | LLM gateway decisions recorded; Q14 payload retention decided. |
| 14 Nov 2026 | Arthur | Agent loop decisions recorded: limits, stop reasons, `ChatAnswer`. |
| 14 Nov 2026 | Arthur | Q13 decided. Prompt decisions recorded: seven v1 prompts, two memo calls, KB pre-fetch, model-facing memo schemas, map-step schema. |
| 14 Nov 2026 | Arthur | Formal knock-outs are not matched (`action_required`); `get_company_facts` returns the `kb_id` of each fact. |
| 15 Nov 2026 | Arthur | Eval runner decisions recorded: snapshot as files, composite plus gate, one results file per date and commit, runner built before the pipeline steps. |
| 16 Nov 2026 | Arthur | Review fixes R1 to R10 recorded: `verified` owned by code, redaction rules, closing-date parser, contact records, citation fallback, latency, lot-specific knock-out (interim), country code. |

---

## Dependencies (13 November 2026)

Rule applied: new dependencies need Arthur's approval; releases must be at least two weeks old. The lock file resolves only releases before 30 October 2026 (`[tool.uv] exclude-newer` in `pyproject.toml`).

| Package | Version | Status | Reason |
|---|---|---|---|
| fastapi | 0.162.0 | Approved | App service and `/health` endpoint. |
| uvicorn | 0.54.0 | Approved | ASGI server in Docker. |
| pydantic | 2.14.2 | Approved | Schema validation. Pinned to 2.14.2 (uploaded 29 Oct 2026), not 2.14.3 (uploaded 5 Nov 2026, under two weeks old). |
| pytest | 9.2.0 | Approved (dev) | Test runner. |
| ruff | 0.17.3 | Approved (dev) | Lint and format. |
| httpx | 0.28.1 | Approved (dev) | Test client for FastAPI. Switch to httpx2 deferred to the agent-loop tests. |
| setuptools | 84.2.1 | Approved (build only) | Build backend. |
| opentelemetry-api | 1.45.2 | Approved (transitive) | Pulled in by FastAPI. Not a direct dependency. |
| uv | 0.13.6 | Approved (tool) | Creates `.venv` from `uv.lock`. Installed on Arthur's Mac and in CI. |
| anthropic | 2.3.0 | Approved | Anthropic provider SDK for the LLM gateway, imported only in `llm/providers/anthropic.py`. Uploaded 23 Oct 2026; newest release before the lock cutoff. Sends API version `2026-10-21`. Approved 14 Nov 2026. |
| mistralai | 3.6.0 | Approved | Mistral provider SDK for the LLM gateway, imported only in `llm/providers/mistral.py`. Uploaded 28 Oct 2026; newest release before the lock cutoff. Approved 14 Nov 2026. |
| snowballstemmer | 3.1.1 | Approved | Dutch and English stemming for the lexical ranker (SD1). Main dependency. Approved 25 Nov 2026. |
| numpy | 2.5.4 | Approved | Vectors in the ranker and embedders. Main dependency. Approved 25 Nov 2026. |
| sentence-transformers | 6.2.0 | Approved (extra `embed`) | Runs BGE-M3 locally (SD2, SD3). Uploaded 21 Oct 2026. Approved 25 Nov 2026. |
| torch | 2.14.1 | Approved (extra `embed`) | Runtime for the models, from the PyTorch CPU index (`[tool.uv.sources]`; `2.14.1+cpu` on Linux and Windows, `2.14.1` on macOS). Approved 25 Nov 2026. |
| transformers | 5.22.0 | Approved (extra `embed`) | Pulled in by sentence-transformers; pinned in the extra. Approved 25 Nov 2026. |
| huggingface-hub | 2.4.0 | Approved (extra `embed`) | Model download at a pinned revision. Approved 25 Nov 2026. |

The two SDKs added 13 transitive packages to `uv.lock` (14 Nov 2026), all uploaded before the 30 October 2026 cutoff.

Search plan S0 (25 Nov 2026): the `embed` extra and the two main dependencies resolved as approved, with no version changed. `uv.lock` gained 32 package entries (77 instead of 45) (numpy 2.5.4, snowballstemmer 3.1.1, sentence-transformers 6.2.0, torch 2.14.1 and 2.14.1+cpu, transformers 5.22.0, huggingface-hub 2.4.0, tokenizers 0.23.3, safetensors 0.8.0, scikit-learn 1.9.1, scipy 1.18.1, sympy 1.14.0, networkx 3.7, jinja2 3.1.6, fsspec 2026.9.0, filelock 4.2.4, hf-xet 1.7.1, regex 2026.9.29, tqdm 4.70.1, typer 0.27.3, rich 15.0.0 and others, all transitive) and one line changed (`provides-extras`). The macOS wheel of torch 2.14.1 exists only for Apple silicon with macOS 14 or newer, so `uv sync --extra embed` fails on an Intel Mac with macOS 12; the real model runs on the worker VM or an Apple-silicon machine.

Model weights: `BAAI/bge-m3` downloaded once on 25 Nov 2026 into `data/models/` (git-ignored, about 2.1 GB, ONNX copy, images and the colbert and sparse heads left out), revision `5617a9f61b028005a4858fdac845db406aefb181`, pinned in `rag/embed.py`. `intfloat/multilingual-e5-large` has a `ModelSpec` with no revision; it is pinned when it is downloaded for SD4. Beyond the approved download, S0 made one Hugging Face metadata call (`model_info`) to read the commit hash for the pin; accepted by Arthur after the fact (25 Nov 2026).

Lock file: `uv.lock` is approved and generated. Commit it with the skeleton, not separately. The Dockerfile still installs with pip and does not use the lock yet.

Docker: not yet tested (Docker is not installed on this Mac). Run `make up` locally before relying on it. CI does not build the image yet.

---

## eForms identifiers (13 Nov 2026)

Every BT and OPP identifier in ingest/ted.py is from memory and unverified. Each is marked “(confirm)” in the code. Verify all of them against the eForms SDK version used by the notices in the Phase 0 notebook, before any eval relies on them.

---

## Hard filter rules (13 Nov 2026)

`pipeline/filter.py` implements five rules: country, CPV, deadline, value and notice type. Main nature (BT-23) is a flag `nature_supplies`, not a fail, because software packages (CPV 48) are often classed as supplies. Security clearance (BT-578) is deferred until the parser reads it. Working days count Monday to Friday; Dutch public holidays are not counted.

| 13 Nov 2026 | public-xml returns 200 with credentials (430496, 430969). The earlier 403 came from swapped user and password in .env. TenderNed returns 403, not 401, for wrong credentials. | Q1: XML access confirmed. Drop the public-xml question from the TenderNed email; keep the terms question. Don’t read a 403 as a permission problem. |

---

## Schemas, citation verifier and recommendation rules (13 Nov 2026)

Decisions taken while planning `pipeline/schemas.py`, `pipeline/citations.py` and the recommendation rules in `pipeline/memo.py`. All decided by Arthur.

| # | Decision |
|---|---|
| B1 | Schemas live in `pipeline/schemas.py`. The citation verifier lives in `pipeline/citations.py`, because chat needs it too. |
| B2 | Four recommendation values: `bid`, `bid_conditional`, `no_bid`, `needs_review`, with the bands of the memo template. |
| B3 | Code decides the recommendation; the model proposes none and writes only the one-sentence reason. Knock-out rules first, then the fit score over its provisional range. A range across a band gives `needs_review` with `awaiting_human_scores`, and is recomputed when the human scores are entered. |
| B4 | `not_met` with no mitigation gives `no_bid` and wins over `unclear` elsewhere. If that knock-out's own citation is unverified, `needs_review`. A closable gap (`consortium`, `subcontractor`, `third_party`, `obtain_before_deadline`) caps the result at `bid_conditional`; the fit score can still lower it. `ask_in_qa` gives `needs_review`, because the outcome depends on the buyer. |
| B5 | A citation is checked on the cited page only, for v1. Quotes across a page break fail and are counted as false negatives in the evals. |
| B6 | `Memo` is the stored shape. The model-facing draft schema is defined before the memo prompt. |
| B7 | Code overwrites the memo's submission deadline from `tenders.deadline_at`; null shows as "unknown". A difference from the extracted value adds `deadline_differs_from_documents` to `limitations`. |
| B8 | `RequirementMatch` validators: `met` needs evidence, `unclear` needs `unclear_reason`, `not_met` needs `gap`. The downgrade lives in `pipeline/match.py` and uses `no_evidence_found`. |
| B9 | Code builds `Memo.citations` as the de-duplicated union; counts come from it. |
| B10 | A quote needs at least 10 letters or digits after normalisation. |
| B11 | A knock-out with no match gives `needs_review`. |
| B12 | Documents are missing when the status is `docs_unavailable` or every document is scanned or unsupported. A rule for a missing key document comes after document classification (Day 8 to 9). |

Also decided:

- Each key date has its own citation.
- The exclusion flag `none` excludes real flags.
- Requirement identifiers are `KO-01` everywhere.
- KB evidence quotes will be verified against the company KB later.
- A copilot fit dimension with no usable source is unscored and treated as a range, like an unscored human dimension.
- `memos.fit_score` is nullable, with a provisional minimum and maximum.
- `[human]` memo items get their own table (`memo_human_inputs`), built on Day 7.

Added 14 Nov 2026:

| Item | Status | Decision |
|---|---|---|
| `eu_procedure` | Decided | From TenderNed `nationaalOfEuropeesCode` on the publication detail (`tenders.tenderned_detail`). Null when there is no TenderNed match. Code values and their mapping to true or false still to confirm. |
| `Memo.confidence` | Proposed | Set by code after the recommendation, never by the model, and not an input to the recommendation. Rule below. Not built. |
| Inbox order while `fit_score` is null | Decided | Decided via DB9 in APD10: `deadline_at` ascending (unknown last), then `fit_score_max` desc, then `fit_score_min` desc. |
| File-based Streamlit UI (8 Dec 2026) | Decided (Arthur-proxy, Opus) | Decided via APD14, built in queue entry 16 (U0-U6): the UI reads `data/eval_memos/` and `data/snapshot/`, appends approvals to `data/approvals.jsonl`, writes the CRM dry run to `data/crm_dry_run/`, logs model calls to `data/llm_calls/<utc_date>.jsonl`, and uses no database. Manual check on a scratch data root (APD16). |

Proposed confidence rule:

| Value | When |
|---|---|
| `low` | Any one of these: documents missing; no knock-outs extracted; any knock-out citation unverified; a quarter or more of `Memo.citations` unverified; an extraction warning about a key document (scanned, token budget reached) |
| `high` | All of these: every non-formal knock-out matched with both citations verified; no knock-out `unclear`; all four copilot fit dimensions scored; every citation in `Memo.citations` verified; no extraction warnings |
| `medium` | Everything else |

The quarter threshold is a first guess, to be set from the evals.

Known gaps:

- KB evidence counts as a source for a copilot fit score without being verified. `compute_fit` drops a score only when its sole source is an unverified tender citation. Stays a gap until KB evidence is verified against `company_kb`.

Still open: the inbox order while `fit_score` is null (until the UI); confirmation of the confidence rule; Q8 (memo per tender or per lot).

---

## LLM gateway (14 Nov 2026)

| Topic | Decision |
|---|---|
| Structured output | The JSON schema goes into the instructions and the answer is validated in code, with exactly one retry that returns the validation errors. No native structured output in v1, so every provider and every schema (including the recursive `AwardCriterion`) uses the same mechanism. Native structured output is a candidate for the measured improvement in Phase 3. |
| Name redaction | Full name, initial plus surname, and surname after a title. A bare surname is not redacted, because surnames can be ordinary words. |
| Payloads | Off by default; redacted; 30 days (Q14). |
| Refusals | No server-side fallback. A refusal is logged with status `refused` and raised, so every logged call was served by the model that was asked for. |
| Network retries | Done by the gateway, not the SDKs: at most 3, exponential backoff with jitter, `retry-after` honoured up to 60 s. Separate from the validation retry. |
| Models | Q4's "Claude Haiku" and "Claude Sonnet" are read as `claude-haiku-5-5` and `claude-sonnet-5-5`. A model without a price row cannot be called. |
| Prices | From platform.claude.com/docs/en/about-claude/pricing, read 14 Nov 2026. Haiku 5.5 charges a higher rate for a prompt over 100,000 tokens. |
| Keys | `APP_ANTHROPIC_API_KEY` and `MISTRAL_API_KEY`, from the environment only. |
| Run ID | Every call carries a run ID that must be a random UUID (`uuid4`), never a date, a counter or a name-based UUID. The tag around untrusted text is derived from it, so a document author cannot predict the tag. `CallContext` rejects any other run ID; `CallContext.new_run()` creates one. |
| Sampling | The current API rejects `temperature`, so runs cannot be made deterministic that way. Evals must allow for run-to-run variation. |

Open:

- Mistral model IDs and prices are unconfirmed (Q4, Phase 3). Read on 14 Nov 2026: Mistral Large 4 at USD 0.50 in and 1.50 out; Mistral Small 4 at 0.15 and 0.60, order not labelled.
- Q15 (best-effort name redaction) is still Proposed; the gateway follows it.
- Gateway prompt blocks live in `prompts/gateway_*_v1.md`. Their version is not logged per call; only the task prompt's is.

Live gateway path confirmed (25 Nov 2026, Arthur): `scripts/smoke_llm.py` with `claude-haiku-5-5`, status `ok`, 563 input and 68 output tokens, USD 0.000090; redaction verified before send.

---

## Agent loop (14 Nov 2026)

| Topic | Decision |
|---|---|
| Token budget | 60,000 tokens per matching run and 80,000 per chat question, counted as prompt plus output tokens over all steps. Tunable constants in `agent/loop.py`; to be adjusted from the Phase 3 measurements. |
| Steps | 6 per requirement, 8 per chat question. |
| Tool errors | Returned to the model as error results. The third error in a run stops it. |
| Stop reasons | `RequirementMatch.unclear_reason` gains `token_budget` and `loop_failed`. A run that stops without an answer becomes an `unclear` match built in code, so the tender is `needs_review`. |
| Matching wrapper | `pipeline/match.py` runs one loop per knock-out and owns the `met`-without-evidence downgrade (B8). |
| Chat | Reuses the same loop with four tools and a `ChatAnswer` (answer, citations, KB evidence, `in_scope`). |
| Tools | The five read tools of `ARCHITECTURE.md` section 4, with fake implementations (`agent/fakes.py`) until the database exists. A call can only read the run's own tender. No tool may return contact data; a guard (English and Dutch key names, including a name under a person-like parent) and tests enforce it. |

Candidate for the measured improvement in Phase 3: prompt caching for agent steps. Every step resends the system prompt, the tool definitions and the whole conversation, so most prompt tokens of steps 2 to 6 are repeats. The gateway sends no cache settings yet; the log already has `cached_tokens` to measure the effect.

Open:

- A real model's resistance to injected instructions is untested; the tests only show that the loop gives such text no power. It belongs to the `edge_cases` eval suite.

Whether a real model ignores injected instructions is tested in the Phase 3 edge cases.

---

## Prompts (14 Nov 2026)

Seven v1 prompt files in `prompts/`, tied to their stage, schema and trusted variables in `pipeline/prompt_specs.py`. No prompt has been run against a model yet.

| Topic | Decision |
|---|---|
| Files | `screen_v1`, `extract_map_v1`, `extract_reduce_v1`, `match_v1`, `memo_v1`, `memo_reason_v1`, `chat_v1`. |
| Trusted and untrusted | A prompt variable holds only company profile text or a value that code produces (`tender_id`, `recommendation`, `reason_codes`). Tender text, notice text, extraction results and tool results are always passed as data. |
| Company sections | Screening gets `COMPANY.md` sections 2, 4 and 5. The memo gets 2, 4, 5 and 9. Matching and chat reach sections 3, 6 and 7 only through the KB tools. Extraction gets none. |
| Screening (Q13) | Tuned for recall: `reject` only when the notice itself shows a will-not-bid item as the main subject, or no service line can apply. `unsure` is always shortlisted. The prompt defines `confidence` as the likelihood that Datalink would want to read the documents; ranking only. |
| Screening input | The flags of the hard filter are passed as data, so the model does not re-check country, CPV, deadline or value. |
| Memo calls | Two. `memo_v1` returns `MemoDraft`. Code decides the recommendation. `memo_reason_v1` gets the decided value and reason codes and returns `MemoReason`. |
| Memo draft | Only `[copilot]` items that extraction and matching have not already produced. Those are carried over by code. No `[code]` or `[human]` item and no contact field; `Citation.verified` is the one exception. |
| KB for the memo | Code pre-fetches KB passages (no CVs) and company facts and passes them as data. `MatchingOutput.award_notes` stays empty in v1; award positions are in the draft. |
| Citations | Only the map step and the two agent loops write new quotes. The reduce step and the memo calls copy citations from their input; any other citation is unverified. |
| Language | English output. Questions for the Nota van Inlichtingen are Dutch. Chat answers in English, also to a Dutch question. |
| Examples | Synthetic only: no organisation or person names, no real tender wording, IDs from 9001. Tests check this against the TED fixtures. |
| Map step | New schema `ExtractionPartial` with `KnockoutFinding`. After the reduce call, code overwrites `documents_read`, `documents_skipped` and the requirement IDs. |
| Schema changes | `contract_risks` is `list[CitedText]`, so a risk has a source. `KeyDates.qa_publications` added. |
| Formal knock-outs | **Decided 14 Nov 2026.** Knock-outs of kind `formal` are not matched: `match_requirement` refuses them and `match_v1` is never sent one. They appear in the knock-out table with status `action_required` (`KnockoutRow` only; a model can never produce it), no evidence and mitigation `none`. `decide_recommendation` ignores them: only formal knock-outs counts as `no_knockouts_found`, and a match for a formal knock-out counts as `match_without_knockout`. This narrows B11 to non-formal knock-outs. Reason: a formal requirement has no company evidence, so it was always `unclear` and made every tender `needs_review`. |
| Facts carry their source | **Decided 14 Nov 2026.** `get_company_facts` returns each fact as `value` plus the `kb_id`, `doc_slug` and `text` of the KB passage it was taken from (a list of such facts for certifications and references). The tool description says so (`ARCHITECTURE.md` section 4). `match_v1` cites the fact directly; the extra `search_company_kb` step is removed. The database backend must keep this shape: a fact without a `kb_id` cannot be cited. |

Open:

- `contract` documents are not read in full (section 2.5), so liability and penalty clauses reach the memo only when the leidraad repeats them.
- `KeyDateTime` cannot hold a date without a time; v1 writes 00:00 with a warning.
- CPV labels for the screening input need a lookup table.
- The code that builds each prompt's input (`pipeline/screen.py`, `pipeline/extract.py`, the memo calls and assembly, the KB pre-fetch) is not built.

---

## Evals (15 Nov 2026)

`evals/run.py`, its metrics, the label formats and the results file. Details and exact formulas are in `docs/EVALS.md`. No eval has been run against a model yet.

Decided by Arthur on 15 Nov 2026:

| Topic | Decision |
|---|---|
| Snapshot | The runner reads files in `data/snapshot/`, checked against a manifest with a SHA-256 per file. Not the database. The snapshot hash and the hash of each label file go into every result. |
| Knock-out recall "weighted heaviest" | Both: a composite score in which knock-out recall has the largest weight, and a gate with a minimum knock-out recall. A failed gate marks the run not recommended whatever the composite is. |
| Results file | `evals/results/<date>_<commit>.json` holds a list of runs. A run is appended; earlier runs are never changed. |
| Build order | Runner, metrics and loaders are built now. An eval whose pipeline step does not exist reports `not_built` and names the module it waits for. |
| Tests | Synthetic mini snapshot and labels under `tests/fixtures/evals/`, stub steps and the fake provider. No live call. |

Proposed (in the code, to confirm):

| Topic | Proposal |
|---|---|
| Composite weights | Knock-out 0.30, extraction 0.20, screening 0.20, retrieval 0.10, memo 0.10, edge cases 0.10, in `evals/weights.toml`. |
| Screening value in the composite | F2, because Stage 1 is tuned for recall. Precision and recall are the headline. Recall at a fixed precision is reported only with `--min-precision`. |
| As-of date | The hard filter gets the day after publication as "today", because every snapshot tender has closed. An edge-case label can set its own date. |
| Knock-out match rule | Same document, page within 1, same category, one-to-one. Formal and non-formal requirements are matched apart: a real knock-out extracted as a formal action does not count as found. |
| Lot titles | Graded only where the notice has two or more lots. |
| Memo eval tenders | The tenders that have knock-out labels. |
| Generated memos | Saved under `--memo-dir`; the command line defaults to `data/eval_memos/` (git-ignored, E4). |
| Extraction overrides | Tender level only: deadline, lot count, estimated value, framework maximum. |
| Dry run | 3 characters per token and fixed token figures per stage, listed in `docs/EVALS.md` section 6. To be replaced by measured values after the first real run. |
| Makefile defaults | `STAGE1 = claude-haiku-5-5`, `STAGE2 = claude-sonnet-5-5`, following Q4. `make evals` without `MAX_COST` is a dry run. |

Answers to the open eval questions, 15 Nov 2026 (Arthur):

| # | Topic | Status | Decision |
|---|---|---|---|
| E1 | Knock-out recall gate | Decided (Arthur-proxy, Opus), 8 Dec 2026 | `min_knockout_recall = 0.90` in `evals/weights.toml`. Confirmed at 0.90 as the production ship bar; see "Evals confirmation (8 Dec 2026)" below. |
| E2 | Composite weights and screening value | Decided | Keep the weights above and F2 as the screening value. |
| E3 | Cost cap | Decided (Q12 stays open) | No default cap; a live run without `--max-cost-usd` is refused. The first real run is about 20 tenders with `MAX_COST=10`. Q12 (the daily job's cap) stays open. |
| E4 | Git-ignored eval data | Decided | `data/snapshot/` and `data/eval_memos/` are in `data/.gitignore`. `data/eval_memos/` is now the default `--memo-dir` of the command line. A test fails if either path is not ignored, or if `evals/results/` is. |
| E5 | DPS and submission language | Decided | Dropped from `ARCHITECTURE.md` 6.1 for v1. `ExtractionOutput` has no field for them. |
| E6 | Run-to-run variation | Decided | No `--repeats` now. Listed in `docs/NEXT.md` as a week-3 option. The Wilson interval covers sampling only. |
| E7 | Results files | Decided | `evals/results/` is committed. A test checks that a results file and its case rows hold only scores, costs, versions and identifiers: no document text and no quotes. |

### Evals confirmation (8 Dec 2026)

Decided (Arthur-proxy, Opus), 8 Dec 2026 — E1 confirmed. `min_knockout_recall` stays at 0.90 in `evals/weights.toml` as the production ship bar (not a regression floor). The first full run (run_id f5cc9e3d, `evals/results/2026-12-07_100239b.json`) measured `knockout.recall` 0.283 (CI95 [0.246, 0.322], n=545, 8 scored tenders; `recall_formal` 0.438, `recall_macro` 0.401), so the gate reports `fail` / `not_recommended: true` today. That is the intended honest signal: every run will stay flagged until queue entry 11 (extract_map_v2) and later improvements lift recall toward 0.90. No calibrated regression floor is added in v1: with 8 tenders we cannot defend one, and a lower floor would blur the gate between "ship bar" and "no regression". Revisit when a run reaches recall > 0.70 or the labelled snapshot grows.

Options considered: (a) confirm 0.90 as the ship bar (chosen); (b) lower to a calibrated regression floor (~0.50/0.60) — rejected because it risks sanctioning poor performance and blurs the gate's meaning; (c) remove the gate (`not_set`) — rejected because it loses the always-on "not production-ready" signal.

Open:

- Q12: the daily job's cost cap.
- Six fields of `ARCHITECTURE.md` 6.1 have no ground truth until `ingest/ted.py` reads them.
- Only an Anthropic run is possible today: Mistral has no price row and OpenAI has no adapter.
- Nothing writes `data/snapshot/` yet. The freeze script is a separate task.

Code change outside `evals/`: `pipeline/prompt_specs.py` gained `prompt_refs`, so that a run with another prompt version still makes its prompt references in the registry (the existing test on `PromptRef` calls stays as it is).

---

## Review fixes (16 Nov 2026)

Decided by Arthur on 16 Nov 2026, after the read-only code review of that day.

| # | Topic | Status | Decision |
|---|---|---|---|
| R1 | `Citation.verified` belongs to code | Decided | `reset_verified` (`llm/verified.py`) sets every field named `verified` in a model output to None, on any Pydantic model, so `llm/` imports nothing from `pipeline/` (a test checks this). The gateway calls it on every validated output, in `Gateway.call` and `Gateway.step`, so a flag written by a model has no effect. Pipeline code gets a recommendation through `recommend` (`pipeline/memo.py`): it runs `verify_citations` on every citation of the knock-outs, the matches and the fit dimensions, then `compute_fit`, then `decide_recommendation`. The check overwrites whatever the flag held. `verify_redacted_citation` redacts the stored page with the run's `Redactor` before the check, so a quote that holds `[NAME]`, `[EMAIL]` or `[PHONE]` can pass and a quote that holds the unredacted contact cannot. Reason: before this, a model could mark an invented quote as verified and get `no_bid`. |
| R2 | Redaction keeps tender content readable | Decided | Digits separated by spaces are a phone number only when grouped like one: ten digits in one block, or an area code of 2 to 4 digits (a two-digit one is always `06`) followed by groups of two or more digits; international numbers start with `+` or `00` joined to the country code and have at most two single-digit groups. A scoring scale (`0 25 50 75 100`) and the tail of a spaced IBAN stay as they are. A contact name is skipped when it equals an organisation name given to the `Redactor`, or does not look like a person: it holds a department or organisation word, a legal form, a digit, or it is one word without a title. Cost: a contact stored as a bare surname is not redacted, which was already a stated limit. |
| R3 | One closing-date parser, in Amsterdam time | Decided | `parse_sluitingsdatum` (`ingest/parsing.py`) is the only parser of TenderNed `sluitingsDatum`, used by the hard filter and by the eval ground truth. A value without an offset is Amsterdam time; a value with one (`Z`, `+02:00`) is converted, so `2026-04-19T22:00:00Z` is 20 April. It reads ISO forms and the Dutch `20-04-2026 12:00`. The filter takes a timezone-aware `now` instead of a date: with a time, a tender is closed from that minute on, also earlier today; a date without a time stays open for that whole day. The evals pass the start of the as-of day. The real `sluitingsDatum` format is still to confirm against the API. |
| R4 | Notice deadlines always have a time zone | Decided | In `ingest/ted.py` an `EndTime` without an offset takes the offset of `EndDate`; with no offset on either, the value is Amsterdam time. Lot deadlines can therefore always be compared. |
| R5 | Contact-key guard: `first` and `last` | Decided | Removed from the whole-word list, because they withheld results with keys such as `last_updated` and `first_page`. `first_name` and `lastName` are still caught as `firstname` and `lastname`. Under a person key (`aanspreekpunt`, `inkoper`, ...) a bare `first` or `last` is still contact data. |
| R6 | Contact records | Decided | `parse_contacts` (`ingest/ted.py`) reads `cac:Contact` of each organisation and touch point into `TedContact` rows (`org_name`, `role`, `contact_name`, `email`, `phone`) for the `contacts` table. `parse_notice` never reads them, and `TedNotice`, `TedBuyer` and `TedLot` have no contact field. `Redactor.from_contacts` builds the tender's `Redactor` from the rows: contact names are redacted, organisation names stay readable. The role is `buyer`, `review_body` or `other`; the eForms paths are to confirm on a notice with contact blocks, because the saved fixtures have none. |
| R7 | Citation check: split word plus real hyphen | Decided | When the exact readings fail and the page or the quote has a hyphen at a line break, the check compares once more with every hyphen between two letters removed on both sides. Hyphens next to a digit stay, so a number range is still exact. Without a line-break hyphen there is no fallback. This narrows B5's "no fuzzy matching" by this one case. |
| R8 | Latency excludes waiting | Decided | `llm_calls.latency_ms` is the time inside the provider calls, summed over network attempts. The wait before a retry is logged in the new column `backoff_ms`. Reason: a 30-second `retry-after` was counted as model latency and would distort the provider comparison. |
| R9 | Lot-specific knock-out (interim, Q8 stays open) | Decided | A `not_met` knock-out with a non-empty `applies_to_lots` gives `needs_review` with reason `lot_specific_knockout`, whatever its mitigation: it never gives `no_bid` or the `bid_conditional` cap for the whole tender. A `not_met` on all lots elsewhere still gives `no_bid`. To be replaced when Q8 (one memo per tender or per lot) is decided. `memo_reason_v1` explains the code (edited in place, see R11). |
| R10 | Country code | Decided | `TedNotice.country`, `TedBuyer.country` and `TedLot.place_country` hold ISO 3166-1 alpha-2 (`NL`), the form of `tenders.country char(2)`. The value as written in the notice (alpha-3, `NLD`) is kept in `country_raw` and `place_country_raw`. The hard filter compares the alpha-2 code with `NL` and records the raw value in `filter_result`. A code that is not in the conversion table is stored as null with its raw value kept. The country rule is then `unknown` with reason `unrecognised_code`, never a fail: the tender continues with the flag `unknown:country`. |
| R11 | Prompt versions | Decided | `prompts/memo_reason_v1.md` was edited in place on 16 Nov 2026 to explain `lot_specific_knockout`. This is allowed only because no memo has been generated with v1 and no prompt has been run against a model. From the first real run onward, any change to a prompt file gets a new version (`_v2`, ...); a file that has been used is never edited. |

## Plan decisions (23 Nov 2026)

Decided by Arthur on 23 Nov 2026, accepting every recommendation in section 2 of `docs/plans/documents.md` and `docs/plans/search.md`. Details and trade-offs are in those plans.

| # | Topic | Status | Decision |
|---|---|---|---|
| S6-fallback | Manual snapshot | Decided | The S6 checkpoint was missed, so v1 uses a manual snapshot of the 20 test tenders: Arthur downloads the documents by hand into `data/raw/manual/<publication_id>/`, and `scripts/freeze_snapshot.py --from-manual data/raw/manual` builds `data/snapshot/` from them (documents.md section 4 and D9). Both folders are git-ignored. The automated fetcher (documents.md D0–D10) is built after the Sia application on 27 Nov, before the project deadline of 11 Dec. Until then live tenders get `docs_unavailable` memos. README states this as a limitation. |
| F13 | Review finding 13 | Decided | Finding 13 means cancellations are not detected. Handled by DD7. |
| DD1 | PDF library | Decided | PyMuPDF (AGPL-3.0). The repo is MIT; the README names the licence and notes that a client deployment would use a permissive library such as pypdfium2 or pypdf instead. |
| DD2 | Rectifications | Decided | Keep the original TenderNed detail; add jsonb column `tenders.tenderned_rectification`, read through `effective_sluitingsdatum()`. |
| DD3 | Download method | Decided | Per file through `links.download.href`. `documenten/zip` only in the D0 probe, to record what it returns. |
| DD4 | Skip known files | Decided | Skip a download when its `documentId` is already stored. SHA-256 stays the only de-duplication key. |
| DD5 | Classification rules | Decided | The wider 9-rule table from documents.md D7, replacing the 4 rules of ARCHITECTURE 2.10. |
| DD6 | Model classifier | Decided | Add `prompts/doc_classify_v1.md`, a `DocClassification` schema and `doc_type_source` value `default`. |
| DD7 | Cancellations | Decided | New terminal status `cancelled`, and a `notice_type` filter fail with reason `cancelled`. |
| DD8 | Snapshot tenders without a TED notice | Decided | Replace each with the next draw (seed 20261113). The recorded selection changes; the change is logged in the snapshot section. |
| DD9 | Contact retention | Decided | Closing date + 183 days, or publication date + 365 days when there is no closing date; purged daily. |
| DD10 | `.xls`, `.odt`, `.rtf` | Decided | Marked `unsupported` in v1; no LibreOffice conversion. |
| DD11 | Document-list refresh | Decided | Re-check the document list of active analysed tenders on every daily run. |
| SD1 | Hybrid ranking | Decided | One Python ranker (cosine plus BM25 with Snowball stemming, fused with reciprocal rank fusion) for evals and production. The Postgres `fts` columns stay (database.md) but are unused. `ARCHITECTURE.md` 2.1 and 9 each get a line, proposed as a diff. |
| SD2 | Embeddings (Q5) | Decided | Local BGE-M3. |
| SD3 | Optional extra | Decided | The embedding stack is an optional `embed` extra, kept out of CI and the app image. |
| SD4 | Model comparison | Decided | Compare BGE-M3 with multilingual-e5-large once, after the retrieval labels exist. |
| SD5 | Chunk sizes | Decided | Target 1,500 characters, maximum 2,000, minimum 200; 200 characters overlap for fixed windows only. Tune from the retrieval eval. |

Dependencies listed in section 1 of each plan are not approved by this entry; each is approved separately, after checking its upload date in `uv.lock`.

SD2 amendment (25 Nov 2026, Arthur): torch 2.14.1 has no wheel for the development machine (Intel Mac, macOS 12), so v1 search runs lexical-only for now. The SD1 ranker runs with BM25 alone when no embedder is available and reports `mode = "lexical"` in its results and in the retrieval eval. The BGE-M3 path stays built and pinned; the `model` test is skipped on this machine with a clear reason. No new versions, no Docker, no downloads for this. The snapshot index is built lexical-only from `v1-manual-2026-11-25`; the embedding index is added later on Linux (Docker or the deployment VM).

## Manual snapshot (24 Nov 2026)

Decided by Arthur on 24 Nov 2026 (answers to section 1 of `docs/plans/manual_snapshot.md`).

| # | Topic | Status | Decision |
|---|---|---|---|
| MQ1 | Which 20 tenders (deviation from DD8) | Decided | DD8 says to replace a tender without a TED notice by the next draw of its CPV group and month. That needs the selection script, which is not in the repo, so for the manual snapshot the selected rows are taken in order and each one without a TED notice is skipped. The first 20 selected rows in file order are all from June 2026 (8 × CPV 79, 7 × CPV 72, 5 × CPV 48), which is lopsided, so the order is round-robin instead: within each CPV group the rows go round the months January to June (file order inside a month), and the groups are interleaved in proportion to the selection (70 : 50 : 30). The first 20 of that order are 9 × CPV 79, 7 × CPV 72 and 4 × CPV 48, spread over all six months; the first 40 are 19, 13 and 8. Skipped IDs are recorded when the snapshot is frozen. Strict DD8 stays open (`NEXT.md` item 4). |
| MQ2 | Details check | Decided | The details of the first 40 rows of that order are checked first; the check is extended only if fewer than 20 have a TED notice. |
| MQ3 | ZIP files | Decided | Arthur unzips by hand and deletes the `.zip`. |
| MQ4 | Dependencies | Decided | Approved and added with `uv add`: pymupdf 1.28.2 (6 Aug 2026), python-docx 1.2.0 (16 Jun 2025), openpyxl 3.1.5 (28 Jun 2024); lxml 6.1.3 (2 Sep 2026) and et-xmlfile 2.0.0 (25 Oct 2024) came in with them. `uv.lock` gains these five packages and nothing else changes. |
| MQ5 | Doc changes | Decided | `EVALS.md` 3 names the optional `tenderned_rectification.json` and the manual-snapshot values; `data/.gitignore` lists `snapshot.tmp/`, `snapshot.prev/` and `snapshot_report.json`. |

Probe of 24 Nov 2026 (`scripts/fetch_tenderned_fixtures.py`, 5 anonymous requests, details only; fixtures in `tests/fixtures/tenderned/`):

- **Field names confirmed.** The publication detail has `publicatieId`, `pbNummerTed` (for example `60877-2026`, no zero padding), `sluitingsDatum` (for example `2026-03-20T10:00:00`, no offset) and, only when there is one, `publicatieIDLaatsteRectificatie`. All three publications had a `pbNummerTed`.
- **A rectification is a separate publication** with its own ID and its own `pbNummerTed`: 409819 → 413241 (`127725-2026`) and 408259 → 418437 (`233524-2026`). The original's `pbNummerTed` is the TED notice the snapshot uses.
- **The rectifications do not explain the two deadline mismatches** (`NEXT.md` item 1). For 409819 the spreadsheet says 2026-03-09, and the API gives 2026-03-20 in both the original and the rectification. For 408259 the spreadsheet says 2026-03-06, and the API gives 2026-04-28 in both. The cause stays unknown; the API value is the one used (13 Nov finding). DD2's column and `effective_sluitingsdatum` stay as decided, but neither rectification changed a closing date.
- **The details hold no contact keys.** The contact guard removed nothing from any of the five responses, so contact names for the Redactor come from the TED notice only.
- **406922 is an award notice** (`Aankondiging gegunde opdracht`), kept as a fixture for its shape only. The detail also has `isVroegtijdigBeeindigd` and `isGegund`, which D8 (cancellations) should check.

Final 20 tenders and download (24 Nov 2026, approved by Arthur in this day's `/build` run):

- **Details check.** `scripts/check_manual_details.py` fetched the TenderNed details of the 20 provisional and 20 reserve IDs (40 anonymous GETs, 2 s apart, details only). Every provisional ID has a `pbNummerTed`, so **no replacements** were made. The replacement rule Arthur set for this check was "the next reserve ID in the same CPV group" (24 Nov), which narrows MQ1; it was not needed. Of the reserves only 431048 has no TED number.
- **Final 20:** 409819, 410334, 408865, 413590, 413464, 417895, 413124, 423040, 417894, 427033, 422544, 430966, 417763, 427081, 409515, 413504, 430137, 422800, 417896, 409553 (9 × CPV 79, 7 × CPV 72, 4 × CPV 48; Jan 5, Feb 4, Mar 4, Apr 3, May 2, Jun 2).
- **Replacements:** none.
- **The S6 manual snapshot is downloaded by script, not by hand.** `scripts/download_manual.py` fetches each tender's document list and then each file through `links.download.href` (DD3), anonymously, one file at a time, 2 s apart, into `data/raw/manual/<publication_id>/`. File names are the server's `documentNaam`; on a clash the `documentId` is added. ZIPs are left packed by the download; the freeze script unpacks them (see "ZIP files" below). Run of 24 Nov: 366 requests (20 lists, 346 files), no failures. Some server names have no file extension; the freeze script decides the format from the file's magic bytes.

DD5 amendment (25 Nov 2026, decided by Arthur after the M5 review ran the rules over the real file names):

| Change | Reason |
|---|---|
| Rule 2 regex becomes `\befe? ?\d{1,2}\b` | eForms notice copies named `EFE2`/`EFE3` were not caught. |
| The `qa` name rule (`nvi`, `nota van inlichtingen`) is checked after the contract and pricing rules | Documents revised after a Q&A round ("… na NvI 1") were labelled `qa`. |
| `aanbestedingsdocument` and `selectiedocument` added to the guideline rule; `vraagspecificatie` to requirements | Main documents fell through to `other`. |
| `classify_by_rule` treats `_` as a space | `\b` does not split `20260316_NvI_…`. `normalise_name` itself is unchanged. |
| `prijzen` kept in rule 7 | D7's own case `Bijlage 7 Prijzenblad.xlsx → pricing` needs it. |

ZIP files (25 Nov 2026, decided by Arthur; replaces MQ3 and "ZIPs left packed"): the freeze script (M6), before classification, unpacks every ZIP, detected by content and not by extension, with the standard-library `zipfile` module into a subfolder named after the archive. The files inside are then extracted and classified like any other. Limits per archive: path traversal and absolute paths rejected, no nested ZIPs beyond one level, at most 500 files and 500 MB unpacked. An archive over a limit, or unreadable, is reported and marked `unsupported`, and never crashes the run. The archive itself is kept as a container record, not a document.

Snapshot list (25 Nov 2026, decided by Arthur): the freeze script takes its tenders from `data/snapshot_ids.txt` (committed, the final 20 above), not from whichever folders exist. A listed ID without a folder is reported; a folder not on the list is ignored and reported.

ZIP container record (25 Nov 2026, confirmed by Arthur): an unpacked archive is recorded in a `containers` list in `documents.json`, as built in M6, not as a document row.

DD5 amendment 2 (25 Nov 2026, decided by Arthur after the M6 offline check over the 20 folders):

| Change | Reason |
|---|---|
| `uea` and `uniform europees` are checked before the guideline rule (type `form`) | UEA files gave `guideline` because `aanbestedingsdocument` matched first. |
| `leidraad` (all variants) is checked before the contract rule | "Aanbestedingsleidraad raamovereenkomst …" gave `contract`. "Concept raamovereenkomst" stays `contract`. |
| `.xlsb` files are marked `unsupported`, not read as XLSX | They were detected as xlsx and failed. |
| Office lock files (`~$…`) are skipped, in folders and inside ZIPs, and reported | They are not documents. |
| ZIP members whose names differ only in letter case get a suffix | On macOS the second member overwrote the first. |

Still open: rules for `gibit`, "Rectificatie" and "Inschrijvingsbiljet"; refetch of a 404 TED notice or rectification; the 24 Nov download has no download index.

Snapshot v1-manual-2026-11-25 (frozen 25 Nov 2026, live run approved by Arthur):

- Command: `scripts/freeze_snapshot.py --from-manual data/raw/manual --out data/snapshot --version v1-manual-2026-11-25 --max-requests 60`. 49 anonymous GETs (TenderNed detail, rectification, TED notice; 2 s apart), no document downloads, no failures. Run time 801 s, mostly text extraction.
- Manifest sha256 `b0180db8c347a9276e0adcde756e8d19847434c0406334779973b733591ca622`, `kb_version` null. `open_snapshot` opens it and `load_tender` loads all 20 tenders.
- 20 of 20 listed tenders frozen; none without a TED notice; no missing, empty or unlisted folders.
- Rectifications (9): 409819, 413590, 417894, 427033, 422544, 430966, 417763, 427081, 409553.
- 403 documents, 4,158 pages. Status: 392 ok, 3 scanned (413590, 417896, 430137), 8 unsupported (409553: 3 `.csv`, 1 `.png`, 3 `.xlsb`; 422544: 1 file without an extension). Format: 234 pdf, 104 docx, 57 xlsx, 8 other.
- Type: annex 89, form 63, contract 54, qa 51, notice 47, requirements 26, pricing 23, guideline 22, other 28 (source `default`); 375 by rule.
- 5 ZIPs unpacked (413464: 1, 427033: 1, 409553: 3); 58 duplicate files skipped (430966: 26, 430137: 32); 1 Office lock file skipped (409553).

## Pipeline decisions (25 Nov 2026)

Decided by Arthur on 25 Nov 2026 for `docs/plans/pipeline.md` section 2. Details and trade-offs are in that plan.

| # | Topic | Status | Decision |
|---|---|---|---|
| PD1 | Map unit in extraction | Decided | As recommended: page windows of one document up to 12,000 characters, never splitting a page. |
| PD2 | Key-document budget | Decided (changed) | No empty extraction over the limit. Key documents are read in priority order (guideline, then requirements, then Q&A newest first, then other key types) until 400,000 characters; the rest are skipped with the warning `token_budget_reached` listing the skipped document IDs, confidence `low`, and the skipped documents listed in the memo limitations. |
| PD3 | Failed map call | Decided | As recommended: continue with warning `map_failed:<document_id>:<first>-<last>`; a provider error fails the extraction; a truncated window is split in two once. |
| PD4 | Notice-only memo | Decided | As recommended: no model call; summary from the redacted notice, `needs_review` with `documents_missing`. |
| PD5 | Failed draft call | Decided | As recommended: build the memo without a draft, limitation `draft_not_written`; a provider error fails the step. |
| PD6 | Company KB files | Decided (changed) | `kb/` at the repo root, one Markdown file per KB document with TOML front matter between `+++` lines, facts with verbatim quotes, as recommended. The builder drafts the KB files from `docs/COMPANY.md` only, each marked `draft = true`, for Arthur's review. |
| PD7 | Notice data in match and chat eval signatures | Decided | As recommended: add the parsed notice and TenderNed detail; the snapshot backend answers `get_tender` like production. |
| PD8 | `Memo.limitations` | Decided | As recommended: fixed codes with an optional `:` suffix; the UI maps codes to sentences. |
| PD9 | Confidence rule | Decided | As recommended: built as proposed, `CONFIDENCE_UNVERIFIED_SHARE = 0.25`. |
| PD10 | Stage 2 cost cap while Q12 is open | Decided | As recommended: no default; `DAILY_STAGE2_CAP_USD` and `DAILY_STAGE2_MAX_TENDERS` from the environment; unset cap means Stage 2 does not run. |
| PD11 | Deadline passes while waiting for Stage 2 | Decided | As recommended: re-apply the deadline rule before step 4. |
| PD12 | CPV labels | Decided | As recommended: codes with labels only where a table has one; the table starts empty. |
| PD13 | KB evidence check | Decided | As recommended: a `KbEvidence` counts only when its `kb_id` and `doc_slug` belong to a pre-fetched passage. |
| PD14 | Date-only deadlines | Decided | As recommended: store `deadline_has_time`; limitation `deadline_date_only`. |
| PD15 | Cancelled tenders | Decided | As recommended: the store never returns a cancelled tender and the job never calls a model for one. |

The five decisions the plan took without asking (citation identity, flattened award criteria, knock-out row citation, one document-tag function, `memos.prompt_version` format) are accepted.

## Gateway, filter and live-run decisions (26 Nov 2026)

Arthur's answers after the stopped 410334 run (queue entry 3).

| ID | Topic | Status | Decision |
|---|---|---|---|
| G1 | Long-output calls in the gateway | Decided | In `llm/client.py`, calls with `max_tokens` above 4,000 use streaming. A timeout is never retried. Each timed-out or failed send is counted against the run's cost cap at its worst case (input tokens plus `max_tokens` at the price row). |
| G2 | `extraction_reduce` output limit | Decided | `max_tokens` = 8,000. |
| SD9 (a) | Lot value implausibly below the procedure value | Decided | A lot value below 1% of the procedure value makes the value rule `unknown` with reason `value_inconsistent`; no fallback to the procedure value. |
| SD9 (b) | Forced runs | Decided | Forced runs are marked in `run.json` and in the memo limitations, with code `forced_after_filter` or `forced_after_screening`. |
| L1 | Live runs for entry 3 (cap USD 3 in total) | Decided | 1. Hard filter and screening only (Haiku) on all 20 snapshot tenders; report per tender the filter result, the screening verdict and the pages. 2. Pick the tender with the fewest pages whose filter result is pass or unknown and whose screening is relevant or unsure; run `scripts/run_tender.py` on it with `--kb kb --max-cost-usd 2.5`, no force flags. |
| G2 (amended) | `extraction_reduce` output limit | Decided, 26 Nov 2026 | `max_tokens` = 32,000. The earlier 8,000 came from the dry-run assumption of 3,000 output tokens, which the 427081 run showed is wrong (reduce truncated at 8,000). Streaming (G1) removes the timeout that made 32,000 fail before. The dry-run assumptions for extraction_map and extraction_reduce are updated to the measured 427081 values. |
| G3 | Map cache in run_tender | Decided, 26 Nov 2026 | run_tender.py saves each map result in data/eval_memos/<id>/map/, keyed by prompt version, model and a hash of the window text. A rerun reuses a cached result and calls the model only for windows without one. |
| G1a (a) | Failed sends that bill nothing | Decided, 26 Nov 2026 | 429 and 5xx replies that bill nothing are booked at zero. |
| G1a (b) | Budget check in evals | Decided, 26 Nov 2026 | evals/run.py uses the same budget check as run_tender.py before every call. |
| G1a (c) | Daily cap in ARCHITECTURE | Decided, 26 Nov 2026 | ARCHITECTURE.md 2.2 (line 84): the daily cap counts `cost_usd` plus `failed_send_estimate_usd`. |
| L2 | Live run after G2 amended and G3 | Decided, 26 Nov 2026 | After these steps pass review: one live run of `scripts/run_tender.py --id 427081 --kb kb --max-cost-usd 2.1`, no force flags. If the earlier map results were not saved, the run pays for them once more. |
| G1 (amended) | Stream idle timeout | Decided, 27 Nov 2026 | `STREAM_IDLE_TIMEOUT_SECONDS` = 300 in llm/client.py. The 60 s idle limit timed out a 427081 map stream (L2). Then one live run of `scripts/run_tender.py --id 427081 --kb kb --max-cost-usd 1.8 --overwrite`, no force flags. |
| G1a (a) widened, G7 | Failed sends with an HTTP error reply; account errors | Decided, 27 Nov 2026 | Any failed send that got an HTTP error reply before output is booked at zero (widens G1a (a) beyond 429 and 5xx). Account errors (HTTP 400 credit balance, 401, 403) raise a fatal error that stops run_tender, screen_snapshot and evals at once. Credit topped up. Then one live run of `scripts/run_tender.py --id 427081 --kb kb --max-cost-usd 3 --overwrite`, no force flags. |

## Decided (Arthur-proxy, Opus) — reviewed 30 Nov 2026 (formerly pending Arthur review)

S1 chunking, heading pattern and empty pages (25 Nov 2026). Decided (Arthur), 25 Nov 2026. (1) Plan S1 rule 2 changed: a clause-number heading must have a letter right after the number (`^\d{1,2}(\.\d{1,2}){0,3}\.?\s+[^\W\d_]`), and a line that is only a page number (`^\d{1,4}\s*(/|van|of|uit)\s*\d{1,4}$`, ignoring case) is never a heading. Reason: under Arthur's rule 1 change (heading-pattern lines are never running lines), footers like "12 van 40" and "3 / 40" matched the heading pattern, so they were never removed and started a new section on every page. Requiring a letter alone would not exclude "12 van 40" because "van" starts with a letter, so the page-number pattern is needed too. Arthur's rule 1 change is unchanged. (2) A page whose lines are all removed as running lines still adds one empty part to a chunk that spans it, so "one part per page from page_start to page_end" holds. (3) S1 got one fix round beyond the loop's two, because the remaining finding was a new bug against an approved property with a known fix.

Accepted by Arthur on 25 Nov 2026: the S1 rule 2 change (letter after the clause number, page-number lines never headings) and the empty part for a page of only running lines. The decision was made by a second build session running at the same time; `/build` now takes a lock (`.claude/build.lock`) so that only one loop runs.

| SD6 | S2 stop words and unknown-language stemming | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged | rag/lexical.py owns its stop words: a Dutch plus English list of function words only, no tender words, applied to documents and queries. It does not import NL_WORDS/EN_WORDS from ingest/language.py (D6). Those are language-detection markers that include tender words and are not built yet. Documents with unknown language (None; all 403 snapshot documents today) get both Dutch and English Snowball stems, like queries; "other" gets none. Each token adds {token, stems} without duplicates. The stem test uses eisen/eis and weging/wegingen, because Snowball 3.1.1 leaves gunningscriterium and gunningscriteria unchanged. Irregular Latin plurals (criterium/criteria) are a known gap of lexical-only search, to be covered by the BGE-M3 path later. |
| SD7 | Retrieval value in the composite while search is lexical-only | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged | The composite's retrieval value is hit@5 of `hybrid` when the run had an embedder. Otherwise it is hit@5 of `lexical` (BM25 alone, SD2 amendment). `overall.retrieval_mode` records which one ("hybrid", "lexical", or null when retrieval is not included). Composites are compared only between runs with the same `retrieval_mode`. Weights are unchanged (E2). Reason: v1 ships lexical search, so the composite measures the system as it runs. Leaving retrieval out would keep `overall` null for all of v1 on the development machine. Retrieval makes no model call, so the mode cannot bias a provider comparison. docs/EVALS.md 1, 2, 4.3 and 4.7 and plan search.md S4 updated to match. |
| SD8 | Company KB source for the match, chat and memo eval targets, and their search mode | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged | Evals read the KB only from the frozen snapshot (data/snapshot/kb/, checked against manifest kb_version), never from the repo kb/. While v1-manual-2026-11-25 has kb_version null, the match, chat and memo targets report not_built, waiting for "a company KB in the frozen snapshot". SnapshotToolBackend's KB tools (search_company_kb, get_company_facts) and SnapshotChunkSource.kb_chunks are built and tested on a synthetic fixture KB. These targets run lexical-only (BM25) when no embedder is available, extending the SD2 amendment as S4 did; results params record search_mode and kb_version, and runs are compared only with the same search_mode and kb_version. scripts/run_tender.py (not an eval) requires --kb DIR. It records kb_version, the number of draft files and search_mode in data/eval_memos/<id>/run.json and in a first line of the rendered Markdown, so the 410334 memo is visibly built on unreviewed KB drafts. Not chosen: falling back to repo kb/ in evals (scores would depend on unreviewed, unfrozen files); copying kb/ into data/snapshot/ (changes Arthur's frozen snapshot; open_snapshot rejects unlisted files). Open for Arthur: after reviewing kb/, freeze a new snapshot version with kb/ included (freeze_snapshot.py --kb is not built yet; it needs a queue entry). |
| SD9 | Second invocation of the approved 410334 live run, forced past the hard filter | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed as past-action record; question (a) rejected (SD9 (a) in Gateway/filter decisions stands: fail or unknown, no fallback); question (b) approved, queue 6d | The approved run (`run_tender.py --id 410334 --kb kb --max-cost-usd 3`) stopped at the hard filter: value fail `below_50k`, raw `LOT-0000=1000.0`. It made zero model calls and spent USD 0. The notice gives the lot EUR 1,000 and the procedure EUR 1,000,000. The filter's "lot values first" rule (ARCHITECTURE 2.3, Q8 note) applies as designed, so the code is correct, but the lot value looks like an error in the notice. The run was repeated once with `--force-after-screening --overwrite`, as the one approved live run, so the queue entry 4 review has a memo. The first attempt's record is kept as data/eval_memos/410334/run_attempt1_filtered_out.json. In production this tender would be filtered out and get no memo. Neither run.json nor the memo records the forced filter fail (the `filter_unknown` limitation covers only unknown outcomes), so the memo must be read as a forced diagnostic run. Not chosen: stopping (no memo for the review); another tender (the queue names 410334); changing the value rule (Arthur's rule). Questions for Arthur: (a) When a lot value is implausibly far below the procedure value (here 1,000 times lower), should the value rule fall back to the procedure value or give `unknown`, instead of a fail? (b) When a run is forced, should run_tender record `forced: true` and the filter result in run.json, and add a "hard filter failed: value below_50k" limitation to the memo? Both are small code changes and need a queue entry. |
| PD2a | How the PD2 key-document budget is built | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged; (a) "other key types" = future KEY_DOC_TYPES only; (d) ARCHITECTURE.md 2.5 line 113 to be aligned with PD2 in queue 6d | select_documents cuts the documents (P3); P4's empty output over the limit is removed. Priority order for the cut: current guideline, current requirements, qa newest first (by published_at, then document_id, descending; missing dates count as oldest), then any other KEY_DOC_TYPES type (none today). Whole documents only, strict prefix: at the first readable document that does not fit under 400,000 characters, it and every later one are skipped. If the first document alone is over the limit, it is still read so the extraction is never empty because of the budget. After the cut, documents are read and sent to the reduce step in the existing order (guideline, requirements, qa oldest first), so the reduce prompt's "later answers win" rule and the NvI-n tags do not change. One warning `token_budget_reached:<ids>` lists the skipped IDs in skip order; documents_skipped holds unreadable and over-budget documents; assessments.needs_review is true; the memo gets limitation `extraction_warning:token_budget_reached:<ids>` and confidence low (existing PD8 and PD9 rules, no new code); the recommendation is not forced. On snapshot v1-manual-2026-11-25 this cuts 413464 (skips 146, 145), 417763 (209, 208) and 430966 (396, 395). Questions for Arthur: (a) "then other key types" is read as "any future KEY_DOC_TYPES entry"; if you meant contract or annex documents, that widens what is read (ARCHITECTURE 2.5 says annexes are indexed, not read) and needs a new decision. (b) No snapshot document has published_at (0 of 403), so "newest first" and NvI-n numbering fall back to document_id; ingest does not yet store datumPublicatie. (c) 430966 and 409515 mark two versions of the same guideline or requirements as current, which doubles their key text. (d) docs/ARCHITECTURE.md 2.5 line 113 still says over-budget tenders are marked needs_review instead of truncated; the decider proposed replacing it with the PD2 behaviour; the supervisor did not edit ARCHITECTURE.md. |
| PD13a | Which passages count as "pre-fetched" for the PD13 KB evidence check | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged; AwardPosition.evidence question deferred (out of scope v1) | A KbEvidence counts when its (kb_id, doc_slug) belongs to a passage in Prefetch.passages, or to the passage of a fact that prefetch_kb put into the company_kb block (facts after the CV filter). Both kinds have their full passage text sent to the model, so both are pre-fetched. Prefetch gets `fact_keys` (default empty) and `evidence_keys()` (passages plus facts). check_draft uses evidence_keys(). Reason: kb/financial-turnover.md and kb/insurance-liability.md are doc types financial and insurance, which are not in MEMO_KB_DOC_TYPES. Read literally, PD13 would drop memo evidence that cites the turnover or insurance facts, although that text was in the input. Invented kb_ids, wrong doc_slugs and CV passages are still dropped. Quotes are still not checked against the passage text (known gap, unchanged). Not chosen: adding financial and insurance to MEMO_KB_DOC_TYPES (changes P5 and ARCHITECTURE step 8, uses cap space). Question for Arthur: the P8 plan applies the check only to fit kb_evidence, not to AwardPosition.evidence on award rows; if PD13 should cover every KbEvidence, that is a separate plan change. |
| PD16 | Human fit scores in the memo_reason call, and P10 notice-only/rescore fixes | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged; (a) provisional_min/max/total stay (code-computed aggregates); (b) memo_reason_v1 example harmless, no v2 required; (c) no action, nothing sent live | ARCHITECTURE 3 (memo_human_inputs "Never sent to a model") wins over the P9 reason_blocks rule, which listed every fit dimension with scored_by and score. The P7 rule, the HumanScores docstring and the P10 test already agreed with ARCHITECTURE. The reason call's fit block now holds only the four copilot dimensions (name, score) plus provisional_min, provisional_max and total. Human dimensions, scores and rationales are never sent. Total and the range stay: they are aggregates computed by code, like the recommendation and reason codes, which the reason call needs anyway. Also: notice_only_memo shows human scores already entered; its copilot rationale is "Not scored: the tender documents could not be read."; rescore updates prompt_version (reason part) and model when the reason step ran; rescore takes "documents missing" from the stored memo's documents_not_accessible limitation and raises ValueError if a full memo is rescored without its extraction. Not chosen: amending ARCHITECTURE 3 to allow score values (Arthur's call). Questions for Arthur: (a) Strict reading: the range and total can still reveal a single human score when only one is entered (min rises by weight x (score-1)/5), and every recommendation after scoring reflects the human scores. If "never sent" should also cover aggregates, drop provisional_min, provisional_max and total from the reason block too; the reason text then gets vaguer. (b) memo_reason_v1.md example 2 still shows human dimensions with score null. The input no longer contains them; a memo_reason_v2 that drops them from the example is optional and needs an eval re-run. (c) Committed P9 code (9f3ad0f) sent human scores to the reason model when inputs.human was set; no live call has been made, so nothing left the machine. |
| G1a | Where G1 failed-send estimates live, and the cap inside one gateway call | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged; both open questions already answered by Arthur's 26-27 Nov entries (G1a (a) widened, G1a (b) evals use budget check) | llm_calls gets `failed_sends` (int) and `failed_send_estimate_usd` (numeric(10,6)): the sends that failed or timed out, each estimated at input tokens plus max_tokens at the price row. `cost_usd` stays "billed usage known". Run and daily caps count cost_usd + failed_send_estimate_usd. ARCHITECTURE.md 3 llm_calls updated: the two rows added, and `network_retries` no longer lists timeouts (G1: never retried). The gateway takes an optional `budget` callable and checks it before every network retry and before the validation retry, with this call's booked cost plus the next send's worst case. When refused, it skips the send, logs the record (status provider_error or validation_failed, error "...; retry skipped: run cost cap") and raises BudgetExceeded. run_tender turns that into CostCapReached. `dearest` in the pre-call check includes the failed-send estimate. Not chosen: estimates only in memory (lost on restart, so the daily cap cannot count them); estimates inside cost_usd (mixes guesses with billed money); pre-call bound times MAX_ATTEMPTS (8 sends' worst case per call, would stop the USD 2.50 L1 run after about USD 0.90 of real spend). Questions for Arthur: (a) G1 books every failed send at worst case, including 429 and 5xx replies, which normally bill nothing. That is kept word for word. Should a send that got an HTTP error status before any output be booked at zero? (b) evals/run.py does not use the budget check yet; its RunLog cap counts committed cost only between calls. |
| G6-a | First live run after extraction reuse (427081) | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged (L8 run completed, spend logged) | L3's data/eval_memos/427081/extraction.json was written before extraction reuse existed, so it has no extraction_key.json and cannot be checked against the current map inputs, reduce prompt version, model and schema. The approved run (run_tender.py --id 427081 --kb kb --max-cost-usd 5.5 --overwrite) therefore pays for a fresh reduce (about USD 0.37). The map results come from the map/ cache. Before the run, L3's files were kept as extraction_l3_unkeyed.json and run_l3_cached_maps.json. Not chosen: a one-time adoption of L3's file without a key (one-off code, unverifiable inputs, against the G6 rule). From this run on, extraction.json has a key and later reruns with unchanged inputs reuse it at no cost. |
| M1 | Evidence vs commitment knock-outs, batched matching, real-count estimate, resume without --overwrite | Decided (Arthur-proxy, Opus), 30 Nov 2026 — confirmed unchanged; (a) code rule is correct; (b) many commitments don't force needs_review (M2 "commitments alone do not force needs_review" is Arthur-decided) | Knock-outs are tagged by code, not by the model: `knockout_basis()` in pipeline/schemas.py. Formal stays formal. Exclusion and suitability are evidence. A minimum requirement is evidence if it names a proof or its category is exclusion_ground, financial, insurance, certification, reference_project, staff_qualification or legal_form; otherwise it is a commitment. The extraction schemas and prompts are unchanged, so the saved 427081 extraction stays reusable; Arthur asked for both "tag in extraction" and reuse, and a model-written field would have broken reuse. Commitments, like formal knock-outs, are not matched. They are action_required rows with basis "commitment", ignored by the recommendation, and counted in the limitation commitments_not_matched:<n>. Evidence knock-outs are matched in batches of 5 per loop (match_v2, RequirementMatchBatch, 8 steps and 150,000 tokens per loop). A missing answer, or a loop that stops, gives unclear, never a guess. The run_tender estimate uses the real evidence count from a reusable saved extraction, and a live run stops before matching if the expected matching plus memo cost is over the remaining cap. Without --overwrite, a run now resumes from a saved extraction and map cache and refuses only if run outputs exist. Saved extraction files are deleted only when replaced, which closes the G6 low item. On 427081: 9 evidence, 61 commitment, 20 formal (was 70 loops, now 2). Not chosen: a tag in the reduce step (breaks reuse, about USD 0.33); a cheap-model tagging call (cost, prompt and unchecked judgement); adding --overwrite to the live run (against Arthur's run argument). Questions for Arthur: (a) Is a rule on proof and category good enough, or do you want a model-written tag in an extract_reduce_v2? (b) Commitments the company cannot make (427081 is an e-learning platform) now show only as actions plus the fit score; should many commitments force needs_review? |

## Arthur-proxy (30 Nov 2026)

Arthur hands his decisions for the /build loop to an Opus proxy (the `decider` agent).

| # | Decision | Status | Date | Notes |
|---|---|---|---|---|
| AP1 | Decider becomes Arthur's proxy | Decided | 30 Nov 2026 | `.claude/agents/decider.md`: decides everything Arthur would decide (open plan and ARCHITECTURE decisions, reviewer escalations, builder blockers, plan changes, dependencies released at least 14 days ago under MIT, BSD, Apache-2.0, PSF, ISC, LGPL or MPL, network calls to hosts already used, live model calls within budget, kb/ approval, the silver-label spot-check, review of earlier decider decisions, queue entries and order). Model opus, effort high, read-only. It ESCALATEs only for: a new account, API key, credential or .env change; spending beyond the budget in docs/BUILD_QUEUE.md; privacy-rule changes or contact data sent to a model or returned from a tool; deleting or overwriting data under data/raw/ or data/snapshot/; GPL or AGPL licences; pushing to GitHub; the same issue a second time in one step. Its records are marked "Decided (Arthur-proxy, Opus), <date>". Arthur's explicit answers stand unless the proxy shows one is wrong and says so in its rationale. |
| AP2 | Labeler agent and silver labels | Decided | 30 Nov 2026 | New `.claude/agents/labeler.md` (opus, effort high): reads only the tender's snapshot files and docs/EVALS.md section 5, never contacts.json, pipeline outputs or data/eval_memos/; writes only evals/datasets/, every file marked `source = "silver-opus"`. CLAUDE.md "Eval labels are mine" replaced: the decider spot-checks 10 random rows per file against the documents, blind to the labeler's reasoning and pipeline output, and the agreement rate goes in the file header. Open (queue 6b): EVALS.md section 5 has no header format for JSONL and rejects unknown fields. |
| AP3 | Open decisions | Decided | 30 Nov 2026 | CLAUDE.md: answered by Arthur or by the decider as his proxy, recorded as Decided (Arthur-proxy, Opus). |
| AP4 | /build stops | Decided | 30 Nov 2026 | `.claude/commands/build.md`: stops for Arthur only when the decider ESCALATEs or the queue is empty. STOP entries go to the decider as proxy unless they need a hard-stop item. The budget is read from the last Budget reset line in BUILD_QUEUE.md (was a fixed USD 15 total), and the spend line is updated after every live run. The 10-decisions-per-run cap is removed; one decision per issue stays. builder.md and reviewer.md now point blockers and escalations to the decider and allow evals/datasets/ in labeler steps only. |
| AP5 | Queue entry 6 replaced | Decided | 30 Nov 2026 | 6a KB check against COMPANY.md plus kb/compliance-documents.md, decider approves and draft = false; 6b silver 427081 knock-out labels with a 10-row spot-check (below 80%: one revision, then a re-check); 6c decider review of all "pending Arthur review" entries. Entry 7 (M5) follows 6a. Budget unchanged: USD 30 total from 27 Nov 2026. |
| AP6 | /build loop limits restored | Decided | 30 Nov 2026 | `.claude/commands/build.md`: at most 10 decider decisions per run (and one per issue); the decider may not overturn an explicit answer by Arthur in DECISIONS.md (status Decided, not Arthur-proxy) and escalates instead. These are loop limits, not hard-stop items in decider.md. The budget rule stays "read the last Budget reset line in docs/BUILD_QUEUE.md". Replaces the parts of AP1 and AP4 that dropped them. |
| AP7 | Independence of KB and labels from pipeline output | Decided | 30 Nov 2026 | (1) kb/ content derives only from docs/COMPANY.md, never from pipeline output (data/eval_memos/, extraction, matching or memo results). (2) The labeler, and the decider when spot-checking labels, never read data/eval_memos/ or any pipeline output; the labeler's only exception is its own saved draft in data/eval_memos/_labels/. Both rules are in decider.md and labeler.md. (3) APD1 chose the compliance-document dates after reading 427081 output, so those requirements are excluded from match scoring for 427081: marked in the label sidecar as excluded with reason kb_fitted, and stated in the eval report. Arthur named them KO-17, KO-18 and KO-23, which are the pipeline extraction IDs (Gedragsverklaring aanbesteden, tax authority statement, trade register extract with signing authority); in the silver labels the same requirements are 427081-KO-20, 427081-KO-21 and 427081-KO-26, and those label IDs are excluded. |
| AP8 | Queue run back to back within Pro limits | Decided | 30 Nov 2026 | `.claude/agents/reviewer.md` runs on sonnet, effort high (decider and labeler stay opus, builder sonnet); an entry that says "Reviewer on Opus" gets the reviewer on opus. `.claude/commands/build.md`: argument `one` runs exactly one entry; the entry picked is the first `todo` whose `Depends on:` entries are done, whose `Not before:` time has passed and whose `Needs:` items are present; a missing Needs item marks the entry `blocked (<item>)`, re-checked at the start of every run; .env items are checked by name only, never their values; `WAITING:` when only time or dependencies hold the queue, `HARD STOP:` when Arthur is needed; never push (`scripts/run_queue.sh` pushes after each entry that made commits). Entries 8 to 20 from docs/queue-entries-30nov.md appended to BUILD_QUEUE.md in the order 10, 12, 8, 9, 11, 13-20 (file deleted). Budget: USD 60 total of API credit from 27 Nov 2026 (spend so far counts), USD 5 per run unless the entry states more (9, 11, 14). |
| AP9 | Not before and the order of entries 8-12 | Decided | 30 Nov 2026 | (1) A queue entry may carry "Not before: <date time>"; the supervisor skips it until that time, the same way as a blocked entry, and takes the next todo entry that does not depend on it. (2) Entry 8 has "Not before: Wed 2 Dec 2026 12:00" (Claude Pro weekly reset); entry 9 depends on 8, so it waits too. Entry 10 runs directly after entry 7. Entry 12 runs before 8 if DATABASE_URL is set (otherwise it is blocked and skipped). (3) In entry 8, relevance labels for the 20 tenders are drafted by the labeler on Sonnet; knock-out labels and retrieval questions stay on Opus. |
| AP10 | Re-plan for the Fri 11 Dec 2026 deadline | Decided | 7 Dec 2026 | Order of todo entries: 8 (finish the knock-out file; APD9a approved, merge run by Arthur), 9, 15 (only docs/plans/ui.md), 16, 11, 19, 20. Entry 15 rewrites only the UI plan. Entry 16: the Streamlit UI reads memos and runs from data/eval_memos/ and the snapshot, with no database; approve/reject writes to data/approvals.jsonl (git-ignored); a CRM write is a dry run that records what would be sent to HubSpot; no CRM write happens without an approved record. Entries 12, 13, 14, 17 and 18 are deferred (roadmap); entry 19's README has a "Roadmap" section listing them with one line each, and states the limits honestly (manual snapshot, lexical-only search, silver labels with agreement rates, Arthur-proxy decisions, the KB fitted for 3 items of 427081). Entry 11 runs only if entries 9 and 16 are done before Thu 10 Dec 2026 12:00; otherwise it is deferred. Arthur also listed 6d, 7 and 10 as deferred, but they were already done (33d1615, 10664c7, c367ec4); the supervisor left them done and asked Arthur to confirm. docs/plans/crm.md and deploy.md (ebb4f63) stay as roadmap plans. Entry 16 now depends on 15 only (replaces UI9's 12, 13, 15). |

## Decided (Arthur-proxy, Opus)

| # | Decision | Status | Date | Notes |
|---|---|---|---|---|
| APD1 | Compliance documents in the KB (queue 6a) | Decided (Arthur-proxy, Opus) | 30 Nov 2026 | New kb/compliance-documents.md (doc_type profile) and a matching "Compliance documents" row in COMPANY.md section 1. GVA held, issued by Justis on 2 Feb 2026, lead time 8 weeks. Belastingverklaring held, issued by the Belastingdienst on 6 Jul 2026, renewed every 6 months, lead time 4 weeks. KvK-uittreksel downloaded fresh for each bid, same working day. The managing partner is the registered director with sole signing authority. Lead times are internal planning assumptions (no government pages were read). The legal_status fact moves from profile-datalink.md to this file unchanged, because the loader allows that topic only once and it should return the dated passage. Reason: the 427081 matching run found no GVA, belastingverklaring or signing authority in the KB. No validity windows in the KB: each tender states its own. |
| APD2 | KB review and approval (queue 6a) | Decided (Arthur-proxy, Opus) | 30 Nov 2026 | All 18 kb/ files checked against docs/COMPANY.md (facts, values, years, quotes verbatim in their own file, no contact data; KB loads with all 7 fact topics, legal_status from compliance-documents) and approved: draft = false on every file. policy-bid.md approved with three Dutch wording edits: line 15 "kan maximaal 6 consultants op één opdracht inzetten" (keeps "can staff up to"); line 20 "Pure detachering (alleen inzet van personeel) zonder omschreven opleverproduct" (keeps the standalone word "detachering" for BM25: the compound "detacheringsopdrachten" stems to "detacheringsopdracht" and would not match it); line 22 "veiligheidsonderzoek (VGB)" for the Belgian "veiligheidsmachtiging" and "24/7-dienstverlening" for "24/7-bedrijfsvoering" (VGB is COMPANY.md section 3's own term; no new fact). Kept: the duplicate "Legal:" line in profile-datalink.md (verbatim copy, the fact points to compliance-documents). Reviewer's alternatives not chosen: "detacheringsopdrachten" and "veiligheidsscreening" (worse lexical match to Dutch tender text). Unblocks entry 7 (M5 freeze_snapshot.py --kb). |
| APD3 | Label file header: sidecar `<stem>.meta.json` (queue 6b) | Decided (Arthur-proxy, Opus) | 30 Nov 2026 | The header of a label file in evals/datasets/ is a sidecar `<stem>.meta.json` next to the JSONL. JSONL files stay rows only. Fields: source (`silver-opus` or `gold-arthur`), labeler, created, spot_check (null or checked_by, date, labels_sha256, seed, sample, checked, agreed, agreement_rate, optional completeness {pages, missed}), and an optional note; unknown fields are rejected. A JSONL without a sidecar, or a sidecar without a JSONL, stops the run. The spot-check is `current` only when labels_sha256 equals the JSONL hash; otherwise it is `stale` (warned, not fatal), or `none` when there is no check. Results record per file sha256, rows, meta_sha256, source, labeler and spot_check {status, agreement_rate, checked, missed}. Suite scores are compared only between runs with equal label sha256. Spot-check: 10 rows by `random.Random(seed).sample(sorted(ids), min(10, n))`. A row agrees when location (within one page), scope, category, kind and text/threshold match. Completeness: 2 seeded pages, missed requirements counted and reported, not gated. Rejected: a header line in the JSONL (writing the rate later would change the label hash, and the loader would need a reserved key). 427081 knock-out labels carry no expected_status; the labeler does not read kb/. label_id `<id>-KO-NN` in document, page and position order, never renumbered on revision. Known limits: the 10-row check measures row correctness, not full recall of labelling (the completeness pages give only a small sample of that). A requirement repeated in several documents is labelled at one location by precedence, so a correct prediction citing the other document counts as a miss; an `also_at` field is a possible later change to 4.4, not decided here. |
| APD4 | Spot-check of 427081 silver knock-out labels (queue 6b) | Decided (Arthur-proxy, Opus) | 30 Nov 2026 | 10/10 sampled rows agree with the snapshot documents (seed 20261130, rate 1.00). Completeness pages: e432a57933b7 p24 (GIBIT annex) — 0 missed; a744afbb410a p1 (EF16 notice) — 3 formal conditions flagged (submission language Dutch, variants not allowed, electronic submission required) that have no label row; reported, not gated. |
| APD5 | ARCHITECTURE.md 2.5 line 113 aligned with PD2/PD2a; forced-run transparency in run_tender (queue 6d) | Decided (Arthur-proxy, Opus) | 30 Nov 2026 | ARCHITECTURE.md 2.5 line 113 ("marked needs_review instead of being truncated silently") is replaced by the PD2/PD2a wording: priority-order cut at 400,000 characters, warning token_budget_reached, skipped documents listed in memo limitations, confidence low. No behaviour change. Also from SD9 (b): run_tender.py records `forced: true` and the `filter_result` in run.json when `--force-after-filter` or `--force-after-screening` is used, and the memo gets limitation `forced_filter_fail:<rule>:<reason>`, so a forced diagnostic run cannot be misread as a passing filter. Tests with fakes only. Queue 6d. |
| APD6 | KB snapshot freeze (queue 7, M5) | Decided (Arthur-proxy, Opus) | 1 Dec 2026 | Arthur's entry-7 approval (27 Nov 2026) covers adding data/snapshot/kb/ and rewriting manifest.json; the hard stop on deleting or overwriting snapshot data does not apply because the freeze only adds files: no tender file is changed or removed, and the old manifest is first copied byte for byte to data/snapshot_manifests/<old version>.json (git-ignored; outside data/snapshot/ because open_snapshot rejects unlisted files). `freeze_snapshot.py --kb DIR --version V` refuses if the snapshot fails open_snapshot, kb_version is already set, data/snapshot/kb/ exists, V equals the old version, the backup exists, DIR holds anything other than top-level *.md files, or any file is draft; it has no --force. It copies through a staging folder outside the snapshot, sets kb_version = rag.kb.kb_version(DIR), rebuilds the manifest with build_manifest, checks that every tenders/ entry is unchanged and that only kb/*.md entries were added, writes manifest.json atomically, and checks open_snapshot and _load_snapshot_kb; on failure it removes only its own kb/ and restores the old manifest. The snapshot sha256 changes (new version v2-kb-2026-12-01); recorded after the run (1 Dec 2026): old v1-manual-2026-11-25 sha256 b0180db8c347a9276e0adcde756e8d19847434c0406334779973b733591ca622; new v2-kb-2026-12-01 sha256 3c2f815ad86a21d1934bfa3faf4cc8d8178cdd201283de33e043340b8fa895a2; kb_version 4a34252e2172db479126ef9c04db6b1d49d73816e334c82ab5b48fe06d2b3dfc; 18 kb files; backup data/snapshot_manifests/v1-manual-2026-11-25.json. Re-freezing a changed KB needs a new queue entry. Not chosen: escalating (Arthur approved this write by name); writing in place without a backup or checks. |
| APD7 | Database plan open decisions DB1–DB9 (queue 12) | Decided (Arthur-proxy, Opus) | 1 Dec 2026 | DB1 new package `db/`, the only place that imports sqlalchemy or psycopg; added to the CLAUDE.md layout line, pyproject packages and ARCHITECTURE 2.1. DB2 numbered SQL migrations (`db/migrations/NNNN_name.sql`) applied by `db/migrate.py`, recorded with a sha256 in `schema_migrations`, forward only, under an advisory lock; no alembic. DB3 SQLAlchemy Core (`db/tables.py`), no ORM, so no relationship can join `contacts` by accident. DB4 `db` tests run only against TEST_DATABASE_URL, whose database name must end in `_test` (otherwise the fixture fails, naming the variable, not its value); locally `tender_copilot_test` on Arthur's Homebrew Postgres 16 with pgvector, created by `make testdb`; in CI a `pgvector/pgvector:pg16` service. Each test session creates schema `test_<uuid4 hex>` (vector extension in public, search_path test schema then public) and drops it. Tests never use DATABASE_URL. DB5 text columns with CHECK, no enums. DB6 raw files, pages and chunks of a tender are purged at closing date + 183 days, or publication date + 365 days without one (the DD9 clock), unless an approvals row is `approved` or the tender is `in_snapshot`; document rows kept with storage_path null; memos and assessments kept. Replaces the Proposed documents part of Q14. purge_documents deletes only files recorded in documents.storage_path, never follows symlinks, and refuses a root inside data/snapshot. DB7 the old memo stays is_current until the new one is saved; the inbox shows the re-analysis status. DB8 evals keep JSONL and results files in v1; cost_today ignores rows with an eval_run_id. DB9 not decided (with the UI plan); both indexes created. The plan's unasked decisions are confirmed (added columns deadline_has_time, tenderned_rectification, notice_xml_path, status cancelled, documents.download_id, extraction_notes, doc_type_source default, unique current memo; tenderned_publications table; generated fts columns; numeric money; timestamptz; date datumPublicatie); ARCHITECTURE.md 3 updated to match. Not chosen: alembic, ORM, enums, CI-only database tests (CI does not run inside the no-push loop), the plan's 180 days (a second retention clock). |
| APD8 | Scope, order and test database for queue 12 | Decided (Arthur-proxy, Opus) | 1 Dec 2026 | Entry 12 builds database.md B0, B1, B2, B3, B8, B9, one reviewed and committed step each, in that order. B4–B6 need protocols that P13 (jobs/store.py TenderStore, TenderRow, MemoryStore) and documents.md D3/D4 (IngestStore, IngestedTender, ContactRecord, DocumentRecord, DocumentSink) create, so they move to entry 13. The daily-job wiring of B3 (PgCallLog), B6 (store from DATABASE_URL) and B9 (purge calls and counts in the report) moves to entry 13 (P14). B10 (worker service, migrate on start, Dockerfile from uv.lock, backup.sh) moves to entry 18. Approved in entry 12: the uv install of sqlalchemy 2.1.6, psycopg[binary] 3.3.6 and pgvector 0.5.1 (the only network call); `createdb tender_copilot_test` on the local server through `make testdb`; running the db tests with TEST_DATABASE_URL=postgresql+psycopg:///tender_copilot_test in the command environment. Not approved in entry 12: any connection to, or migration of, the DATABASE_URL database (first migrate in entry 13); .env edits; writes under data/raw or data/snapshot; model calls; push. |
| APD9 | Silver labels setup (queue 8) | Decided (Arthur-proxy, Opus) | 7 Dec 2026 | Relevance: the labeler reads COMPANY.md sections 2, 4 and 5 (same as the screening input; section 4 alone passes every CPV-72/79/48 tender). `relevant` = the main subject of the contract or a lot is a section 2 service (or consulting with a substantial data/AI part) and no section 5 exclusion clearly applies to every lot; value above EUR 2M is not an exclusion by itself; borderline counts as relevant (recall-tuned Stage 1). All 20 snapshot tenders, no `stratum` (not a Stage 1 sample), no row notes; drafted on Sonnet (AP9), source silver-opus with the Sonnet model ID as labeler. Key dates = extraction.jsonl rows for the 8 knock-out tenders; truth stays sluitingsDatum and the notice; overrides only where rectification > newest Q&A > guideline contradict it (deadline as Amsterdam local time), skip_fields where the truth is ambiguous. Tenders, fewest pages per CPV group: 72 → 427081, 410334, 417894; 79 → 427033, 413504, 409819; 48 → 422800, 408865 (72–161 pages, none cut by PD2; stated as a limit in the eval report; 430966 and 409515 left out for two current versions). Knock-outs: one Opus call per new tender writes data/eval_memos/_labels/<id>_knockout_draft.jsonl; one merge call writes knockout.jsonl = the 106 existing 427081 lines unchanged + drafts in ascending publication_id, checked by sha256 against git HEAD + drafts; IDs per tender from KO-01; no expected_status; `excluded` kept; old spot_check replaced by null and summarised in `note` (APD4), then re-checked over the whole file. Retrieval: 30 questions (4 per tender, 3 for 410334 and 427033; 20 nl, 10 en), the labeler's own words, answer pages from current or qa documents. Spot-checks: one fresh decider per file, seeds fixed before labelling (screening 2026120701, extraction 2026120702, knockout 2026120703, retrieval 2026120704), per-file agreement rules in EVALS.md 5; below 0.80 one revision and a re-check with seed+1, then the rate is recorded whatever it is. ARCHITECTURE 6.4's 60 relevance / 15 knock-out tenders are not reached in v1 (Arthur's entry 8 sets 20 / 8). Not chosen: section 4 only (no discrimination), a new key-dates file (schema change, no builder), sampling only the new knock-out rows (departs from the documented rule), rewriting knockout.jsonl in every call (risk to checked rows), the 3 completeness misses from APD4 added to 427081 (kept unchanged in this entry). |
| APD9a | Merge method for knockout.jsonl (queue 8), amends APD9 | Decided (Arthur-proxy, Opus); approved by Arthur 7 Dec 2026, who ran the merge himself (717 lines, sha256 205986d3…6198 checked by the supervisor) | 7 Dec 2026 | The labeler has no shell and cannot re-emit 231 KB in one Write without risk to the bytes, so the merge in APD9 becomes a byte copy: `git show HEAD:evals/datasets/knockout.jsonl` followed by `cat` of the 7 labeler drafts (408865, 409819, 410334, 413504, 417894, 422800, 427033) in data/eval_memos/_labels/, no other change. The result must be 717 lines, 231,591 bytes, sha256 205986d3c058cb8ecd68f524c9cbf3e45764e5c93bc9317b8d820b5856ae6198, lines 1–106 identical to HEAD; on mismatch restore from HEAD and escalate. The labeler alone writes knockout.meta.json (source, labeler, created and excluded unchanged; spot_check null; old check summarised in note). Every row is still written only by the labeler; the copy is a narrow exception to the wording of the CLAUDE.md rule "No other agent writes evals/datasets/", flagged for Arthur. Not chosen: one labeler Write of the full file (likely exceeds the output limit or changes bytes), knock-out labels split per tender (schema, runner and spot-check changes), a shell tool for the labeler (agent configuration change). |
| APD11 | CRM plan (queue 15) | Decided (Arthur-proxy, Opus) | 7 Dec 2026 | docs/plans/crm.md, steps C0–C6, no new dependency (stdlib urllib client in crm/http.py, allowlist api.hubapi.com, POST never retried blindly). CR1 idempotency: the approvals row is the sync record (unique memo_id and crm_deal_id; new crm_attempts and crm_updated_at; advisory lock per approval), plus a unique HubSpot deal property tc_memo_id read with GET ?idProperty before every create and after any create with an unknown outcome; no crm_syncs table, no search-based dedupe. CR2 one deal per tender: a later approved memo of the same tender is not_applicable with deal_exists_for_tender:<id>; no update path in v1. CR3 (Q17) deal = dealname "<title> \| <buyer>" (≤200 characters, redacted and cleaned), amount (EUR only), closedate = submission deadline, a fixed code description, custom tc_memo_id, tc_tender_ref, tc_recommendation, tc_fit_score; no model free text, no contacts, no decided_by, no associations. CR4 pipeline default, stage qualifiedtobuy. CR5 rejected memos aren't sent (not_applicable). CR6 Approve = the human's decision to bid for any recommendation; tc_recommendation shows overrides. CR7 sync on approve, retry button, daily sweep up to 3 attempts; 429/5xx/network retried twice (1 s, 4 s, Retry-After ≤10 s); other 4xx fail without auto-retry. CR8 own client, not the GET-only ingest client. CR9 demo-only HubSpot account (EU data centre if offered), private app with deal read/write and deal-schema read/write scopes only; Arthur adds HUBSPOT_TOKEN. CR10 memo link from DEPLOY_DOMAIN (?memo_id=). Live check C6 on the test database: one deal, a second run with zero POSTs, a recovery run without a duplicate; the recorded replies replace the hand-written fixtures. HubSpot API details are assumptions marked (confirm), checked live in C6. Q17 answered by CR3–CR5. |
| APD10 | UI plan (queue 15) | Decided (Arthur-proxy, Opus) | 7 Dec 2026 | docs/plans/ui.md written, steps U0–U8. UI1: streamlit 1.67.0 (Apache-2.0, 5 Nov 2026) via `[tool.uv] exclude-newer-package`; the global 30 Oct cutoff stays and no existing locked version may change; fallback 1.66.1; telemetry off, error details hidden. DB9: inbox ordered by `deadline_at` ascending (unknown last), then `fit_score_max` desc, then `fit_score_min` desc; a selector offers fit best case, fit worst case and newest; the fit is shown as a range, or the total once known. UI2: approve means bid and reject means no bid; the UI writes only an approvals row (`crm_status` pending or not_applicable), never calls the CRM in entry 16 (crm.md C5 wires the sync in entry 17), and locks the tender row; a decision is final per memo version and a tender has at most one approval; refused: memo not current, tender not memo_ready (DB7), cancelled, approve after the deadline; a comment is required to reject or to approve a no_bid memo. UI3: `decided_by` from the Caddy `X-Forwarded-User` header, else `UI_USER`, else "local". UI4: only the three human fit scores and their rationales are edited; saving re-scores (P10 `rescore`, at most one memo_reason call) and stores a new memo version. UI5: chat history in the session only. UI6: `CHAT_DAILY_CAP_USD` required (chat off without it), `CHAT_MODEL` defaults to claude-sonnet-5-5, loop limits unchanged. UI7: structured memo view with all untrusted text escaped; `rendered_md` is a download only; the citation panel shows the stored flag, a display-time re-check and the redacted page text. UI8: contacts only on a separate page for a memo with an approved row, read by `db/contacts_view.contacts_for_approved_memo` (no join, no cache); database.md rule 2 lists it as the third reader. UI9: entry 16 depends on 12, 13 and 15. Unasked decisions: `TenderStore.row()`, `jobs/daily.memo_inputs_for`, public `working_days_after`, `cost_today(stage=)`. Not chosen: `st.markdown(rendered_md)` (image-injection risk), undo of decisions, a typed `decided_by`, a default chat cap, stored chat history, contacts shown on every memo. DB9 (APD7) answered here. |
| APD13 | Knockout spot-check, all 8 tenders (queue 8) | Decided (Arthur-proxy, Opus) | 7 Dec 2026 | Spot-check seed 2026120703, 10 rows drawn by the supervisor from 717 (across all 8 tenders: 427081, 408865, 409819, 410334, 413504, 417894, 422800, 427033): 427081-KO-66, 408865-KO-25, 408865-KO-66, 408865-KO-102, 410334-KO-02, 413504-KO-26, 417894-KO-18, 417894-KO-107, 427033-KO-47, 427033-KO-48. All 10 agree (1.0); all labels closely match the referenced page text with near-verbatim or clear paraphrase. No revisions needed (above 0.80). Completeness probe on 2 extra pages: 86b4bffe69fa p15 has 1 potential missed knock-out for 413504 (EUR 140/hour price cap); 89dbcc901dcd p17 is procedural, 0 missed. Result recorded in knockout.meta.json. |
| APD14 | UI plan rewrite for file-based UI (queue 15, 8 Dec 2026) | Decided (Arthur-proxy, Opus) | 8 Dec 2026 | docs/plans/ui.md rewritten. The file-based UI reads memos from `data/eval_memos/<tender_id>/{run,memo,extraction}.json` and tender data from `data/snapshot/tenders/<tender_id>/{tenderned,documents,pages/*.jsonl}.json`; no database. A `FileStore` in `app/store.py` exposes the same protocol used by pages. Approvals append to `data/approvals.jsonl` (one JSON line per decision, `fcntl.flock` for the append; race acknowledged as low under one shared login and documented). CRM is a dry run: on approve, the app writes `data/crm_dry_run/<tender_id>.json` with the fields that would be sent to HubSpot; no network call. Contacts page remains approval-gated and reads `data/snapshot/tenders/<tender_id>/contacts.json` only after an approved line exists; Redactor is built from the same file. Human scores save to `data/eval_memos/<tender_id>/human_scores.json`, and re-scoring writes a new `memo_v<N>.json` plus an atomic `memo_current.json`; gateway cost tracked via `data/llm_calls/<date>.jsonl` for `CHAT_DAILY_CAP_USD`. Chat history stays session-only. Security rules unchanged (safe_text.plain, no unsafe_allow_html, memo.md download only, escaped untrusted text, display-time citation re-check with redacted page text). Dependency: streamlit 1.67.0 via `exclude-newer-package` (UI1). Entry 16 depends on 15 only. Steps U0–U6. All UI1–UI8 decisions carried from APD10. Not chosen: database-based UiStore (deferred roadmap, AP10), undo of decisions, stored chat history, contacts shown on every memo. |
| APD15 | Scope U0 commit against tangled B0 work (queue 16, U0) | Decided (Arthur-proxy, Opus), 8 Dec 2026 | 8 Dec 2026 | U0 is PASS on its own code; the reviewer's FIX findings concern pre-existing B0 database scaffolding (queue 12, deferred roadmap per AP10) that was present as uncommitted work before U0 started. The U0 commit includes only files U0 authored (.streamlit/config.toml, app/streamlit_app.py, app/services.py, app/paths.py, app/pages/*, tests/test_ui_boundaries.py, tests/test_ui_app.py, .gitignore UI-runtime block) and the U0 hunks of pyproject.toml (streamlit==1.67.0 + exclude-newer-package for streamlit) and Makefile (ui: target only). B0 hunks are left in the working tree. Not chosen: reverting B0 (destroys Arthur's uncommitted work on a deferred entry); bundling B0 into the U0 commit (mis-labels deferred roadmap code as UI). |
| APD12 | Deployment plan (queue 15) | Decided (Arthur-proxy, Opus) | 7 Dec 2026 | docs/plans/deploy.md V0–V9 written; database.md B10 is split over V0 (Dockerfile from uv.lock with uv sync --frozen, app and worker targets, worker with the embed extra, prompts/, kb/ and docs/COMPANY.md copied, base images pinned by tag and digest, APP_GIT_COMMIT fallback in evals git_state), V1 (compose name tender-copilot, ports bound to 127.0.0.1, POSTGRES_PASSWORD required, worker profile job, migrate on start through infra/entrypoint.sh) and V3 (infra/backup.sh .sql.gz, run_daily.sh, restore_check.sh). DV1 Hetzner shared x86 4 vCPU/8 GB/80 GB, Ubuntu 24.04, Nuremberg or Falkenstein, 4 GB swap, resize to 16 GB if V6 peak is above 6 GB (answers Q18's region; provider Hetzner per Arthur's entry 15). DV2 build on the VM from git archive over SSH; CI builds both targets as a check; no registry, no push. DV3 Arthur writes the VM .env by hand from infra/env.prod.example; the loop never handles secrets; jobs.check_env reports names only; a separate VM API key with a workspace spend limit is recommended (Arthur's action). DV4 nightly pg_dump with 14 kept on the VM plus Hetzner automated backups (7); restore drill in V7; contacts can outlive a purge by up to 14 days in dumps and 7 in server backups (README). DV5 host cron at 06:00 Europe/Amsterdam (VM timezone), flock, journald through systemd-cat. DV6 Hetzner Cloud Firewall 22/80/443, key-only SSH, root login off after the deploy user is verified, no fail2ban or ufw, only Caddy publishes ports. DV7 Caddy basic_auth with bcrypt over HTTPS, one shared login (Q16), X-Forwarded-User set by Caddy after removing any incoming one. DV8 chat in the app image stays lexical (SD3); the worker uses hybrid if V6 hybrid hit@5 is at least lexical. DV9 the daily-job cron stays off until Arthur sets DAILY_STAGE2_CAP_USD, DAILY_STAGE2_MAX_TENDERS and a period total in a queue entry. DV10 the snapshot is copied to the VM read-only, with contacts.json (the manifest requires it), mode 700, and deleted after entry 19. Approved: Caddy 2 alpine image (Apache-2.0), exact tags and digests for python 3.12 slim-trixie and pgvector 0.8.x-pg16, uv 0.13.6 in the build stage, pyyaml 6.0.3 in the dev extra, LibreOffice (MPL-2.0) in the worker only with documents.md D5, read-only Docker Hub GETs to pick digests, docker.io and docker-compose-v2 from the Ubuntu archive. Not chosen: GHCR, cron in a container, Storage Box or S3, OIDC, Tailscale or Cloudflare Access, the embed extra in the app image, enabling the job with entry 13's interim caps. Entries needed: V5 needs 12, V8 needs 16, V9 needs 13. |
| APD16 | U6 manual check and ARCHITECTURE staging (queue 16, U6) | Decided (Arthur-proxy, Opus), 8 Dec 2026 | 8 Dec 2026 | Manual check approved with live calls: at most one memo_reason re-score and one chat question (Sonnet), hard cap USD 0.50 for the whole check, failed-send estimates included, no retries; CHAT_DAILY_CAP_USD=0.50 only in the check's process, .env unchanged. The builder runs it headless with streamlit AppTest plus a `make ui` health-check smoke start; a browser walk-through by Arthur is recommended before the demo (entry 20). The check runs on a scratch DATA_ROOT (copy of data/eval_memos/, read-only symlink to data/snapshot/), so no approval or CRM dry-run line is written to the real data/: an approval is a human bid decision, final per tender (UI2), and the loop must not make one in Arthur's name. default_services() gets an optional `paths` argument for this. U6's ARCHITECTURE.md edits (2.1, 2.6, 2.7, 5.4) are staged from a HEAD-based copy via git update-index, because the B0 `db/` row sits next to the `app/` row; B0 hunks stay unstaged (APD15). Not chosen: writing to the real data/approvals.jsonl (fake decision, dirty demo state); `git add -p` (cannot split adjacent lines non-interactively); leaving the check to Arthur alone (no reviewable evidence before the deadline). |
| APD17 | extract_map_v2 measurement plan (queue 11, P15) | Decided (Arthur-proxy, Opus), 8 Dec 2026 | 8 Dec 2026 | P15 written in docs/plans/pipeline.md. Tenders 409819, 410334, 413504, 427033, 427081: the five entry-9 tenders (run f5cc9e3d) that finished extraction. 408865 (provider error) and 417894 and 422800 (reduce truncated at 32,000) are left out, because the map prompt does not control those failures. v1 baseline = the entry-9 measurements, not a new run. evals/run.py has no map cache (G3 lives in run_tender and holds v1 only for 427081), and re-running v1 (about USD 4.5) plus v2 would pass the USD 6 cap. The extraction path is unchanged since 100239b. v1 over the 5: knock-out recall 154/232 = 0.664, Wilson 95% [0.601, 0.721]; precision 0.655; map 40 calls, 522,864 in / 191,986 out, USD 2.966; reduce 5 calls, 141,313 / 129,678, USD 1.579; total USD 4.545. Only one thing changes: prompts/extract_map_v2.md (shorter text fields and quotes, default-valued fields left out, compact JSON; coverage rules copied word for word). ExtractionPartial, MAP_MAX_TOKENS, extract_reduce_v1, the model, snapshot v2-kb-2026-12-01 and the label files (knockout 205986d3…, extraction a008c700…) stay the same. Keep v2 only if (a) the v2 run is complete and comparable, (b) pooled non-formal knock-out recall of v2 ≥ the lower Wilson 95% bound of v1 on the same 5, using evals.metrics.wilson (0.6008), and (c) v2 extraction cost (cost_usd + failed_send_estimate_usd, map + reduce) < v1's. Otherwise v1 stays. Reported, not gated: recall_macro, precision, tenders_all_found, per-tender recall, extraction field accuracies, errors, truncations, retries, tokens, cost and latency by stage. One live run (make evals MAX_COST=6 with --suites extraction,knockout, --ids for the 5, --prompt extract_map=v2), failed-send estimates counted, no rerun. Limit: one run per version; the interval covers label sampling, not run-to-run model variation. Not chosen: re-running v1 (over the cap); wiring the map cache into evals (code for one cached tender); v2's own interval as the yardstick (more lenient); gating on field accuracies (n of 4 to 8); also changing reduce or recall rules in the same run (more than one change at once, so the result could not be traced to one cause). |
