# Entry 4 review sheet (27 Nov 2026)

For Arthur. Tick or answer each line; nothing here is approved until you edit `docs/BUILD_QUEUE.md`.

## 1. The 427081 memo

File: `data/eval_memos/427081/memo.md` (run ebdd9e4d, USD 0.36).

- [ ] Advice needs_review, confidence medium, no fit score. Does the reason (5 knock-outs without KB evidence) read right?
- [ ] 4 met: KO-15, KO-16, KO-20, KO-77. Check each company quote against `kb/`.
- [ ] 5 unclear (no KB evidence): KO-17 Gedragsverklaring, KO-18 tax statement, KO-21 comparable SaaS reference, KO-23 KvK extract, KO-79 authorisations overview. KB gaps or real gaps?
- [ ] 61 commitments are listed as action_required and read as formal steps (fixed by memo_v2 in draft entry 5).
- [ ] Limitation `deadline_differs_from_documents`: notice 10 Aug 14:00 vs the documents.
- [ ] Citations: spot-check a few `[LEIDRAAD p.x]` references against the pages.

## 2. KB drafts in `kb/`

17 files, all unreviewed drafts (kb_version 1a1ef5ca…). Review each, then freeze the KB into a snapshot (draft entry 5, item 4). For 427081, look for evidence for KO-17, 18, 21, 23 and 79 (for example `kb/reference-zuidhoek.md` for KO-21).

## 3. Decider decisions pending your review

Accept, change or reject each (DECISIONS.md, "Decided (decider), pending Arthur review").

| ID | Issue | Decided | Question for you |
|---|---|---|---|
| SD6 | S2 stop words, unknown-language stemming | Own Dutch+English function-word list in rag/lexical.py; unknown-language documents get both stemmers | — |
| SD7 | Retrieval in the composite while lexical-only | hit@5 of lexical when there is no embedder; `retrieval_mode` recorded; compare only like modes | — |
| SD8 | KB source for match/chat/memo evals | Evals read the KB only from the frozen snapshot; targets report not_built until a snapshot has a KB | Needs a snapshot with KB (draft entry 5, item 4) |
| SD9 | 410334 run forced past the hard filter | One forced run; you later approved SD9 (a) value_inconsistent and (b) forced-run marking | Superseded by your SD9 approval? |
| PD2a | Key-document budget | Priority cut: guideline, requirements, newest Q&A; whole documents, 400,000 characters | — |
| PD13a | What counts as pre-fetched KB evidence | Passages plus facts put into the company_kb block | — |
| PD16 | Human fit scores in memo_reason | Never sent; only the four copilot dimensions plus totals | — |
| G1a | Failed-send estimates, cap inside one call | Two llm_calls fields; caps count cost + estimates; budget check before retries | You answered (a)–(c); close it? |
| G6-a | First run after extraction reuse | Paid a fresh reduce; L3 files kept aside | — |
| M1 | Evidence vs commitment, batched matching | Rule in code (proof and category); commitments not matched; batches of 5; resume without --overwrite | (a) rule vs model-written tag; (b) your answer: commitments alone do not force needs_review |

## 4. Labels

Template (no model output): `data/eval_memos/_labels/427081_knockout_template.md`. Write rows into `evals/datasets/knockout.jsonl` yourself.

## 5. Draft entry 5 (proposal, not approved)

Paste into `docs/BUILD_QUEUE.md` after editing, with status `todo`, and mark entry 4 done.

```
## 5. Memo v2, cost constants, batch reason fix, KB snapshot — todo
Plan: docs/plans/pipeline.md (new steps M2–M5; the builder adds them from this entry).
Approvals:
- M2 memo_v2: new prompts/memo_v2.md and memo_reason_v2.md (v1 kept). Commitments get their own memo section, worded "check you can deliver this", not as formal steps. Commitments alone do not force needs_review. Update memo_render, the PROMPT spec, ARCHITECTURE and tests (fakes only).
- M3 cost constants from the 427081 L7 run (ebdd9e4d): matching 2 loops, 4 calls (2 steps per loop); memo 2 calls, USD 0.236. Update evals/budget.py with the derivation in a comment.
- M4 batch reason fix: when the model answers "met" without evidence twice, only the items with that bad answer get no_evidence_found; the others keep their answers or get loop_failed. Tests with fakes.
- M5 scripts/freeze_snapshot.py --kb <dir>: copy a reviewed KB into a new frozen snapshot (data/snapshot/kb/, manifest kb_version). Run it only after Arthur marks kb/ reviewed. Never edit evals/datasets/.
- Builds and tests: fakes only, no live model calls.
- After M2–M4 are committed: one live run of scripts/run_tender.py --id 427081 --kb kb --max-cost-usd 1 --overwrite (extraction reused; matching and memo rerun, expected about USD 0.40), no force flags.
- Report: the new memo for 427081, estimate vs actual cost, and the M2 section as rendered.

## 6. STOP — Arthur reviews the memo_v2 output, labels, and the first eval run
```
