# Build queue

The `/build` supervisor runs these entries in order (status `todo` → `running` → `done`). Arthur edits this file to add, reorder or approve runs. An entry marked `STOP` halts the loop for Arthur.

Budget reset: 25 Nov 2026 (USD 5 per run, USD 15 total).
Spend under that reset, failed-send estimates included (Arthur, 27 Nov 2026: estimates count toward the cap): USD 11.15 of 15.
Budget reset: 27 Nov 2026 (USD 5 per run unless the entry states more, as in 9, 11 and 14; USD 60 total of API credit, spend since 27 Nov counts; failed-send estimates count). Raised from USD 30 by Arthur, 30 Nov 2026 (AP8).
Spend under that reset, failed-send estimates included (updated by the supervisor after every live run): USD 15.75 of 60 (L8 USD 0.381525; entry 9 eval run USD 11.307733; entry 16 U6 manual check USD 0.141662; entry 11 P15b run USD 3.924690, stopped on credit balance).

## 1. P0: shared pipeline inputs — done (a87ea51)
Plan: docs/plans/pipeline.md, steps P0.
Approvals: no dependencies, no network.
Record in DECISIONS.md as "Pipeline decisions (25 Nov 2026)" (Arthur's answers):
- PD1, PD3, PD4, PD5, PD7-PD15 as recommended in section 2; the five decisions taken without asking are accepted.
- PD2 changed: no empty extraction over the limit. Read key documents in priority order (guideline, then requirements, then Q&A newest first, then other key types) until 400,000 characters; skip the rest, warning token_budget_reached with the skipped document IDs, confidence low, skipped documents listed in the memo limitations.
- PD6 changed: kb/ with TOML front matter as recommended; the builder drafts the KB files from docs/COMPANY.md only, each marked draft = true, for Arthur's review.
- S0 made one Hugging Face metadata call beyond the approved download, to read the commit hash for the pin; accepted after the fact.

## 2. S1-S5: search, lexical-only for now — done (c822d75, 53ca387, f6e34a3, ab44f47, e26a59d)
Plan: docs/plans/search.md, steps S1-S5.
Approvals:
- S1 imports DocView, DocsView and is_readable from pipeline/inputs.py (no local copies) and fixes the four reviewer findings: MAX_CHARS carry-over, dropped blank lines (chunks stay exact page text), a page-split property test that catches it, long sheet rows split under 2,000 characters.
- SD2 amendment (record in DECISIONS.md): torch 2.14.1 has no wheel for this Intel Mac on macOS 12, so v1 search runs lexical-only. The SD1 ranker runs with BM25 alone when no embedder is available and reports mode = lexical in results and in the retrieval eval. The BGE-M3 path stays built and pinned; its model test is skipped here with a reason. No new versions, no Docker, no downloads.
- S4 builds the snapshot index lexical-only from snapshot v1-manual-2026-11-25; the embedding index is added later on Linux (open item in BUILD_LOG.md).
- Report a sample search_tender_docs result for 410334.
- S1 rule 1 amended: a line matching the heading pattern is never a running line (add a test with "Artikel 1/2/3" at the top of consecutive pages).
- Fix the sheet-header 400-character cut (the rest of the header goes into the first block as rows) and tighten the page-split property test to check each page's part strictly.
- S5: build only SnapshotToolBackend with get_tender, search_tender_docs and read_document_pages; the match, chat and memo eval targets stay not_built.
- The uncommitted DECISIONS.md edits go in with the S1 commit.

## 3. P1-P12: pipeline and the first live memo — done (1eef615, 024bff4, 8dd0d69, b8d63f0, dbc7686, 6ade8b8, f7ffb04, 660cbb9, 04827c2, 9f3ad0f, 3fae79e, 06654fc, 4c4553a, e43d6ac, e6e8c40, 6b00af6, c3fc159, bc539ad, 1e94871, 755d7b8, fdc0a4a, ef5a477, 670b718, d5911df; first live memo: 427081, L7)
Plan: docs/plans/pipeline.md, steps P1-P12.
Approvals:
- Extra, not in the plan: build docs/plans/database.md B7 (pipeline/memo_render.py, Markdown in the MEMO_TEMPLATE.md layout) if it has no database dependency; add scripts/run_tender.py (one tender from the snapshot: screening, extraction, matching, memo; writes Memo JSON and rendered Markdown to data/eval_memos/<id>/; prints cost by stage from llm_calls; refuses to run without --max-cost-usd); the make evals dry run prints the snapshot version, tender count and each skipped suite with its reason.
- Before P3: measure key-document characters per tender over the snapshot (no model calls) and report the 20 numbers.
- Builds and tests: fakes only, no live model calls.
- After P12 is committed: one live run of scripts/run_tender.py --id 410334 --max-cost-usd 3. Model calls through the gateway only; no other network calls.
- After P5, P6, P9 and P11: finish the S5 eval targets (match, chat and memo in evals/targets.py, docs/plans/search.md S5).
- Report: key-document characters per tender, the KB draft files, live cost by stage, recommendation and confidence for 410334, the path of the rendered memo.
- Added 26 Nov 2026 after the stopped 410334 run (recorded in DECISIONS.md, "Gateway, filter and live-run decisions"): G1 gateway streaming above 4,000 max_tokens, no timeout retry, timed-out or failed sends counted against the cap at worst case; G2 extraction_reduce max_tokens 8,000; SD9 (a) value_inconsistent; SD9 (b) forced runs marked. Live runs replace the 410334 run, cap USD 3 in total: L1.1 filter and screening on all 20 snapshot tenders; L1.2 run_tender.py on the fewest-pages tender that passes (or is unknown) and screens relevant or unsure, --kb kb --max-cost-usd 2.5, no force flags. Commit the SD9 and build-log doc changes with the gateway step.
- Added 26 Nov 2026 after L1.2 stopped (reduce truncated at 8,000; recorded in DECISIONS.md, "Gateway, filter and live-run decisions"): G2 amended to 32,000 with dry-run assumptions for map and reduce set to the measured 427081 values; G3 map cache in run_tender (data/eval_memos/<id>/map/, keyed by prompt version, model and window-text hash); G1a answers: 429/5xx that bill nothing booked at zero, evals/run.py uses the run_tender budget check before every call, ARCHITECTURE line 84 daily cap counts cost_usd plus failed_send_estimate_usd. Then L2: one live run of run_tender.py --id 427081 --kb kb --max-cost-usd 2.1, no force flags. Commit the build-log changes with the first step.
- Added 27 Nov 2026 after L2 stopped (map stream ReadTimeout at 60 s idle): G1 amended, STREAM_IDLE_TIMEOUT_SECONDS = 300; then one live run of run_tender.py --id 427081 --kb kb --max-cost-usd 1.8 --overwrite, no force flags. Commit the build-log changes with the first step.
- Added 27 Nov 2026 after L3 stopped at the cost cap during matching: run_tender reuses a saved extraction.json when the map inputs, reduce prompt version, model and schema are unchanged (keyed like the map cache; tests with fakes). Per-run budget for the next live run raised to USD 6 (this run only; the USD 5 per-run limit applies again afterwards). Then one live run of run_tender.py --id 427081 --kb kb --max-cost-usd 5.5 --overwrite, no force flags. Commit the build-log changes with the first step.
- Added 27 Nov 2026 after L4 stopped (Anthropic credit exhausted): account errors (HTTP 400 credit balance, 401, 403) raise a fatal error that stops run_tender, screen_snapshot and evals at once; any failed send with an HTTP error reply before output is booked at zero (G1a (a) widened). Credit topped up. Then one live run of run_tender.py --id 427081 --kb kb --max-cost-usd 3 --overwrite, no force flags. Commit the build-log changes with the first step.
- Added 27 Nov 2026 after L5 stopped (credit not yet on the key's workspace): credit confirmed on the APP_ANTHROPIC_API_KEY workspace; one more live run of run_tender.py --id 427081 --kb kb --max-cost-usd 3 --overwrite, no force flags.
- Added 27 Nov 2026 after L6 stopped at the cost cap during matching (90 knock-outs): matching design item from BUILD_LOG — tag knock-outs as evidence or commitment in extraction, settle commitments without a model call, batch evidence knock-outs in matching, and make the dry-run estimate use the real knock-out count (tests with fakes; measure the 427081 estimate before and after). Then one live run of run_tender.py --id 427081 --kb kb --max-cost-usd 3 (no --overwrite, so the saved extraction is reused), no force flags. Commit the build-log and queue changes with the first step.

## 4. STOP — Arthur reviews — done (27 Nov 2026; the 427081 memo replaced the 410334 memo; review continues in entry 6)
Review the 410334 memo, the KB drafts in kb/, and every "Decided (decider)" entry in DECISIONS.md. Write the first labels in evals/datasets/. Then add the next runs (first eval run, database, daily job, fetcher, UI, CRM, deployment) below and raise the budget if needed.

## 5. M2-M4: memo v2, cost constants, batch reason fix — done (bacf750, 00b5d7f, 60ce733; memo_v2 run: 427081, L8)
Plan: docs/plans/pipeline.md, steps M2-M4 (added 27 Nov 2026 from this entry).
Approvals (Arthur, 27 Nov 2026, approved as drafted in docs/REVIEW_ENTRY4.md section 5):
- M2 memo_v2: new prompts/memo_v2.md and memo_reason_v2.md (v1 kept). Commitments get their own memo section, worded "check you can deliver this", not as formal steps. Commitments alone do not force needs_review. Update memo_render, the PROMPT spec, ARCHITECTURE and tests (fakes only).
- M3 cost constants from the 427081 L7 run (ebdd9e4d): matching 2 loops, 4 calls (2 steps per loop); memo 2 calls, USD 0.236. Update evals/budget.py with the derivation in a comment.
- M4 batch reason fix: when the model answers "met" without evidence twice, only the items with that bad answer get no_evidence_found; the others keep their answers or get loop_failed. Tests with fakes.
- Builds and tests: fakes only, no live model calls.
- After M2-M4 are committed: one live run of scripts/run_tender.py --id 427081 --kb kb --max-cost-usd 1 --overwrite (extraction reused; matching and memo rerun, expected about USD 0.40), no force flags.
- Report: the new memo for 427081, estimate vs actual cost, and the M2 section as rendered.
- Commit the queue and docs/REVIEW_ENTRY4.md with the first step.

## 6a. KB check — done (af51086)
Added 30 Nov 2026 (Arthur-proxy setup).
- The reviewer checks every kb/ file against docs/COMPANY.md: facts match, quotes verbatim.
- The builder fixes the findings and adds kb/compliance-documents.md (Gedragsverklaring, belastingverklaring, KvK-uittreksel: what Datalink holds and lead times, consistent with COMPANY.md).
- The decider approves each file; the builder then sets draft = false.

## 6b. Silver knock-out labels for 427081 — done (1e5ef08, label step committed below)
- First, the decider settles how the `source = "silver-opus"` header and the agreement rate are stored (APD3: sidecar `<stem>.meta.json`). The builder updates EVALS.md sections 5-7, evals/labels.py and evals/run.py to match (tests with fixtures).
- The labeler drafts the 427081 knock-out labels into evals/datasets/knockout.jsonl and knockout.meta.json (no expected_status).
- Added 30 Nov 2026 (Arthur, AP7): the labeler writes its saved draft (data/eval_memos/_labels/427081_knockout_draft.jsonl) into evals/datasets/ as-is. The sidecar marks 427081-KO-20, -21 and -26 (Arthur's pipeline IDs KO-17, KO-18, KO-23) as excluded from match scoring with reason kb_fitted; the builder adds that field to the sidecar schema and the knockout eval, and the eval report states the exclusion. A fresh decider spot-checks without reading any pipeline output.
- The decider spot-checks 10 seeded random rows and 2 seeded pages (completeness, reported only) against the documents and reports the spot_check object with labels_sha256; the labeler copies it into knockout.meta.json. Below 80% agreement: the labeler revises once, then the decider re-checks.

## 6c. Review of decider entries — done (a6da88b)
- The decider reviews every "pending Arthur review" entry in DECISIONS.md and marks each confirmed or changed (Arthur-proxy, Opus). A changed entry that needs code gets a new queue entry.

## 6d. Architecture alignment and forced-run transparency — done (33d1615)
Plan: docs/plans/pipeline.md (no new step; doc and transparency fix only).
Approvals (Arthur-proxy, Opus, APD5, 30 Nov 2026):
- ARCHITECTURE.md 2.5 line 113: replace "If the key documents exceed the token budget, the tender is marked `needs_review` instead of being truncated silently." with the PD2/PD2a wording: priority-order cut at 400,000 characters; warning `token_budget_reached`; skipped document IDs listed in memo limitations; confidence low.
- scripts/run_tender.py and tests: when `--force-after-filter` or `--force-after-screening` is used, run.json records `forced: true` and the `filter_result`; the memo gets limitation `forced_filter_fail:<rule>:<reason>` so a forced diagnostic run cannot be misread as a passing filter. No other behaviour change.
- Tests with fakes only. No live run.

## 7. M5: KB snapshot — done (10664c7; snapshot v2-kb-2026-12-01)
Plan: docs/plans/pipeline.md, step M5 (added 27 Nov 2026 from this entry).
Approvals (Arthur, 27 Nov 2026):
- M5 scripts/freeze_snapshot.py --kb <dir>: copy a reviewed KB into a new frozen snapshot version (data/snapshot/kb/, manifest kb_version). Run it only after entry 6a has set draft = false on every kb/ file. Never edit evals/datasets/.

## 10. Cleanup of low findings — done (c367ec4)
Plan: docs/BUILD_LOG.md open items.
Approvals: one batch of the low findings across M4–M6, S1–S5, P1–P12, B7, M1–M4 that need no decision; add page_kind to ReviewedDocument (schema change approved) and pass it to render_markdown; update ARCHITECTURE.md 2.5 and 7 and the CLAUDE.md layout line for kb/; delete or replace docs/NEXT.md. No live calls.

## 8. Silver labels — done (63d3f3d, 8c76fff)
Approvals: the labeler drafts silver-opus labels from snapshot documents only: relevance (screening) for all 20 tenders, drafted on Sonnet; knock-outs and key dates for 8 tenders spread over CPV groups 72, 79 and 48 (including 427081), and 30 retrieval questions over those 8, on Opus. The decider spot-checks 10 random rows per file without reading pipeline output and records agreement; below 80 %, one revision. No model calls through the gateway.
Remaining (AP10): APD9a approved by Arthur, who ran the merge (evals/datasets/knockout.jsonl, 717 rows, sha256 205986d3…6198). The labeler updates knockout.meta.json (spot_check null, note as in APD9a); the decider spot-checks the whole file with seed 2026120703 and completeness over the 8 tenders; the labeler copies the result; commit.

## 9. First full eval run — done (5348339, E1 confirmed by decider)
Depends on: 8.
Approvals: `make evals MAX_COST=25` on the snapshot with KB (entry 7), all suites that have labels; Haiku stage 1, Sonnet stage 2; extraction cache reused where inputs match. Results file committed under evals/results/. Report per suite with Wilson intervals, cost per tender, and the min_knockout_recall gate (E1, 0.90). The decider confirms or changes E1 from this run. Reviewer on Opus.

## 15. UI plan (file-based, AP10) — done (90be616)
Approvals (AP10): the decider rewrites only docs/plans/ui.md for a UI without a database. It reads memos and runs from data/eval_memos/ and tender data from the snapshot (data/snapshot/), never Postgres. Approve/reject appends to data/approvals.jsonl (git-ignored). A CRM write is a dry run that records what would be sent to HubSpot (a git-ignored file under data/, named in the plan), and happens only for a memo with an approved record. Keep the rest of APD10 where it fits (escaped untrusted text, citation panel, session-only chat with a required cap, contacts only for an approved memo). docs/plans/crm.md and docs/plans/deploy.md stay as roadmap plans, unchanged. No code.

## 16. Streamlit UI (no database) — done (b98e5b6, 2ef533b, 234532a, 1d58e90, 922d111, e6607a9, ce34803; U6 manual check USD 0.14)
Depends on: 15.
Plan: docs/plans/ui.md (as rewritten in entry 15).
Approvals: dependency streamlit (newest at least 14 days old). Reads memos and runs from data/eval_memos/ and the snapshot; no database. Approve/reject writes to data/approvals.jsonl (git-ignored). The CRM write is a dry run that records what would be sent to HubSpot, and no CRM write (dry run included) happens without an approved record. No contact data in the UI except through the contacts view for an approved memo. Tests for the approval write path and the dry-run gate.

## 11. Measured improvement: extract_map_v2 — done (4ff8b95, 5d109ce; verdict inconclusive, run stopped on Anthropic credit balance, v1 stays, APD17-result)
Depends on: 9, 16.
Deadline (AP10): runs only if entries 9 and 16 are done before Thu 10 Dec 2026 12:00; otherwise the supervisor sets it to "deferred (roadmap, AP10)" and skips it.
Approvals: the decider writes the step into docs/plans/pipeline.md as P15 first. New prompt file prompts/extract_map_v2.md (v1 stays) with shorter outputs. Eval extraction on the same 5 tenders with v1 (cached) and v2, live, at most USD 6. Keep v2 only if extraction recall does not drop by more than its Wilson interval; record tokens, cost and recall before and after in DECISIONS.md.

## 19. README and write-up — done (d6f2c73)
Depends on: 9, 16.
Approvals: README with what it does, architecture diagram, how to run (including the Streamlit UI), measured results that exist (eval tables, cost per tender, the matching redesign 4.88 → 0.36 USD, extract_map_v2 if entry 11 ran), limits stated honestly (manual snapshot, lexical-only search, silver labels with their agreement rates, Arthur-proxy decisions, the KB fitted for 3 items of 427081, redaction limits, the UI reads files instead of a database, the CRM write is a dry run), PyMuPDF AGPL note, GDPR section (contacts, redaction, retention, payload logging off), EU AI Act section (risk class, human approval before any CRM write, transparency), how it was built (builder, reviewer, decider loop), and a "Roadmap" section listing the deferred entries 12, 13, 14, 17 and 18 (and 11 if deferred) with one line each. Update docs/STATUS.md to final. Rerun if 11 finishes later.

Order set by Arthur, 9 Dec 2026 (AP12): 21, 12, 16b, 17, 18, 18b, 22, 13 (18-cron follows 13), then the credit section (22-live, 23, 11b, 13-live), then 19b, 20. Entry 20 stays last and is a hard stop. Entries in the credit section that make live model calls are marked `blocked (needs Anthropic credit)` and are skipped, not stalled, until Arthur confirms the credit top-up in this file.


## 21. Language detection (D6) — done (dfb09c6)
Plan: docs/plans/documents.md D6.
Approvals: ingest/language.py as the plan states (word-list scoring, no new dependency unless the plan names one; the decider checks it). Set document language in the freeze script; re-freeze is not needed now, the next snapshot version picks it up. Keep SD6 (both stems) for documents whose language is still null. Tests with saved fixtures.

## 12. Database — done (b03b604, bdd5c27, af6f9a0, a570143, 73d8fc2, d2e90fa)
Plan: docs/plans/database.md B0–B10 (B7 already built; B0 may be built but uncommitted: check and reuse).
Needs: DATABASE_URL in .env (blocked until present).
Approvals: dependencies sqlalchemy 2.1.6, psycopg[binary] 3.3.6, pgvector 0.5.1; no alembic, no testcontainers. Local Postgres 16 with pgvector from Homebrew. CI uses a Postgres service container. Section 2 decisions by the decider. The prompt version is recorded on every assessment and memo row (a test fails if one is saved without it). Reviewer on Opus.

## 16b. UI on the database — done (e88e261, a874fdf, 0152de6, c81bf6f, 7cf9086)
Depends on: 12, 16.
Approvals: the Streamlit UI reads tenders, memos and approvals from the database through db/ instead of files; approve/reject writes an approvals row; the file-based mode stays available as a fallback flag for the demo. The UI shows an EU AI Act transparency notice: what the tool does, that a human approves before anything is written to the CRM, and that it can be wrong. Tests for the approval write path against the test database.

## 17. HubSpot — done (462caf3, bb2cd37)
Depends on: 12, 16b.
Needs: HUBSPOT_TOKEN in .env (blocked until present).
Approvals: crm/hubspot.py as docs/plans/crm.md states; runs only after an approved approvals row; idempotent (one memo, one deal). Token from a free developer or sandbox account. One live test: one approved memo creates one deal, a second run creates none. Reviewer on Opus.

## 18. Deployment files (no VM) — done (V0–V4; commits: see BUILD_LOG)
Depends on: 12, 16b.
Approvals: docs/plans/deploy.md, sections V0–V4 only.
Build: Dockerfile (uv sync --frozen; copies prompts/, kb/, COMPANY.md), .dockerignore, infra/Caddyfile, infra/entrypoint.sh, the compose file, deploy and backup scripts, env.prod.example (names only), jobs/check_env.py, and local tests for each.
Network: none. No SSH, no VM, no live model or HubSpot calls. Reviewer on Opus.

## 18a. HARD STOP: Arthur runs first deploy to the VPS — manual (Arthur runs V6 and V7; not for the loop)
Depends on: 18.
Needs: DNS A record tenders.02one.work → 162.19.229.149 (dig confirmed); ssh tender-ovh works; server .env written by hand on the VPS.
Steps (Arthur runs these, not the loop): deploy.md V5 (first deploy), V6 (index), V7 (backups), and the acceptance checks in deploy.md.
HARD STOP: the loop does not run this entry.
Progress: V5 done 16 Dec 2026; V6 and V7 pending.

## 18b. Hybrid search on the VM — held (needs VM; Arthur releases)
Depends on: 18a.
Approvals: on the VM, install the embed extra (torch 2.14.1+cpu), download BAAI/bge-m3 at the pinned revision, build the embedding index for the snapshot, run the retrieval eval in hybrid mode and compare with lexical (SD7: hit@5 and MRR@10 per language, Wilson intervals). Switch production search to hybrid if hit@5 does not drop. Record before and after in DECISIONS.md.

## 22. Model classifier fallback (D7, DD6) — done (a57f6d1)
Plan: docs/plans/documents.md D7.
Approvals: prompts/doc_classify_v1.md, a DocClassification schema, doc_type_source values rule / model / default. The model runs only for documents the rules leave as other. Builds and tests with fakes only; no live call in this entry.

## 13. Daily job, indexing, automated fetcher and cancellations — todo
Depends on: 12, 21, 22.
Plans: docs/plans/documents.md D1–D10 (D8 cancellations via isVroegtijdigBeeindigd / isGegund), docs/plans/pipeline.md P13–P14, docs/plans/search.md S6–S8 (lexical until 18b).
Approvals: network to TenderNed and TED only, anonymous, 2 s apart. The daily job schedules the 30-day purge of stored model payloads (ARCHITECTURE section on privacy: payloads purged after 30 days), with a test. Builds and tests with fakes and saved fixtures only; no live run in this entry. Reviewer on Opus.

## 18-cron. Daily job by cron on the VM — held (needs VM; Arthur releases)
Depends on: 13, 18a.
Approvals: the cron/daily-job part split out of entry 18: schedule `make ingest` (the daily job of entry 13) by cron on the VM, with its logs kept on the VM. Network: SSH to the tender-ovh alias only (APD24). Reviewer on Opus.

## Anthropic credit
The Anthropic credit ran out on 8 Dec 2026 (entry 11, P15b). Entries below that make live model calls stay `blocked (needs Anthropic credit)` until Arthur writes here that the credit is topped up.

Anthropic credit topped up: USD 19.95 available (Thu 10 Dec 2026)

## 22-live. Model classifier fallback: live check — held (live API spend; Arthur releases when watching)
Depends on: 22.
Approvals: classify the 28 "other" documents of snapshot v2-kb-2026-12-01 once with Haiku, at most USD 0.50; report the types it gave and the reviewer checks 10 by hand against the file names and first pages.

## 23. Extraction failures — held (live API spend; Arthur releases when watching)
Depends on: 9, 11.
Needs: Anthropic credit for step 4.
Goal: the 3 tenders that produced no extraction in the first eval run (one provider error, two output cut off at the token limit) extract successfully, so the eval no longer scores them 0.
Steps: (1) find the exact cause of each from the saved logs and llm_calls records; (2) fix by one targeted change per cause (raise or split max_tokens for the reduce output, or split the reduce input; apply the decided timeout rule, one budgeted retry for a map window then map_failed with a warning, if not in yet); (3) tests with saved fixtures for both failure shapes; (4) live check on those 3 tenders only.
Acceptance: make test and ruff clean; all 3 tenders produce an extraction.json; the cause and fix are recorded in DECISIONS.md. Live check at most USD 4.

## 11b. Measure extract_map_v2 once — held (live API spend; Arthur releases when watching)
Depends on: 11, 23.
Approvals: rules as APD17: the five tenders of the first eval run, that run's results as the v1 baseline; keep v2 only if its knock-out recall stays within v1's 95% interval and extraction costs less; otherwise keep v1. One live run, at most USD 6. Record the verdict as APD17-result-2.

## 13-live. Daily job: live ingest — held (live API spend; Arthur releases when watching)
Depends on: 13.
Approvals: network to TenderNed and TED only, anonymous, 2 s apart. One live `make ingest` run limited to 5 new tenders, DAILY_STAGE2_CAP_USD=5 and DAILY_STAGE2_MAX_TENDERS=3 (Q12 interim). Reviewer on Opus.

## 19b. Final README and STATUS update — held (needs final results)
Depends on: 19, 11b, 12, 16b, 17, 18a, 18b. Entry 13 is included if it is done by then.
Approvals: final README and docs/STATUS.md update after the build entries (12, 16b, 13, 17, 18, 18b, 11b), with the final numbers, what is built, what is not, and a "Roadmap" section that lists the three-model comparison (entry 14) as planned future work and says nothing implying it was run.

## 20. STOP — Arthur: demo video, CV, final push
Stays last; hard stop.

## Deferred (roadmap)
Not in Arthur's 9 Dec order (AP12); kept as roadmap.

## 14. Three-model comparison — deferred (roadmap, AP12)
Depends on: 9.
Planned future work, not run: compare stage 2 on Anthropic (Haiku/Sonnet) against Mistral and against OpenAI on the same 8 labelled tenders, with the same gate as the other evals (knock-out recall and precision, extraction score, verified citation share, cost and latency). Not built now: no llm/providers/openai.py, and no MISTRAL_API_KEY or OPENAI_API_KEY is required anywhere.

