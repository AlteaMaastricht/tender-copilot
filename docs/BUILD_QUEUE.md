# Build queue

The `/build` supervisor runs these entries in order (status `todo` → `running` → `done`). Arthur edits this file to add, reorder or approve runs. An entry marked `STOP` halts the loop for Arthur.

Budget reset: 25 Nov 2026 (USD 5 per run, USD 15 total).
Spend under that reset, failed-send estimates included (Arthur, 27 Nov 2026: estimates count toward the cap): USD 11.15 of 15.
Budget reset: 27 Nov 2026 (USD 5 per run, USD 30 total; failed-send estimates count).
Spend under that reset, failed-send estimates included (updated by the supervisor after every live run): USD 0.38 of 30 (L8 USD 0.381525).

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
