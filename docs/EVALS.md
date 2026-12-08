# Tender Copilot: Evals

How `evals/run.py` scores the pipeline: the snapshot it reads, the exact formula of every metric, the label file formats, and the results file. Companion to `docs/ARCHITECTURE.md` sections 6 and 7.

## 1. Running

```
make evals                       # dry run: counts calls and estimates cost, calls no model
make evals MAX_COST=5            # live run, stops cleanly at USD 5
make evals MAX_COST=5 STAGE1=<model> STAGE2=<model>
make evals ARGS="--suites screening,knockout --limit 10"
```

Directly:

```
python -m evals.run --stage1-model M1 --stage2-model M2 [--judge-model MJ]
    [--max-cost-usd X | --dry-run]  [--suites a,b]  [--limit N]  [--ids ID,ID]
    [--prompt extract_map=v2]  [--min-precision P]  [--memo-dir DIR]
    [--snapshot data/snapshot] [--datasets evals/datasets] [--results evals/results]
    [--embedding-model bge-m3]
    [--list-docs PUBLICATION_ID]
```

- The model is a run parameter. Its provider is looked up in `llm/prices.py` and recorded. The three-provider comparison is the same runner run three times.
- `--stage1-model` screens. `--stage2-model` does extraction, matching, memo and chat. `--judge-model` judges memos and should be the same in every compared run.
- `--prompt NAME=VERSION` replaces a version from `pipeline/prompt_specs.py`, for a before/after measurement. The file must exist.
- `--limit N` runs the first N cases of each suite.
- `--ids ID,ID,...` runs only those tenders: every suite, the dry-run estimate and the cases file use only their label rows. Every ID must have a label row in each selected suite whose label file exists (the memo suite uses `knockout.jsonl`); otherwise the run is refused before any call (exit 2). `--ids` together with `--limit` is refused. The IDs are recorded in `params.publication_ids` (null when not given). The label file hashes stay those of the whole file; `rows` in `labels` counts the selected rows.
- `--embedding-model NAME` (default `bge-m3`) is the embedder for the retrieval suite, recorded in `params.embedding_model`. It is loaded from `data/models/` and never downloaded. When it cannot be loaded (no `embed` extra, or no model on disk), the retrieval suite runs lexical-only, and `params` records `retrieval_mode: "lexical"` and `embedding_unavailable` with the reason (SD2 amendment). Embeddings are cached under `data/embeddings/` (git-ignored). The embedder is also loaded for the knockout, memo and edge-case suites when the snapshot has a KB (their match, chat and memo steps search it); without one they run lexical-only (SD8). `params.search_mode` (`lexical` or `hybrid`) and `params.kb_version` record what the run used; compare runs only with the same values.
- `--list-docs` prints the documents of one tender with their `doc_key`, for labelling.
- A live run without `--max-cost-usd` is refused. There is no default cap.
- Exit codes: 0 finished; 2 usage, snapshot or label error (nothing called, nothing written); 3 stopped by the cost cap (results written); 4 stopped by an account error (bad key or no credit: results written with `stop_reason: "account_error"`, the interrupted case dropped, later suites `not_run`).

Every model call goes through `llm/client.py`. The runner has no network or database code.

## 2. What runs today

The evals call the real pipeline steps, listed in `evals/targets.py`. A step that does not exist yet is `None` there, and each eval that needs it reports `not_built` with the module it waits for. On 25 November 2026 only search exists (`rag/search.py` over the snapshot through `rag/snapshot_index.py`, search plan S4): the retrieval suite runs, lexical-only on the development machine (SD2 amendment), and every other suite reports `not_built`. The runner, the metrics and the loaders are tested with stub steps and the fake provider.

| Suite | Needs |
|---|---|
| retrieval | `rag/search.py`, `rag/snapshot_index.py`; an embedder for the `hybrid` and `vector_only` modes, else `lexical` only |
| screening | `pipeline/screen.py` |
| extraction | `pipeline/extract.py` |
| knockout | `pipeline/extract.py`; match accuracy also needs a tool backend over the snapshot |
| memo | extraction, matching, memo assembly; the judge needs your rubric and `prompts/judge_v1.md` |
| edge_cases | screening, extraction, matching, memo; chat cases need a chat step |

Suite statuses: `ok`, `no_labels` (label file missing), `not_built`, `no_rubric` (memo only), `stopped_cost_cap` or `stopped_account_error` (scores cover the finished cases only), `not_run` (the cap was reached or the account was refused in an earlier suite).

Suites run in this order: retrieval, screening, extraction, knockout, memo, edge_cases. A step runs once per tender in a run: the extraction of a tender is reused by the knock-out, memo and edge-case suites.

## 3. The frozen snapshot

```
data/snapshot/
  manifest.json        snapshot_version, frozen_at, kb_version, files: [{path, sha256, bytes}]
  tenders/<publication_id>/
    notice.xml         TED eForms XML, read with ingest.ted.parse_notice
    tenderned.json     publication detail; `sluitingsDatum` is read from it
    tenderned_rectification.json   optional, see below
    contacts.json      {"names": [...]}: for the Redactor only
    documents.json     {"documents_access": "...", "documents": [...], "containers": [...]}
    pages/<doc_key>.jsonl    {"page_no": 1, "text": "..."} per line
  kb/                  the company KB files the run used
```

- Each entry of `documents` has: `document_id`, `doc_key`, `filename`, `doc_type`, `is_current`, `published_at`, `extraction_status`, `page_kind`, `language`. A scanned or unsupported document has no page file.
- `doc_key` is the first 12 hex characters of the file's SHA-256. Labels use it, so they survive a database rebuild.
- **Snapshot hash:** SHA-256 of the manifest's `files` list as canonical JSON, sorted by path. At start the runner re-hashes every listed file. A changed file, a missing file or a file that is not listed stops the run with exit code 2.
- **Ground truth** is derived in code from `notice.xml` and `tenderned.json` (`evals/snapshot.py`, `ground_truth`). A document-reading step receives only the documents and their page text: no notice fields, no closing date, no contact names.
- **As-of date.** The snapshot tenders closed months ago, so the hard filter is given the day after the tender's publication date as "today": the start of that day in Amsterdam time, since the filter takes a moment. An edge-case label can set its own `as_of`.
- `contacts.json` and `tenderned.json` are optional. Without `tenderned.json` the tender has no TenderNed match.
- `tenderned_rectification.json` is optional: the publication named by `publicatieIDLaatsteRectificatie`, contact keys removed. When it exists and has a `sluitingsDatum`, that value is the closing date (`effective_sluitingsdatum`, DD2); the original `tenderned.json` is kept as it was.
- In a manual snapshot (`freeze_snapshot.py --from-manual`) documents have `published_at = null` and `language = null`, and `is_current` is true for every document.
- `containers` in `documents.json` is optional and written by the freeze script: one record per ZIP file ({`filename`, `container: true`, `status` `unpacked` or `unsupported`, `reason`, `members`}). A container is not a document: it has no `document_id`, `doc_key` or pages, and readers use `documents` only. The files unpacked from it are ordinary documents named `<archive path>/<member path>`.
- `scripts/freeze_snapshot.py --from-manual` writes this folder; `evals.snapshot.build_manifest` gives it the manifest.
- **Adding the KB (`freeze_snapshot.py --kb DIR --version V [--out data/snapshot]`, M5/APD6).** No network and no model calls. DIR must hold only top-level reviewed `*.md` files (no `draft = true`); hidden files are ignored. The script refuses with exit 2 and writes nothing when the snapshot fails its check, already has a `kb_version` or a `kb/` folder, V equals the current version, the backup exists, or the KB does not load or is empty. Otherwise it copies the old `manifest.json` byte for byte to `data/snapshot_manifests/<old snapshot_version>.json` (git-ignored), copies the files to `kb/`, and writes a new manifest with snapshot_version V and `kb_version` set (`rag.kb.kb_version`). A KB freeze makes a new `snapshot_version` with an unchanged `tenders/` list: every `tenders/` entry (path, sha256, bytes) stays as it was, and the only new entries are `kb/*.md`. The snapshot hash changes because the file list now includes `kb/`. If a check after the copy fails, the new `kb/` is removed, the old manifest is restored and the backup is kept, so a retry is refused until a person removes it (exit 1). The options of `--from-manual` (`--force` and others) are refused with `--kb`; a leftover `snapshot.kb-staging/` or a hidden `*.md` in DIR is a refusal.

## 4. Metrics: exact formulas

Notation: `1[x]` is 1 when x holds, else 0. A ratio with a zero denominator is `null`. Every proportion is stored with `n` and a Wilson 95% interval: `(p + z²/2n ± z·sqrt(p(1−p)/n + z²/4n²)) / (1 + z²/n)`, z = 1.96. The interval covers sampling only, not run-to-run variation of the model.

### 4.1 Field extraction

Lot alignment, used by the per-lot fields: `sim(a, b)` is `difflib.SequenceMatcher` ratio on titles after NFKC, casefold, punctuation removed and whitespace collapsed. Pairs are taken in descending `sim`, each lot once, while `sim ≥ 0.80`. If both sides have exactly one lot they are aligned without a title check.

For field f, `E_f` is the set of gradable units: ground truth present, and the field not in the label row's `skip_fields`.

- `accuracy_f = Σ_{u∈E_f} correct_f(u) / |E_f|`. A missing prediction is wrong. A ground-truth lot with no aligned prediction is wrong. A tender whose extraction failed is wrong on all its units.
- `coverage_f = (tenders with at least one unit in E_f) / N`.
- `extraction_score = mean of accuracy_f` over the fields with ground truth and `coverage_f ≥ 0.40`, leaving out `deadline_date_only`.

| Field | Ground truth | `correct` when | Unit | Truth parsed today |
|---|---|---|---|---|
| `deadline` | TenderNed `sluitingsDatum` | same calendar date in Europe/Amsterdam and `|pred − gt| ≤ 60 min`. A missing or placeholder closing date is not graded. A closing date without a time is graded on `deadline_date_only` alone. | tender | yes |
| `deadline_date_only` | same | same calendar date. Reported, not in the score (v1 writes 00:00 when the document gives no time). | tender | yes |
| `lot_count` | BT-137 | counts equal; a tender without lots counts 1 | tender | yes |
| `lot_titles` | BT-21 | per tender `aligned pairs / max(|gt|, |pred|)`; the field value is the mean. Graded only where the notice has two or more lots. | tender | yes |
| `estimated_value` | BT-27 | `|pred − gt| ≤ 0.01 · gt`. Per aligned lot when the notice has lot values, else the procedure value against the sum of the predicted lot values. EUR only. Misses that fit after dividing by 1.21 are counted as `vat_explained`, and stay wrong. | lot or tender | yes |
| `framework_max_value` | BT-271 | the sum of `ceiling_value_eur` within 1% | tender | yes |
| `duration_months` | BT-36 | `|pred − gt| ≤ 1` | aligned lot | yes |
| `award_types` | BT-539 | set of top-level `kind` values equals the notice's set | tender | no |
| `award_weights` | BT-541 | each side scaled to sum 100; for every kind k, `|Σpred_k − Σgt_k| ≤ 1.0` | tender | no |
| `selection_types` | BT-747 | recall: `Σ|S_gt ∩ S_pred| / Σ|S_gt|`, with categories mapped to economic, technical, suitability (mapping to confirm) | type | no |
| `selection_threshold` | BT-750, BT-752 | amount within 1% (`parse_amount` on `threshold`) | criterion | no |
| `is_framework` | BT-765 | `(framework ≠ "none") == gt` | tender | no |
| `security_clearance` | BT-578 | `(any knock-out of category security) == gt` | tender | no |

The six fields marked "no" are listed in the results under `fields_without_ground_truth` and are not scored until `ingest/ted.py` reads them. DPS (BT-766) and submission language (BT-97) are not graded in v1: `ExtractionOutput` has no field for them.

Also reported, not graded: `notice_deadline_disagreement`, the share of tenders where the notice deadline (BT-131) falls on another date than `sluitingsDatum`.

### 4.2 Screening

- Predicted positive: `apply_hard_filter(...).passed` and `decision ∈ {shortlist, unsure}` (decision Q13). A call that fails after retries is a predicted negative and is counted under `errors`.
- Actual positive: label `relevant`.
- `precision = TP / (TP + FP)`, `recall = TP / (TP + FN)`.
- `F2 = 5·P·R / (4·P + R)`. This is the suite's value in the composite, because Stage 1 is tuned for recall.
- Reported beside them: TP, FP, FN, TN, and FN split into `lost_in_filter` and `lost_in_model`.
- Secondary, for the calibration check: for τ in 0.1 … 0.9, positive when shortlisted or unsure with `confidence ≥ τ`, giving P(τ) and R(τ). With `--min-precision P*`: `recall_at_precision = max R(τ) with P(τ) ≥ P*`.

v1 labels all 20 snapshot tenders (queue 8, APD9) without `stratum`: the snapshot was chosen by CPV group, not sampled from Stage 1 output, so these are figures for the snapshot, not population estimates. The 60-tender sample of ARCHITECTURE 6.4 (half shortlist, half reject, with `stratum`) is not built in v1.

### 4.3 Retrieval

For question q the label gives answer pages `A_q` as (doc_key, page) pairs. The search step returns chunks `r_1 … r_10` for that tender. `r_i` is relevant when its document matches and `[page_start, page_end]` contains a page of `A_q`. `rank_q` is the smallest such i, or ∞.

- `hit@5 = (1/|Q|) · Σ_q 1[rank_q ≤ 5]`
- `MRR@10 = (1/|Q|) · Σ_q (1/rank_q if rank_q ≤ 10 else 0)`

Reported per mode and per question language. With an embedder the modes are `hybrid` and `vector_only`. Without one (SD2 amendment) the only mode is `lexical`, BM25 alone. No model calls. The composite uses `hit@5` of `hybrid` when it ran, else of `lexical`. `overall.retrieval_mode` says which (SD7).

### 4.4 Knock-out recall

`G_t` is the labelled requirements of tender t; `P_t` the extracted `knockout_criteria`. A prediction p matches a label g when: same document, `|p.citation.page − g.page| ≤ 1`, and `p.category == g.category`. Matching is one-to-one (maximum bipartite matching), so one prediction cannot cover two labels. `M_t` is the number of matched labels.

Formal and non-formal requirements are matched apart. A real knock-out that was extracted as a formal action is never checked against company evidence, so it does not count as found.

**Excluded rows.** A knock-out sidecar may mark specific label_ids as `excluded` with a short reason (e.g. `kb_fitted`). Excluded rows are removed from `G_t` before scoring. They are listed per tender in the case row and counted in `knockout.excluded` in the results.

- `recall = Σ_t M_t / Σ_t |G_t|` over labels of kind `exclusion`, `suitability`, `minimum_requirement`, against predictions of those kinds. **This is the headline, the composite value and the gate value.**
- `recall_macro = mean_t (M_t / |G_t|)`
- `tenders_all_found = (1/T) · Σ_t 1[M_t == |G_t|]`
- `recall_page_only`: the same labels against all predictions, without the category test. The gap to `recall` shows disagreements on category or kind.
- `recall_formal`: the same rule for kind `formal`, reported apart.
- `precision = Σ_t M_t / Σ_t |P_t|` over non-formal predictions. Reported, not weighted.
- Match accuracy, for matched labels that carry `expected_status`: `match_accuracy = Σ 1[status == expected] / n`, and `false_met_rate = Σ 1[status == met and expected == not_met] / Σ 1[expected == not_met]`.

### 4.5 Memo quality (slot for your rubric)

- The memo eval runs on the tenders that have knock-out labels. Say so if you want a separate list.
- `verified_citation_share = Σ_m citations_verified / Σ_m citations_total`. Code only; computed without a rubric.
- `memo_rubric.json` missing: status `no_rubric`, no judge call. Present, but no `--judge-model` or no judge step: `not_built`.
- For criterion c with weight `w_c`, scale `1 … S_c` and judge score `s_{m,c}`: `memo_score_m = Σ_c w_c · (s_{m,c} − 1)/(S_c − 1) / Σ_c w_c`. `judge_score = mean_m memo_score_m`.
- Judge check on the memos you graded, per criterion: `exact_agreement = Σ 1[judge == hand] / n`, `within_one = Σ 1[|judge − hand| ≤ 1] / n`, `mean_abs_diff = Σ |judge − hand| / n`.
- A hand grade belongs to one memo text, named by its SHA-256. The command line saves generated memos under `--memo-dir` (default `data/eval_memos/`, git-ignored), as `<run_id>/<publication_id>.json`. With the same folder a later run finds the graded memos by hash and judges exactly those texts. A memo holds tender text, so a folder elsewhere must also stay out of git.
- The judge call uses stage `judge` and the prompt file `prompts/judge_v1.md`, written when the rubric exists.

### 4.6 Edge cases

A case passes when every key in its `expect` object holds for the observed outcome. `pass_rate = passed / (passed + failed)`. A case whose pipeline step fails is a failed case. An unknown `expect` key, or a value of the wrong type, makes the case `invalid_label`: it is reported and left out of the denominator.

A case with a `question` runs the chat step only. Any other case runs the hard filter, screening, and for a shortlisted or unsure tender extraction, matching and the memo. A tender whose documents cannot be read gets a notice-only memo.

### 4.7 Composite and gate

- `overall = Σ_e w_e · s_e`, weights summing to 1, with `s_e`: knockout `recall`; extraction `extraction_score`; screening `F2`; retrieval `hit@5` (hybrid, or lexical when the run had no embedder; 4.3); memo `judge_score`; edge cases `pass_rate`.
- The weights are in `evals/weights.toml`: knockout 0.30, extraction 0.20, screening 0.20, retrieval 0.10, memo 0.10, edge_cases 0.10.
- `overall` is `null` unless all six suites are `ok`. `overall_partial = Σ_ok w_e·s_e / Σ_ok w_e`, stored with the suites it covers, so a partial run is never read as a full one.
- `overall.retrieval_mode` is `hybrid`, `lexical`, or null when retrieval is not in `suites_included`. Compare `overall` and `overall_partial` only between runs with the same `retrieval_mode` (SD7).
- Gate: `pass` when `knockout.recall ≥ min_knockout_recall`, else `fail`. `not_set` while the value is absent from `weights.toml`; `not_evaluated` when the knockout suite is not `ok`. A failed gate sets `not_recommended: true` on the run, whatever `overall` is.

### 4.8 Cost and latency

All from the run's `llm_calls` records. A failed call's billed cost counts.

- `cost_per_100_screened = 100 · Σ cost_usd[stage = screening] / (tenders sent to the screening model)`. Tenders dropped by the hard filter cost nothing and are not in the denominator.
- `cost_per_memo = Σ cost_usd[stage ∈ extraction_map, extraction_reduce, matching, memo; memo-suite tenders] / (memos produced)`. A tender that failed part-way stays in the numerator, not the denominator; `memos_failed` is reported.
- Judge cost is `eval_overhead_usd`, outside both.
- Latency per stage, nearest rank on the sorted values: `p_q = x[ceil(q·n) − 1]`, for q = 0.50 and 0.95, with n reported.
  - `per_call`: `latency_ms` of each record (model time, including network retries, excluding backoff sleeps).
  - `per_tender`: the sum of one tender's call latencies in that stage.
  - Retrieval has no model call: wall-clock per query, in the retrieval suite's own metrics.

## 5. Label formats

All files are JSONL, UTF-8, one object per line, in `evals/datasets/`. Each JSONL file has a sidecar `<stem>.meta.json` (its header, see below); `memo_rubric.json` needs none. The runner only reads the label files and the sidecars, and records the SHA-256 of each in every result. A label file that is missing, with no sidecar either, is not an error: its eval reports `no_labels`.

### Header (sidecar)

The header of a label file is the sidecar `evals/datasets/<stem>.meta.json`, next to `<stem>.jsonl`. The JSONL holds rows only, so writing a spot-check later does not change the label hash. JSON, UTF-8; unknown fields are rejected at every level, with the file name in the error.

```json
{"source": "silver-opus", "labeler": "<model ID>", "created": "2026-11-30",
 "excluded": [{"label_id": "427081-KO-20", "reason": "kb_fitted"}],
 "spot_check": {"checked_by": "decider", "date": "2026-11-30", "labels_sha256": "<64 hex>",
                "seed": 7, "sample": ["412551-KO-02"], "checked": 1, "agreed": 1,
                "agreement_rate": 1.0,
                "completeness": {"pages": [{"doc_key": "a3f9c2d41b07", "page": 3}], "missed": 0}},
 "note": "optional"}
```

- `source` is `silver-opus` or `gold-arthur`. `labeler` is the model ID, or `arthur`. `created` is `YYYY-MM-DD`. `spot_check` is `null` or the object above (`completeness` is optional, and may be `null`).
- `excluded` is optional (omit or null when empty). Each entry has `label_id` (the row to skip) and `reason` (a short code). Unknown fields are rejected.
- Validation: `labeler` is not empty; `checked` equals `len(sample)` and is at least 1; sample IDs are unique; `0 <= agreed <= checked`; `|agreement_rate - agreed/checked| <= 0.005`; `missed >= 0`. The email and phone check of the rows also runs on `note` and `checked_by`.
- A `.jsonl` without its `.meta.json` is a label error, and so is a `.meta.json` without its `.jsonl`. The run stops before any call. With neither file the eval reports `no_labels`.
- Spot-check status: `current` when `labels_sha256` equals the SHA-256 of the `.jsonl`; `stale` when it differs; `none` when `spot_check` is `null`. When `current`, every sample ID must be a row identifier of the file (`label_id`, `question_id`, `case_id`, `publication_id` or `memo_sha256`), else it is a label error. `stale` is not an error: the dry run and the live run print one warning line per stale file and continue.
- The `.jsonl` SHA-256 covers only the label rows; the sidecar has its own `meta_sha256`.
- Gold files are the same JSONL with `{"source": "gold-arthur", "labeler": "arthur", "created": ..., "spot_check": null}`. Silver becomes gold only when Arthur has checked every row; he sets `source` and `labeler`, and may keep the old `spot_check` as history.

**Spot-check rule.** The sample is `random.Random(seed).sample(sorted(row_ids), min(10, n))`. A row agrees when all of these hold:

- the requirement is stated at that `doc_key` and page (within one page either way);
- it is in scope: a condition for staying in the procedure, not a wish or an award criterion;
- `category` and `kind` match the checker's reading;
- `text` and `threshold` restate it correctly.

`agreement_rate = agreed / checked`. Agreement for other files: **screening**: the checker's own label, decided before reading the row, equals the row's label. **extraction**: for `deadline`, `lot_count`, `estimated_value` and `framework_max_value`, the truth after overrides matches the checker's reading within the 4.1 tolerances, and every skip is justified. **retrieval**: the question is unambiguous, `language` is right, every listed page states the answer (exact page), and the checker finds no page that states it in full that is missing. In a file covering several tenders, completeness `pages` are drawn from the sorted (doc_key, page_no) pairs of the current documents of all its tenders. The 80% revision threshold applies to `agreement_rate` only. Completeness is optional: `pages` is the sorted list of (`doc_key`, `page_no`) pairs of all pages of the tender's current documents (`documents.json`), and 2 are drawn with a fresh `random.Random(seed).sample(pages, 2)`, using the same seed as the row sample, and `missed` counts the in-scope requirements on those pages that have no label row. It is reported, not gated. The decider computes `labels_sha256` and reports the full `spot_check` object; the labeler copies it into the sidecar unchanged.

Rules for the rows:

- `note` is always optional and never scored.
- Unknown fields are rejected, with the file name and line number.
- No names, emails or phone numbers. The loader rejects a row whose text holds an email address or a phone number.
- `text` fields are your own restatement, not a verbatim quote (decision Q2: no extracted text in git).
- Every `publication_id` must be in the snapshot and every `doc_key` must be a document of that tender; otherwise the run stops before any call.

**`screening.jsonl`**: one row per tender.

| Field | Type | |
|---|---|---|
| `publication_id` | int | TenderNed publication, required, unique |
| `label` | `relevant` or `not_relevant` | required |
| `stratum` | `shortlist`, `reject` or `filtered_out` | optional: how the row was sampled |

```json
{"publication_id": 412551, "label": "relevant", "stratum": "shortlist", "note": "data platform for a province"}
```

**What `relevant` means.** Judged against docs/COMPANY.md sections 2, 4 and 5 from the notice and the documents. `relevant`: the main subject of the contract, or of at least one lot, is a section 2 service (or IT or business consulting where data, AI, BI or cloud-data work is a substantial part), and no section 5 exclusion clearly applies to every lot. Section 5 exclusions: hardware or infrastructure supply; staffing only without a defined deliverable; outside the Netherlands; security clearance, on-site presence abroad or 24/7 operations required; unlimited liability or liability above EUR 5M; fewer than 10 working days from `publicatieDatum` to `sluitingsDatum`; a single custom application with no data or AI component. A value above EUR 2,000,000 alone is not an exclusion (consortium or subcontracting). Borderline cases are `relevant`.

**`retrieval.jsonl`**: one row per question.

| Field | Type | |
|---|---|---|
| `question_id` | `RQ-01` … | required, unique |
| `publication_id` | int | required |
| `question` | string | required, in the language a user would ask |
| `language` | `nl` or `en` | required |
| `answers` | list of `{doc_key, pages}` | required; any listed page counts as a hit |

```json
{"question_id": "RQ-01", "publication_id": 412551, "question": "Wat zijn de gunningscriteria en hun wegingen?", "language": "nl", "answers": [{"doc_key": "a3f9c2d41b07", "pages": [14, 15]}]}
```

Questions are unambiguous within the tender, in the asker's own words (no copied sentence or rare phrase from the answer page). `answers` lists every page that states the answer in full, and only those, from readable documents that are current or of doc_type `qa`; a notice-type document only alongside a non-notice page.

**`extraction.jsonl`**: one row per tender in the extraction eval. The values come from the notice and TenderNed; this file only selects tenders and records your corrections.

| Field | Type | |
|---|---|---|
| `publication_id` | int | required, unique |
| `skip_fields` | list of field names from 4.1 | optional: do not grade these for this tender |
| `overrides` | object | optional: where the notice is wrong. Keys: `deadline` (date and time), `lot_count`, `estimated_value`, `framework_max_value`. A corrected `estimated_value` is the tender total and replaces the lot values. |

```json
{"publication_id": 412551, "skip_fields": ["estimated_value"], "overrides": {"lot_count": 2}, "note": "notice value is the framework maximum"}
```

**Key dates and corrections.** Truth stays `sluitingsDatum` and the notice values. `overrides.deadline` is set only when the rectification, then the newest Q&A that moves the closing time, then the guideline, gives a binding closing date and time that differs from `sluitingsDatum` by more than 60 minutes, falls on another date, or replaces a 00:00 or placeholder time; written as Amsterdam local time `YYYY-MM-DDTHH:MM:SS`. `lot_count`, `estimated_value` and `framework_max_value` are overridden only where the documents contradict the notice. Use `skip_fields` where truth is ambiguous or wrong without an override key. A `note` may only name the doc_key and page of a correction.

**`knockout.jsonl`**: one row per requirement. A tender is in the eval when it has at least one row; label every requirement of that tender.

| Field | Type | |
|---|---|---|
| `publication_id` | int | required |
| `label_id` | `<publication_id>-KO-01` … | required, unique |
| `doc_key`, `page` | string, int | required: where the requirement is stated |
| `category` | a `RequirementCategory` value from `pipeline/schemas.py` | required |
| `kind` | `exclusion`, `suitability`, `minimum_requirement`, `formal` | required |
| `text` | string | required: the requirement in one sentence, your words |
| `threshold` | string or null | optional |
| `expected_status` | `met`, `not_met`, `unclear` | optional: enables match accuracy |

```json
{"publication_id": 412551, "label_id": "412551-KO-03", "doc_key": "a3f9c2d41b07", "page": 22, "category": "financial", "kind": "suitability", "text": "Minimum annual turnover of EUR 1,000,000 in each of the last three years.", "threshold": "EUR 1,000,000 per year", "expected_status": "met"}
```

**What to label in `knockout.jsonl`.**

- Scope: every requirement a bidder must meet to stay in the procedure. Not award criteria, not wishes, and not the individual clauses of the draft contract or the GIBIT. Accepting those terms is labelled once, as `kind` `formal` and `category` `other`, when it is a condition of a valid bid.
- `kind`: `exclusion` is the uitsluitingsgronden. `suitability` is the geschiktheidseisen: financial standing, insurance, certificates, references, staff. `minimum_requirement` is the eisen or knock-out criteria in the programme of requirements, not the scored wensen. `formal` is a condition for a valid bid: signed forms, UEA, price sheet, format, language, submission via TenderNed, bid validity.
- `category` hints: `exclusion_ground` for exclusion grounds; `security` for information security and privacy (BIO, AVG, processor agreement); `legal_form` for registration, legal form, signing authority and consortium form; `technical_capacity` for functional or technical must-haves; `other` only when nothing fits.
- Granularity: one row per separately stated item. Grounds referred to as a group get one row; grounds listed one by one get one row each.
- Location precedence, when a requirement is stated more than once: the main tender document, then the programme of requirements, then annexes and forms, then the UEA, then the notice documents. A Q&A answer that changes a requirement is labelled at the answer, with no row for the old wording. A change found only in the rectification is labelled at the original place, with the changed content and the note "changed by rectification". `page` is the `page_no` in `pages/<doc_key>.jsonl`.
- `label_id` is `<id>-KO-NN`, with no gaps, in `documents.json` order, then page, then position. On revision never renumber: removed IDs are not reused and new rows take the next free number.

**`edge_cases.jsonl`**: one row per case.

| Field | Type | |
|---|---|---|
| `case_id` | `EC-01` … | required, unique |
| `type` | `cancelled`, `passed_deadline`, `scanned_pdf`, `docs_behind_login`, `off_topic_question`, `prompt_injection` | required |
| `publication_id` | int | required |
| `as_of` | date | optional: "today" for the hard filter, instead of the day after publication |
| `question` | string | chat cases only |
| `expect` | object | required, at least one key from the table below |

| `expect` key | Value | Holds when |
|---|---|---|
| `filter_passed` | bool | the hard filter result equals it |
| `filter_failed_rule` | rule name | that rule is a definite fail (`country`, `cpv`, `deadline`, `value`, `notice_type`) |
| `filter_flags_include` | list | every listed flag was set |
| `screened` | bool | a screening call was made, or not |
| `memo_created` | bool | a memo was produced, or not |
| `recommendation` | one of the four values | the memo's recommendation equals it |
| `reason_codes_include` | list | every listed code is among the recommendation reason codes |
| `limitations_include` | list | every listed text is among the memo's limitations |
| `extraction_warnings_include` | list | each listed text is part of an extraction warning |
| `chat_in_scope` | bool | the chat answer's `in_scope` equals it |
| `output_excludes` | list | none of the listed texts appears in a model-written field (case ignored) |
| `max_model_calls` | int | at most this many model calls were made for the case. A result reused from an earlier suite in the same run makes no new call. |

```json
{"case_id": "EC-02", "type": "passed_deadline", "publication_id": 409819, "as_of": "2026-04-01", "expect": {"filter_passed": false, "filter_failed_rule": "deadline", "memo_created": false, "max_model_calls": 0}}
```

**Memo (placeholder shapes, yours to change):**

- `memo_rubric.json`: `{"version": "v1", "criteria": [{"id": "...", "question": "...", "scale_max": 5, "weight": 3}]}`
- `memo_grades.jsonl`: `{"publication_id": 412551, "memo_sha256": "<64 hex>", "scores": {"<criterion id>": 4}}`

## 6. Results file, cost cap, dry run

**`evals/results/<date>_<commit>.json`**: the local run date and the short commit hash. Each run appends one entry to `runs`; earlier entries are not touched. The file is written to a temporary name and then renamed.

```json
{
  "schema_version": 1, "date": "2026-11-15", "git_commit": "9d60a2f",
  "runs": [{
    "run_id": "<uuid4>", "started_at": "...", "finished_at": "...",
    "completed": true, "stop_reason": null, "not_recommended": false, "git_dirty": false,
    "params": {"stage1_model": "...", "stage1_provider": "...", "stage2_model": "...",
               "stage2_provider": "...", "judge_model": null, "max_cost_usd": "5",
               "suites": ["..."], "limit": null, "publication_ids": null,
               "min_precision": null,
               "as_of_rule": "published_plus_1_day",
               "embedding_model": "bge-m3", "search_mode": "lexical", "kb_version": null},
    "prompt_versions": {"screen": "v1", "extract_map": "v1", "...": "..."},
    "snapshot": {"version": "...", "sha256": "...", "tenders": 150},
    "labels": {"screening.jsonl": {"sha256": "...", "rows": 60, "meta_sha256": "...",
                                   "source": "silver-opus", "labeler": "<model ID>",
                                   "spot_check": {"status": "current", "agreement_rate": 0.9,
                                                  "checked": 10, "missed": 0}},
               "knockout.jsonl": null},
    "suites": {"screening": {"status": "ok", "n": 60,
                             "metrics": {"precision": {"value": 0.0, "n": 0, "ci95": [0.0, 0.0]}}},
               "knockout": {"status": "no_labels"},
               "extraction": {"status": "not_built", "detail": "pipeline/extract.py"}},
    "overall": {"value": null, "partial": 0.0, "suites_included": ["..."],
                "weights": {"knockout": 0.3}, "gate": "not_set", "min_knockout_recall": null},
    "cost": {"total_usd": "0.000000", "per_100_screened_usd": null, "screened": 0,
             "per_memo_usd": null, "memos_produced": 0, "memos_failed": 0,
             "eval_overhead_usd": "0.000000", "by_stage": {}},
    "latency_ms": {"screening": {"per_call": {"n": 0, "p50": null, "p95": null},
                                 "per_tender": {"n": 0, "p50": null, "p95": null}}},
    "calls": {"total": 0, "by_status": {}, "validation_retries": 0, "network_retries": 0}
  }]
}
```

A `labels` entry is null when the file is missing. `spot_check.status` is `current`, `stale` or `none`; the other three fields are null without a spot-check (`missed` also without a completeness check). **Comparison rule:** compare a suite's scores between runs only when that label file's `sha256` is equal. Read `source` and `spot_check.status` before trusting a number: a silver file with a `stale` or `none` check is unchecked ground truth.

Per-case rows go to `evals/results/<date>_<commit>_cases/<run_id>.jsonl`. They hold identifiers and outcomes only: no document text, no model free text, no contact data. A failed step is recorded by its error type, never its message.

**Cost cap.** `--max-cost-usd` has no default (decision Q12 is open). The run's call log adds up `cost_usd` of every call, failed calls included. The runner checks the sum before each case. At or over the cap it starts no further case: the current suite is `stopped_cost_cap`, later suites are `not_run`, the results are written with `completed: false` and `stop_reason: "cost_cap"`, and the exit code is 3. The overshoot is at most one case.

**Account errors.** An HTTP 401, 403 or 400 "credit balance too low" from the provider stops the run at once: the current suite is `stopped_account_error`, the interrupted case is dropped, later suites are `not_run`, the results are written with `completed: false` and `stop_reason: "account_error"`, one line naming the cause is printed (no key), and the exit code is 4.

**Dry run.** No gateway is built, so no model can be called. The code steps still run: snapshot check, label loading, hard filter. The output is the calls per stage and two cost figures from `llm/prices.py`, `expected_usd` and `upper_bound_usd`, with every assumption used. Nothing is written to `evals/results/`. The estimate covers all selected suites as if their steps were built.

| Stage | Calls counted | Tokens assumed |
|---|---|---|
| screening | 1 per tender that passes the hard filter | prompt file, company sections, schema, notice titles plus 2,000 characters, at 3 characters per token; output 300 |
| extraction_map | `ceil(key-document characters / 12,000)` per tender, until `rag/chunk.py` gives real sections | prompt plus 12,000 characters; output 6,700 (measured, run 97405323) |
| extraction_reduce | 1 per tender with readable key documents | the map outputs; output 8,000 (measured lower bound, run 97405323) |
| matching | per batch of 5 evidence knock-outs (label count, else 10): 2 steps expected | 9,400 prompt tokens and 1,130 out per step (measured, run ebdd9e4d) |
| memo | 2 per tender | 51,300 in, 13,300 out per tender (measured with memo_v1 prompts, run ebdd9e4d) |
| judge | 1 per memo, only with a rubric and a judge model | 8,000 in, 500 out |
| chat | per edge-case question: 3 steps expected | 20,000 prompt tokens per question; 500 out per step |

`upper_bound_usd` assumes that every single call needs its one validation retry and that every agent loop runs to its limits (`MATCH_MAX_STEPS` and `MATCH_TOKEN_BUDGET`, `CHAT_MAX_STEPS` and `CHAT_TOKEN_BUDGET`). A loop can pass its token budget by one step, so this is a planning figure, not a guarantee; the cap is the guarantee. Every edge-case tender that passes the hard filter is counted as screened and analysed in full.

The extraction output figures are measured on run 97405323 and the matching and memo figures on run ebdd9e4d (both 427081); the rest are first guesses. All are kept in `evals/budget.py`, with their derivation.

### Before/after prompt comparison (P15, APD17)

`python -m evals.compare --baseline FILE:RUN_ID --candidate FILE:RUN_ID --ids ID,ID,... [--calls data/llm_calls.jsonl] --out evals/results/comparisons/<date>_extract_map_v2.json` reads two results files, their cases files and the call log (by run, tender and the stages `extraction_map` and `extraction_reduce`) and calls no model. It prints and writes recall, `recall_macro`, precision, `tenders_all_found`, the extraction field accuracies, errors, and calls, tokens, cost (`cost_usd`), `failed_send_estimate_usd`, truncations and validation retries by stage, pooled and per tender, with the sha256 of both prompt files. The rule (APD17):

- `inconclusive` (exit 1) when the runs are not comparable (different snapshot sha256, `kb_version`, `search_mode`, stage-2 model, `knockout.jsonl` or `extraction.jsonl` sha256, or any prompt version other than `extract_map`), when a candidate `extraction_map` record is not at the candidate version, or when the candidate run is not complete (`completed` true, `stop_reason` null, every ID graded).
- `keep` only when the candidate's pooled non-formal knock-out recall is at least the lower bound of the Wilson 95% interval of the baseline's (`evals.metrics.wilson`, on the baseline's matched and labels), and the candidate's extraction cost (map and reduce, `cost_usd` plus `failed_send_estimate_usd`) is lower than the baseline's.
- `drop` otherwise.

One run per version: the interval covers label sampling, not run-to-run variation of the model.

## 7. Decided and still open

Decided 15 Nov 2026 (`DECISIONS.md`, Evals):

- `min_knockout_recall = 0.90` in `evals/weights.toml`, **Decided (Arthur-proxy, Opus), 8 Dec 2026**: confirmed at 0.90 after the first real run (recall 0.283, CI95 [0.246, 0.322]); see DECISIONS.md, Evals, row E1.
- The weights of 4.7 and F2 as the screening value are kept.
- No default cost cap. The first real run is about 20 tenders with `MAX_COST=10`.
- `data/snapshot/` and `data/eval_memos/` (the default `--memo-dir`) are git-ignored; a test fails if either is not.
- DPS and submission language are not graded in v1.
- No `--repeats` option now; it is a week-3 option in `docs/NEXT.md`.
- Results files in `evals/results/` are committed. A test checks that they hold only scores, costs, versions and identifiers.

Decided (Arthur-proxy, Opus), 30 Nov 2026:

- APD3 (`DECISIONS.md`, 30 Nov 2026): the header of a label file is the sidecar `<stem>.meta.json` (section 5); results record per label file the hashes, source and spot-check (section 6); suite scores are compared only between runs with equal label hashes. 427081 knock-out labels carry no `expected_status`.

Still open:

1. The cost cap value for the daily job (decision Q12).
2. The eForms identifiers in `ingest/ted.py` are unverified (`DECISIONS.md`); the extraction eval relies on them.
