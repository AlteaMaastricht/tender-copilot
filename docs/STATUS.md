# Status: Tender Copilot

Last updated: Tue 8 Dec 2026 (final for the 11 Dec deadline, queue entry 19). Commit only when Arthur asks (or the `/build` supervisor, after a reviewer PASS).

## In one line

The pipeline runs end to end on a frozen 20-tender snapshot: filter, screening, extraction, matching, memo with verified citations, evals, and a file-based Streamlit UI with human approval and a CRM dry run. It does not pass its own knock-out recall gate (0.283 against 0.90; 0.664 on the 5 tenders whose extraction finished, three tenders errored). Database, daily job, model comparison, HubSpot and deployment are deferred (roadmap). The README is the write-up.

## Pipeline map

```mermaid
flowchart LR
    TED[TED notice fetch<br/>done] --> F[Hard filter<br/>done]
    TN[TenderNed detail<br/>done] --> F
    DL[Manual document download<br/>done, 20 tenders] --> X[Text extraction<br/>done]
    X --> C[Classification<br/>done]
    C --> FZ[Frozen snapshot<br/>done, v2-kb-2026-12-01]
    F --> SC[Screening<br/>done]
    SC --> EX[Extraction<br/>done, recall low]
    FZ --> S[Lexical search<br/>done]
    S --> M[Matching<br/>done]
    EX --> M
    M --> MEMO[Memo<br/>done]
    MEMO --> UI[Streamlit UI<br/>done, file-based]
    UI --> AP[Human approval<br/>done] --> CRM[CRM dry run<br/>done; HubSpot deferred]
    FZ --> EV[Evals<br/>done, first run]
    DB[Database<br/>deferred]
    JOB[Daily job<br/>deferred]
    DEP[Deployment<br/>deferred]

    classDef done fill:#d4edda,stroke:#2e7d32;
    classDef todo fill:#f8d7da,stroke:#b71c1c;
    class TED,TN,DL,X,C,FZ,F,SC,EX,S,M,MEMO,UI,AP,CRM,EV done;
    class DB,JOB,DEP todo;
```

## Done (queue entries)

- Entries 1 to 10: pipeline P0 to P12, search S1 to S5 (lexical-only), memo v2, matching redesign, KB check and snapshot, cleanup, silver labels.
- Entry 9 (first full eval run, `evals/results/2026-12-07_100239b.json`): retrieval hit@5 0.733, screening recall 1.00 and precision 0.25, extraction 0.556, knock-out recall 0.283 (gate E1 0.90: fail), verified citation share 0.996, USD 2.26 per memo, USD 0.072 per 100 screened.
- Entry 15 and 16: file-based UI plan and the Streamlit UI (U0 to U6), headless manual check on a scratch data root (USD 0.14).
- Entry 11: extract_map_v2 measured once, inconclusive (Anthropic credit ran out after USD 3.92); v1 stays (APD17-result).
- Entry 19: README with results, limits, PyMuPDF AGPL note, GDPR and EU AI Act sections, build process and roadmap.
- Spend since the 27 Nov reset: USD 15.75 of 60 (`docs/BUILD_QUEUE.md`).

## Open

- **Knock-out recall** is 0.283 against the 0.90 ship bar. 0.283 = 154/545: three of the 8 labelled tenders errored (408865 provider error; 417894 and 422800 reduce truncated at 32,000 tokens) and count as 0. On the 5 that finished, recall is 154/232 = 0.664 [0.601, 0.721], still below 0.90. A new extract_map_v2 measurement needs Anthropic credit, a new queue entry and a decision.
- **Browser walk-through of the UI** by Arthur (the manual check was headless).
- **Entry 20 (STOP, Arthur):** demo video, CV, final push. Commits after the last push are local only.
- **Uncommitted work in progress:** B0 database code (`db/`, `tests/test_db_engine.py`, changes to `pyproject.toml`, `Makefile`, CI, `CLAUDE.md`, `docs/ARCHITECTURE.md`, `docs/plans/database.md`). Not part of this version.
- **Housekeeping:** open low findings in `docs/BUILD_LOG.md`; payload purge is not scheduled; the "Inbox order" note in ARCHITECTURE section 3 still says open.
- **Arthur-proxy decisions** in `docs/DECISIONS.md` are not all reviewed by Arthur.
- **External:** TenderNed terms of use for automated download (Q1) are unanswered; Anthropic credit needs a top-up before any live run.

## Deferred (roadmap, AP10)

| Entry | What |
|---|---|
| 11 (re-measure) | extract_map_v2 comparison, inconclusive |
| 12 | Postgres database (B0 started, uncommitted) |
| 13 | Daily job, indexing, automated fetcher |
| 14 | Model comparison with Mistral (needs key) |
| 17 | HubSpot client (needs token) |
| 18 | Deployment and hybrid search (needs VM) |

## Key dates

| Date | What |
|---|---|
| Thu 10 Dec 12:00 | Cutoff for entry 11 (it ran, inconclusive) |
| Fri 11 Dec | Deadline: README, demo video, CV, final push (entry 20) |
