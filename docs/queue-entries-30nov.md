## 10. Cleanup of low findings — todo
Plan: docs/BUILD_LOG.md open items.
Approvals: one batch of the low findings across M4–M6, S1–S5, P1–P12, B7, M1–M4 that need no decision; add page_kind to ReviewedDocument (schema change approved) and pass it to render_markdown; update ARCHITECTURE.md 2.5 and 7 and the CLAUDE.md layout line for kb/; delete or replace docs/NEXT.md. No live calls.

## 12. Database — todo
Plan: docs/plans/database.md B0–B10 (B7 already built).
Needs: DATABASE_URL in .env (blocked until present).
Approvals: dependencies sqlalchemy 2.1.6, psycopg[binary] 3.3.6, pgvector 0.5.1; no alembic, no testcontainers. Local Postgres 16 with pgvector installed by Arthur via Homebrew. CI uses a Postgres service container. Section 2 decisions by the decider.

## 8. Silver labels — todo
Not before: Wed 2 Dec 2026 12:00 (Claude Pro weekly reset).
Approvals: the labeler drafts silver-opus labels from snapshot documents only: relevance (screening) for all 20 tenders, drafted on Sonnet; knock-outs and key dates for 8 tenders spread over CPV groups 72, 79 and 48 (including 427081), and 30 retrieval questions over those 8, on Opus. The decider spot-checks 10 random rows per file without reading pipeline output and records agreement; below 80 %, one revision. No model calls through the gateway.

## 9. First full eval run — todo
Depends on: 8.
Approvals: `make evals MAX_COST=25` on the snapshot with KB (entry 7), all suites that have labels; Haiku stage 1, Sonnet stage 2; extraction cache reused where inputs match. Results file committed under evals/results/. Report per suite with Wilson intervals, cost per tender, and the min_knockout_recall gate (E1, 0.90). The decider confirms or changes E1 from this run. Reviewer on Opus.

## 11. Measured improvement: extract_map_v2 — todo
Depends on: 9.
Approvals: the decider writes the step into docs/plans/pipeline.md as P15 first. New prompt file prompts/extract_map_v2.md (v1 stays) with shorter outputs. Eval extraction on the same 5 tenders with v1 (cached) and v2, live, at most USD 6. Keep v2 only if extraction recall does not drop by more than its Wilson interval; record tokens, cost and recall before and after in DECISIONS.md.

## 13. Daily job, indexing and the automated fetcher — todo
Depends on: 12.
Plans: docs/plans/pipeline.md P13–P14, docs/plans/search.md S6–S8 (lexical), docs/plans/documents.md D1–D10.
Approvals: network to TenderNed and TED only, anonymous, 2 s apart; one live `make ingest` run limited to 5 new tenders, with DAILY_STAGE2_CAP_USD=5 and DAILY_STAGE2_MAX_TENDERS=3 (Q12 interim). D8 cancellations via isVroegtijdigBeeindigd / isGegund. If time is short, the decider may defer D1–D10 and keep the manual snapshot (an accepted limit).

## 14. Model comparison — todo
Depends on: 9.
Needs: MISTRAL_API_KEY in .env (blocked until present).
Approvals: the decider writes the run plan first. Compare stage 2 on Sonnet against Mistral (already in llm/providers) on the same 10 tenders, at most USD 8, with a Mistral price row with source and date. Report quality, cost and latency per model. OpenAI is out of scope for v1.

## 15. Plans for UI, CRM and deployment — todo
Approvals: the decider (Opus, plan mode) writes docs/plans/ui.md (Streamlit inbox, memo view with citations, approve/reject writing an approvals row, chat), docs/plans/crm.md (crm/hubspot.py, idempotent, only after an approved row, sandbox account) and docs/plans/deploy.md (one Hetzner VM, Docker compose, Postgres, BGE-M3 embeddings index, HTTPS via Caddy, secrets from .env, daily job by cron, backups). No code.

## 16. Streamlit UI — todo
Depends on: 12, 15.
Approvals: dependency streamlit (newest at least 14 days old). No contact data in the UI except through the contacts view for an approved memo. Tests for the approval write path.

## 17. HubSpot — todo
Depends on: 16.
Needs: HUBSPOT_TOKEN in .env (blocked until present).
Approvals: private-app token from a free developer or sandbox account. One live test: one approved memo creates one deal, a second run creates none. Reviewer on Opus.

## 18. Deployment and hybrid search — todo
Depends on: 12, 15.
Needs: DEPLOY_HOST, DEPLOY_SSH_KEY and DEPLOY_DOMAIN in .env (blocked until present).
Approvals: Dockerfile to `uv sync --frozen`, copying prompts/, kb/ and COMPANY.md; image build in CI. Deploy to the VM. On the VM: install the embed extra, build the BGE-M3 index for the snapshot, run the retrieval eval in hybrid mode and compare with lexical (SD7); record the result. Reviewer on Opus.

## 19. README and write-up — todo
Depends on: 9.
Approvals: README with what it does, architecture diagram, how to run, measured results (eval tables, cost per tender, the matching redesign 4.88 → 0.36 USD, extract_map_v2, hybrid vs lexical, model comparison), limits (manual snapshot, silver labels with agreement rates, Arthur-proxy decisions, KB fitted for 3 items of 427081, redaction limits), PyMuPDF AGPL note, GDPR section (contacts table, redaction, retention, payload logging off), EU AI Act section (risk class, human approval before CRM, transparency), and how it was built (builder, reviewer, decider loop). Update docs/STATUS.md to final. Rerun after 11, 14 and 18 if they finish later.

## 20. STOP — Arthur: demo video, CV, final push
