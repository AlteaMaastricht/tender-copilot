# SuitBid

SuitBid is an agent that screens Dutch and English public tenders for an invented Dutch consultancy, Datalink B.V. (fictional: every name, figure and reference in `docs/COMPANY.md` is made up). It reads tender documents, checks the requirements against the company's evidence, and writes a bid/no-bid memo with verified citations. A human approves or rejects the memo. Nothing reaches a CRM without that approval.

This is a portfolio project. It works end to end on a frozen snapshot of 20 tenders, and it does not pass its own quality gate yet (see "Measured results"). Read "Limits" before drawing conclusions from any number here.

## What it does

1. **Hard filter** (`pipeline/filter.py`): country, CPV, deadline, value and notice type are checked in Python on eForms and TenderNed fields. No model call.
2. **Screening** (`pipeline/screen.py`): one cheap-model call per tender (Haiku) on the redacted notice and the company profile. Output is `shortlist`, `unsure` or `reject`.
3. **Extraction** (`pipeline/extract.py`): the key documents are read in full in windows (map), then merged (reduce) into typed knock-out criteria, award criteria, lots, dates and contract risks.
4. **Matching** (`pipeline/match.py`, `agent/loop.py`): each knock-out criterion is tagged as evidence, commitment or formal. Commitments are settled without a model call. Evidence criteria are matched against the company knowledge base (`kb/`) by a hand-written agent loop with a step limit and a token budget.
5. **Memo** (`pipeline/memo*.py`): recommendation rules are Python; the model drafts text. Every citation is checked in code against the stored page text.
6. **Human step** (Streamlit UI, `app/`): inbox, memo view with a citation panel, human fit scores with re-scoring, per-tender chat, approve or reject, and a CRM dry run.

The agent loop is used only for matching and chat. Everything else is a fixed pipeline with typed outputs.

## Architecture

```mermaid
flowchart LR
    TED[TED notices] --> F[Hard filter<br/>Python, eForms fields]
    TN[TenderNed detail and documents] --> F
    F --> SC[Screening<br/>Haiku]
    SC --> TX[Document text<br/>PDF, DOCX, XLSX, per page]
    TX --> EX[Extraction<br/>map and reduce, Sonnet]
    EX --> M[Matching<br/>agent loop, Sonnet]
    KB[Company KB<br/>kb/] --> M
    TX --> S[Lexical search<br/>BM25]
    S --> M
    M --> MEMO[Memo<br/>rules in code, text by model]
    MEMO --> CV[Citation check<br/>in code]
    CV --> UI[Streamlit UI<br/>reads files]
    UI --> AP[Human approval<br/>data/approvals.jsonl]
    AP --> DR[CRM dry run<br/>data/crm_dry_run/]
    UI --> CH[Chat per tender]
    GW{{LLM gateway<br/>llm/client.py<br/>redact, validate, log}}
    SC -.-> GW
    EX -.-> GW
    M -.-> GW
    MEMO -.-> GW
    CH -.-> GW
    SNAP[(Frozen snapshot<br/>data/snapshot/)] --> EV[Evals<br/>evals/run.py]
```

Principles, in the order they matter (full text in `docs/ARCHITECTURE.md`):

- Code decides what code can decide. Models only make judgements that need reading.
- One gateway. Every model call goes through `llm/client.py`, which redacts, validates against a Pydantic schema (one retry) and logs cost. Provider SDKs are imported only in `llm/providers/`.
- Prompts are files (`prompts/*.md`, versioned). The prompt version is recorded on every memo.
- Citations are verified in code. A quote must match the stored page text.
- The model has no write tools. Tender text is untrusted data. The CRM write is application code and runs only after an approved record exists.

The target design uses Postgres with pgvector, a daily job and HubSpot. Those parts are not built in this version; see "Limits" and "Roadmap". What runs today reads and writes files.

## How to run

Requirements: Python 3.12 and [uv](https://docs.astral.sh/uv/).

```
make install     # create .venv from uv.lock
make test        # pytest
make lint        # ruff check and format --check
```

Keys go in `.env` (git-ignored; copy `.env.example`). The app key is `APP_ANTHROPIC_API_KEY`. Tests never need a key and never touch the network.

**Streamlit UI**

```
make ui          # streamlit run app/streamlit_app.py, on 127.0.0.1:8501
```

The UI reads memos and runs from `data/eval_memos/<tender_id>/` and tender data from `data/snapshot/`. It needs no database. Pages: inbox, memo, chat, contacts.

- Chat is off unless `CHAT_DAILY_CAP_USD` is set (a daily USD cap, no default). `CHAT_MODEL` defaults to `claude-sonnet-5-5`.
- `UI_USER` names the person who decides; without it the UI uses `local`, or the `X-Forwarded-User` header behind a proxy.
- Approve or reject appends one line to `data/approvals.jsonl`. Approving a memo whose recommendation is not `no_bid` (so `bid`, `bid_conditional` or `needs_review`) also writes `data/crm_dry_run/<tender_id>.json`. Both are git-ignored.
- `data/snapshot/` and `data/eval_memos/` are git-ignored, so a fresh clone has neither the snapshot nor any memo. The snapshot holds downloaded tender documents (and contact data) and is not published. Without it the UI shows an empty inbox and the evals cannot be re-run; the committed `evals/results/` files are the record of the runs.

**One tender**

```
.venv/bin/python scripts/run_tender.py --id 427081 --kb kb --max-cost-usd 3
```

It refuses to run without a cost cap. An unchanged extraction is reused from `data/eval_memos/<id>/`.

**Evals**

```
make evals                  # dry run: counts calls and estimates cost, no model call
make evals MAX_COST=25      # live run on the frozen snapshot, stops at the cap
```

Details of every metric and label format: `docs/EVALS.md`. `make up` and `make ingest` belong to the deferred database and daily job; `make ingest` is a stub today.

## Measured results

All numbers come from the first full eval run (8 Dec 2026): run `f5cc9e3d`, file `evals/results/2026-12-07_100239b.json`, snapshot `v2-kb-2026-12-01`, Haiku for screening, Sonnet for stage 2, search lexical-only. Intervals are 95% Wilson. The sample is small (20 tenders, 8 of them with knock-out labels), so the intervals are wide.

| Suite | n | Result |
|---|---|---|
| Retrieval (lexical) | 30 questions | hit@5 0.733 [0.556, 0.858], MRR@10 0.645. Dutch 0.850 [0.640, 0.948], English 0.500 [0.237, 0.763] |
| Screening | 20 tenders (19 passed the filter) | recall 1.00 [0.342, 1.0] (2 of 2 relevant found), precision 0.25 [0.071, 0.591] (6 false positives), F2 0.625 |
| Extraction (dates, lots, value) | 8 tenders | score 0.556. deadline date 0.500, lot count 0.625, estimated value 0.667; 3 extraction errors |
| Knock-out requirements | 8 tenders, 545 items | recall **0.283** [0.246, 0.322], precision 0.655 [0.592, 0.713], recall on formal items 0.438, macro recall 0.401; no tender had all its knock-outs found |
| Memo citations | 465 citations, 5 memos | 0.996 [0.984, 0.999] verified against page text. 3 memo errors. No memo quality rubric was run |

**The quality gate failed.** The gate (decision E1) asks for knock-out recall of at least 0.90 as a production ship bar. The measured recall is 0.283. The run is flagged `not_recommended`, and every run stays flagged until recall improves. Screening is tuned for recall (it found both relevant tenders) at the price of precision. The low figure has two causes. Three of the 8 labelled tenders (408865: provider error; 417894 and 422800: reduce output truncated at 32,000 tokens; 313 of the 545 labels) produced no extraction, and their labels count as not found. On the 5 tenders that finished, recall is 154/232 = 0.664 [0.601, 0.721], which is still well below 0.90 (macro recall 0.401 = 0.641 x 5/8). So the extraction step both fails outright on some large tenders and misses about a third of the labelled criteria on the others.

**Cost** (same run, USD 11.31 in total): extraction map 5.00, extraction reduce 2.41, matching 2.90, memo 0.99, screening 0.014. That is USD 2.26 per memo produced (the USD 11.29 spent on extraction, matching and memo, which excludes screening, divided by the 5 memos that finished, so it includes the work of tenders that failed) and USD 0.072 per 100 tenders screened. 182 model calls: 178 ok, 1 provider error, 3 truncated, 5 validation retries.

**Matching redesign.** The first live run on tender 427081 (90 knock-out criteria) ran one agent loop per criterion. It spent USD 2.25 on 102 matching calls and stopped at its cost cap before finishing. The dry-run estimate for that design with the real 70 matchable criteria was USD 4.88 expected (USD 12.57 upper). After criteria were tagged as evidence, commitment or formal, commitments were settled without a model call, and evidence criteria were matched in batches of 5, the estimate for the same tender was USD 0.36 expected (USD 1.25 upper). The first full run of the new design cost USD 0.356 (2 matching loops, 4 calls, plus 2 memo calls); the memo v2 rerun cost USD 0.382. Note that 4.88 and 0.36 are both dry-run estimates, and only the second was confirmed by a live run. The 0.36 figure is the estimate after its constants were refitted to the L7 actual (USD 0.356) in step M3; the first estimate for the new design, before that refit, was USD 0.30. Sources: `docs/BUILD_LOG.md`, "Entry 3 step M1" and "live run L7".

**extract_map_v2 (prompt experiment): inconclusive.** A shorter extraction prompt was measured against the entry-9 baseline on 5 tenders (v1: knock-out recall 154/232 = 0.664 [0.601, 0.721], extraction cost USD 4.54). The live run stopped when the Anthropic credit balance ran out, after USD 3.92. Two tenders finished, two errored, one was never reached, and knock-out recall of v2 was not measured. Per the rule written before the run, any failure means v1 stays and no conclusion is drawn. The v2 file stays in `prompts/` as a candidate. Records: `docs/DECISIONS.md` (APD17, APD17-result) and `evals/results/comparisons/2026-12-08_extract_map_v2.json`.

## Limits

- **Manual snapshot.** The 20 tenders were picked and downloaded by hand and frozen (`data/snapshot/`, 20 tenders, 499 files in the manifest). There is no automated daily ingest. The tender set is small and not a random sample.
- **Lexical-only search.** The BGE-M3 embedding path is built and pinned, but torch has no wheel for the development machine (macOS 12, Intel), so all measured runs use BM25 only. Hybrid search is not measured.
- **Silver labels.** The eval labels were drafted by a model (the labeler agent, Opus for knock-outs, key dates and retrieval, Sonnet for screening), from tender documents only, and spot-checked by a second model (the decider). They were not labelled by a human. Spot-check agreement, 10 rows per file (8 for key dates, one per tender): screening 10/10 (1.0), key dates 8/8 (1.0), knock-outs 10/10 (1.0), retrieval 9/10 (0.9). A completeness probe on 2 extra pages of the knock-out file found 1 possibly missed requirement. The first screening checker saw 5 labels before judging; a second checker re-judged those blind and agreed. These samples are small and the checker is also a model, so the rates support "plausible", not "correct". The labelled set is smaller than the original design (20 relevance tenders instead of 60, 8 knock-out tenders instead of 15).
- **Arthur-proxy decisions.** Many design decisions were taken by a `decider` agent acting as the project owner's proxy, within hard stops (new credentials, budget, privacy rules, GPL/AGPL, pushing). They are recorded as "Decided (Arthur-proxy, Opus)" in `docs/DECISIONS.md`. The owner has confirmed some and not reviewed all of them.
- **KB fitted for 3 items of tender 427081.** The compliance-document facts in the company KB (Gedragsverklaring, tax statement, trade register extract) were chosen after reading 427081 output. Those three requirements are excluded from match scoring and stated as such in the eval report (`kb_fitted`). The KB is otherwise written from `docs/COMPANY.md` only.
- **Redaction is best effort.** See the GDPR section.
- **The UI reads files, not a database.** There is no Postgres, no user table and no daily job in this version. Approvals are an append-only file. The Postgres plan exists (`docs/plans/database.md`); an early part is uncommitted work in progress and is not part of this version.
- **The CRM write is a dry run.** Approving a memo writes the JSON that would be sent to HubSpot. No HubSpot call exists in the running code.
- **UI check was headless.** The manual check of the UI ran as a scripted Streamlit test on a scratch copy of the data, plus a health-check start of `make ui`. A walk-through in a browser by the owner is still pending.
- **Data not in the repository.** The frozen snapshot and the memos are local, git-ignored data. On the development machine only tender 427081 has a full memo from `scripts/run_tender.py` (plus the eval run's 5 memos in its case file), so the UI demo is one tender.
- **Cause of errors.** The 3 extraction errors and 3 memo errors in the first run have no recorded root cause beyond provider errors and output truncation (reduce truncated at 32,000 tokens for two tenders). The three failed extractions are what pulls knock-out recall down to 0.283 (see "Measured results"); on the tenders that finished it is 0.664.
- **Single runs.** Each measurement is one run. Wilson intervals cover label sampling, not run-to-run variation of the model.
- **Dependency licence.** See "PyMuPDF licence".

## PyMuPDF licence

PDF text is extracted with PyMuPDF (`pymupdf==1.28.2`, `ingest/extract_text.py`). PyMuPDF is dual-licensed: AGPL-3.0 or a commercial licence from Artifex. This repository is MIT-licensed and uses it under the AGPL option. Anyone who deploys this code as a network service, or distributes it, must either comply with the AGPL for the combined work or buy the commercial licence. A client deployment should replace it with a permissively licensed library such as pypdfium2 or pypdf (decision DD1, `docs/DECISIONS.md`). Only `ingest/extract_text.py` and two scripts import it. This note is an engineering summary, not legal advice.

## GDPR

This is a technical description of what the code does, not a legal assessment.

- **Personal data.** Tender notices name contact persons (name, email, phone, role). Users' decisions record a user name, and the gateway log records calls.
- **Lawful basis and purpose.** The design assumes legitimate interest (a bidder reading public procurement notices to prepare a bid). Contact data is kept only so the bid team can reach the buyer after it has decided to bid.
- **Minimisation.** Contact data is kept apart from tender text. It is never joined into model input and never returned by a tool. In the UI, the contacts page shows a tender's contacts only when `data/approvals.jsonl` holds an approved line for it. The contacts page reads the snapshot `contacts.json`, which holds names only today.
- **Redaction before every model call.** The gateway replaces email addresses, phone numbers and the contact names it knows with `[EMAIL]`, `[PHONE]` and `[NAME]` in the system prompt, data, user turns and tool results. Citation checks apply the same redaction to the stored page text before comparing. If the contact file cannot be read, the UI fails closed (memo page text hidden, chat refused).
- **Redaction limits.** Redaction is best effort (accepted by the gateway design, proposed in Q15 and not yet confirmed by Arthur). It does not catch names that are not in the notice's contact list, a bare surname without a title, misspelt or OCR-damaged names, obfuscated emails, unusual phone formats, or other personal data such as postal addresses. A ten-digit number starting with 0 can be replaced as a phone number by mistake. No named-entity step exists.
- **Payload logging is off by default.** The gateway logs cost, tokens, status and prompt version for every call (in `data/llm_calls.jsonl`, and `data/llm_calls/<date>.jsonl` for the UI; both git-ignored), but not the request or response text. Redacted payloads are stored only if `LLM_PAYLOAD_DIR` is set.
- **Retention.** Decided: stored payloads are deleted after 30 days (`PayloadStore.purge` in `llm/log.py`). Not yet in place: that purge is not scheduled by any job, and the retention rules for contacts and documents (closing date plus 183 days, or publication date plus 365 days without one; kept for approved or snapshot tenders) belong to the database and daily job, which are deferred. The frozen snapshot is kept as the eval set.
- **Providers.** Redacted text is sent to the model provider (Anthropic in the measured runs). No data-processing agreement or data-residency check is documented in this repository.
- **Secrets.** Keys come from the environment or `.env`, which is git-ignored, and are never logged.

## EU AI Act

This is the owner's reading as a project description, not legal advice. The current text and application dates should be verified, since the Digital Omnibus proposals changed them.

- **Risk class.** The system supports a company's internal bid/no-bid decision about public tenders. It does not decide anything about natural persons and does not appear to fall in an Annex III high-risk category. The design treats it as limited or minimal risk. This is a self-assessment and has not been checked by a lawyer.
- **Human oversight.** A model never decides. The recommendation (`bid`, `bid_conditional`, `no_bid`, `needs_review`) comes from rules in code plus the model's reading, and a person must approve or reject each memo in the UI. The decision is recorded with the user name, time and the hash of the exact memo version seen. Once a tender is approved, no further decision is possible on it. No CRM write, dry run included, happens without an approved record.
- **Transparency.** Memos show a source tag for each claim, and the prompt version is logged on every model call. Every citation is verified against the stored page text, and the UI shows the verification state and the quoted page. Unverified chat answers are marked as not verified. Unclear and unmatched requirements are reported as such rather than guessed. The eval results above, including the failed gate, are published in this repository.
- **AI literacy (Art. 4).** Staff who use the tool should understand its limits: it missed about a third of the labelled knock-out criteria on the tenders that finished (recall 0.664) and failed outright on three of eight (overall recall 0.283), so a memo is a starting point and not a replacement for reading the tender documents. A transparency notice in the UI that says this is not built yet.

## How it was built

The code was written by AI agents under a closed loop that the owner defined and supervised (`.claude/commands/build.md`, `.claude/agents/`):

- A **supervisor** (`/build`) works through `docs/BUILD_QUEUE.md`, one entry at a time, within a USD budget and a list of approvals.
- A **builder** (Sonnet) builds exactly one plan step from `docs/plans/`, with tests on saved fixtures and no network.
- A **reviewer** (read-only) checks the uncommitted change against the plan and the rules in `CLAUDE.md`, and runs lint and tests itself. Up to two fix rounds per step.
- A **decider** (Opus, read-only) acts as the owner's proxy for open decisions, dependency approvals and spot-checks, within hard stops. Its decisions are written to `docs/DECISIONS.md` as "Decided (Arthur-proxy, Opus)".
- A **labeler** drafts silver eval labels from the tender documents only; it never sees pipeline output, and the decider spot-checks the labels without seeing the labeler's reasoning or any pipeline output.
- The supervisor commits a step only after a reviewer PASS and never pushes. Every step is logged in `docs/BUILD_LOG.md`.

The agent loop, eval design and architecture decisions are meant to be defended by the owner; the Arthur-proxy convention is the main reason to read `docs/DECISIONS.md` critically.

## Roadmap

Deferred on 7 Dec 2026 to meet the 11 Dec deadline (decision AP10). Not built or not run:

- **Entry 11, re-measure extract_map_v2:** the live run was inconclusive when the credit ran out; a new measurement needs credit, a new queue entry and a decision.
- **Entry 12, database:** Postgres 16 with pgvector, migrations, stores and retention (`docs/plans/database.md`). The first step is uncommitted work in progress.
- **Entry 13, daily job, indexing and automated fetcher:** scheduled ingest from TED and TenderNed, document download with cancellation handling, and `make ingest`.
- **Entry 14, model comparison:** stage 2 on Sonnet against Mistral on the same 10 tenders (needs a Mistral key).
- **Entry 17, HubSpot:** a real CRM client, one approved memo creating one deal, idempotent (`docs/plans/crm.md`; needs a token).
- **Entry 18, deployment and hybrid search:** one EU VM, Docker image, Caddy with basic auth, backups, and the BGE-M3 hybrid retrieval measured against lexical (`docs/plans/deploy.md`).

Also open: improving knock-out recall toward the 0.90 gate, a human label review, and a browser walk-through of the UI.

## Repository map

`ingest/` TED, TenderNed and document parsing. `rag/` chunking and lexical search. `llm/` gateway, redaction, prices, providers. `pipeline/` filter, screening, extraction, matching, memo. `agent/` the hand-written loop and tools. `app/` Streamlit UI and its file store. `kb/` company knowledge base. `prompts/` versioned prompts. `evals/` runner, metrics, datasets, results. `scripts/` one-off and network scripts. `docs/` plan, architecture, decisions, evals, build log.

Licence: MIT (`LICENSE`), with the PyMuPDF note above.
