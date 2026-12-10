-- 0001_init.sql: initial schema for Tender Copilot
-- Apply with db/migrate.py (B2). Every table follows ARCHITECTURE.md section 3.
-- Conventions: id bigserial primary key, created_at timestamptz not null default now().

CREATE EXTENSION IF NOT EXISTS vector;

-- ─── tenders ────────────────────────────────────────────────────────────────

CREATE TABLE tenders (
    id                      bigserial PRIMARY KEY,
    procedure_id            text        NOT NULL UNIQUE,
    notice_id               text        UNIQUE,
    notice_version          int         NOT NULL DEFAULT 1,
    superseded_notice_ids   text[]      NOT NULL DEFAULT '{}',
    notice_type             text,
    title                   text,
    description             text,
    buyer_name              text,
    buyer_type              text,
    country                 char(2),
    cpv_main                text,
    cpv_codes               text[]      NOT NULL DEFAULT '{}',
    main_nature             text,
    procedure_type          text,
    is_framework            bool        NOT NULL DEFAULT false,
    is_dps                  bool        NOT NULL DEFAULT false,
    estimated_value         numeric(14,2),
    currency                char(3),
    published_at            timestamptz,
    deadline_at             timestamptz,
    documents_url           text,
    documents_access        text,
    tenderned_id            text,
    tenderned_detail        jsonb,
    tenderned_rectification jsonb,
    deadline_has_time       bool        NOT NULL DEFAULT false,
    notice_xml_path         text,
    is_cancelled            bool        NOT NULL DEFAULT false,
    status                  text        NOT NULL DEFAULT 'new',
    failed_step             text,
    error                   text,
    attempts                int         NOT NULL DEFAULT 0,
    filter_result           jsonb,
    eforms_gt               jsonb,
    raw_notice              jsonb,
    in_snapshot             bool        NOT NULL DEFAULT false,
    updated_at              timestamptz NOT NULL DEFAULT now(),
    created_at              timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT tenders_status_check
        CHECK (status IN (
            'new', 'filtered_out', 'screened_out', 'shortlisted',
            'docs_ready', 'docs_unavailable', 'extracted', 'matched',
            'memo_ready', 'failed', 'cancelled'
        )),
    CONSTRAINT tenders_documents_access_check
        CHECK (documents_access IN (
            'tenderned', 'other_platform', 'login_required', 'none'
        ) OR documents_access IS NULL),
    CONSTRAINT tenders_failed_step_check
        CHECK (failed_step IS NULL OR failed_step IN (
            'ingest', 'filter', 'screen', 'fetch', 'index',
            'extract', 'match', 'memo'
        )),
    CONSTRAINT tenders_attempts_check
        CHECK (attempts >= 0),
    CONSTRAINT tenders_country_check
        CHECK (country IS NULL OR country ~ '^[A-Z]{2}$'),
    CONSTRAINT tenders_cancelled_implies_is_cancelled
        CHECK (status <> 'cancelled' OR is_cancelled)
);

CREATE INDEX ON tenders (status);
CREATE INDEX ON tenders (deadline_at);
CREATE INDEX ON tenders (published_at DESC);
CREATE INDEX ON tenders USING GIN (cpv_codes);
CREATE INDEX ON tenders (in_snapshot) WHERE in_snapshot;
-- APD10: deadline ascending (unknown last), then fit_score_max desc
CREATE INDEX ON tenders (deadline_at ASC NULLS LAST);

-- ─── lots ────────────────────────────────────────────────────────────────────

CREATE TABLE lots (
    id                    bigserial PRIMARY KEY,
    tender_id             bigint      NOT NULL REFERENCES tenders (id) ON DELETE CASCADE,
    lot_identifier        text        NOT NULL,
    title                 text,
    description           text,
    cpv_codes             text[]      NOT NULL DEFAULT '{}',
    estimated_value       numeric(14,2),
    duration_months       int,
    award_criteria_gt     jsonb,
    selection_criteria_gt jsonb,
    created_at            timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT lots_tender_lot_unique UNIQUE (tender_id, lot_identifier)
);

-- ─── contacts ────────────────────────────────────────────────────────────────

CREATE TABLE contacts (
    id           bigserial PRIMARY KEY,
    tender_id    bigint  NOT NULL REFERENCES tenders (id) ON DELETE CASCADE,
    org_name     text,
    contact_name text,
    email        text,
    phone        text,
    role         text,
    purge_after  date,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ON contacts (tender_id);
CREATE INDEX ON contacts (purge_after);

-- ─── documents ───────────────────────────────────────────────────────────────

CREATE TABLE documents (
    id                     bigserial PRIMARY KEY,
    tender_id              bigint      NOT NULL REFERENCES tenders (id) ON DELETE CASCADE,
    tenderned_document_id  text,
    download_id            text,
    parent_document_id     bigint      REFERENCES documents (id) ON DELETE SET NULL,
    archive_path           text,
    source_url             text,
    filename               text,
    sha256                 char(64)    NOT NULL,
    mime_type              text,
    file_format            text,
    page_kind              text,
    publication_category   text,
    doc_type               text,
    doc_type_source        text,
    version_group          text        NOT NULL DEFAULT '',
    is_current             bool        NOT NULL DEFAULT false,
    language               text,
    page_count             int         NOT NULL DEFAULT 0,
    text_chars             int         NOT NULL DEFAULT 0,
    extraction_status      text,
    extraction_notes       text[],
    storage_path           text,
    published_at           date,
    fetched_at             timestamptz,
    created_at             timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT documents_sha256_format_check
        CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT documents_file_format_check
        CHECK (file_format IS NULL OR file_format IN (
            'pdf', 'docx', 'doc', 'pptx', 'xlsx', 'zip', 'other'
        )),
    CONSTRAINT documents_page_kind_check
        CHECK (page_kind IS NULL OR page_kind IN (
            'page', 'slide', 'sheet', 'section'
        )),
    CONSTRAINT documents_doc_type_check
        CHECK (doc_type IS NULL OR doc_type IN (
            'guideline', 'requirements', 'qa', 'notice',
            'contract', 'pricing', 'form', 'annex', 'other'
        )),
    CONSTRAINT documents_doc_type_source_check
        CHECK (doc_type_source IS NULL OR doc_type_source IN (
            'rule', 'model', 'default'
        )),
    CONSTRAINT documents_language_check
        CHECK (language IS NULL OR language IN ('nl', 'en', 'other')),
    CONSTRAINT documents_extraction_status_check
        CHECK (extraction_status IS NULL OR extraction_status IN (
            'ok', 'scanned', 'unsupported', 'encrypted', 'failed', 'archive'
        )),

    CONSTRAINT documents_tender_sha256_unique UNIQUE (tender_id, sha256),
    CONSTRAINT documents_archive_null_doc_type_check
        CHECK (extraction_status <> 'archive' OR doc_type IS NULL)
);

CREATE INDEX ON documents (tender_id, doc_type);
CREATE INDEX ON documents (parent_document_id);
CREATE INDEX ON documents (tender_id, version_group, published_at DESC);
CREATE UNIQUE INDEX ON documents (tender_id, version_group) WHERE is_current;

-- ─── document_pages ──────────────────────────────────────────────────────────

CREATE TABLE document_pages (
    id          bigserial PRIMARY KEY,
    document_id bigint  NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    page_no     int     NOT NULL,
    page_label  text,
    text        text    NOT NULL DEFAULT '',
    has_table   bool    NOT NULL DEFAULT false,
    created_at  timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT document_pages_page_no_check CHECK (page_no >= 1),
    CONSTRAINT document_pages_document_page_unique UNIQUE (document_id, page_no)
);

-- ─── chunks ──────────────────────────────────────────────────────────────────

CREATE TABLE chunks (
    id              bigserial PRIMARY KEY,
    document_id     bigint  NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    tender_id       bigint  NOT NULL REFERENCES tenders (id) ON DELETE CASCADE,
    chunk_index     int     NOT NULL,
    section_path    text,
    page_start      int,
    page_end        int,
    language        text,
    content         text    NOT NULL DEFAULT '',
    token_count     int     NOT NULL DEFAULT 0,
    chunk_method    text,
    embedding       vector(1024),
    embedding_model text,
    fts             tsvector GENERATED ALWAYS AS (
        to_tsvector(
            CASE language
                WHEN 'nl' THEN 'dutch'::regconfig
                WHEN 'en' THEN 'english'::regconfig
                ELSE 'simple'::regconfig
            END,
            content
        )
    ) STORED,
    created_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT chunks_document_index_unique UNIQUE (document_id, chunk_index)
);

CREATE INDEX ON chunks (tender_id);
CREATE INDEX ON chunks USING GIN (fts);

-- ─── company_kb ──────────────────────────────────────────────────────────────

CREATE TABLE company_kb (
    id              bigserial PRIMARY KEY,
    doc_slug        text    NOT NULL,
    doc_type        text,
    title           text,
    language        text,
    chunk_index     int     NOT NULL,
    content         text    NOT NULL DEFAULT '',
    facts           jsonb,
    embedding       vector(1024),
    fts             tsvector GENERATED ALWAYS AS (
        to_tsvector(
            CASE language
                WHEN 'nl' THEN 'dutch'::regconfig
                WHEN 'en' THEN 'english'::regconfig
                ELSE 'simple'::regconfig
            END,
            content
        )
    ) STORED,
    kb_version      text,
    created_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_kb_slug_index_version_unique
        UNIQUE (doc_slug, chunk_index, kb_version)
);

CREATE INDEX ON company_kb USING GIN (fts);
CREATE INDEX ON company_kb (doc_type);

-- ─── assessments ─────────────────────────────────────────────────────────────

CREATE TABLE assessments (
    id               bigserial PRIMARY KEY,
    tender_id        bigint  NOT NULL REFERENCES tenders (id) ON DELETE CASCADE,
    stage            text    NOT NULL,
    output           jsonb   NOT NULL DEFAULT '{}',
    schema_version   text,
    prompt_version   text    NOT NULL,
    model            text,
    decision         text,
    confidence       real,
    needs_review     bool    NOT NULL DEFAULT false,
    is_current       bool    NOT NULL DEFAULT false,
    run_id           uuid,
    created_at       timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT assessments_prompt_version_check
        CHECK (btrim(prompt_version) <> ''),
    CONSTRAINT assessments_stage_check
        CHECK (stage IN ('screening', 'extraction', 'matching')),
    CONSTRAINT assessments_decision_check
        CHECK (decision IS NULL OR
               (stage = 'screening' AND decision IN ('shortlist', 'reject', 'unsure')))
);

CREATE UNIQUE INDEX ON assessments (tender_id, stage) WHERE is_current;
CREATE INDEX ON assessments (run_id);
CREATE INDEX ON assessments (stage, decision);

-- ─── memos ───────────────────────────────────────────────────────────────────

CREATE TABLE memos (
    id                  bigserial PRIMARY KEY,
    tender_id           bigint  NOT NULL REFERENCES tenders (id) ON DELETE CASCADE,
    version             int     NOT NULL DEFAULT 1,
    content             jsonb   NOT NULL DEFAULT '{}',
    rendered_md         text,
    recommendation      text,
    fit_score           int,
    fit_score_min       int     NOT NULL DEFAULT 0,
    fit_score_max       int     NOT NULL DEFAULT 0,
    citations_total     int     NOT NULL DEFAULT 0,
    citations_verified  int     NOT NULL DEFAULT 0,
    extraction_id       bigint  REFERENCES assessments (id),
    matching_id         bigint  REFERENCES assessments (id),
    prompt_version      text    NOT NULL,
    model               text,
    is_current          bool    NOT NULL DEFAULT false,
    created_at          timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT memos_prompt_version_check
        CHECK (btrim(prompt_version) <> ''),
    CONSTRAINT memos_recommendation_check
        CHECK (recommendation IS NULL OR recommendation IN (
            'bid', 'bid_conditional', 'no_bid', 'needs_review'
        )),
    CONSTRAINT memos_fit_score_range_check
        CHECK (fit_score IS NULL OR (fit_score >= 0 AND fit_score <= 100)),
    CONSTRAINT memos_fit_score_min_max_check
        CHECK (fit_score_min <= fit_score_max),
    CONSTRAINT memos_citations_verified_check
        CHECK (citations_verified <= citations_total),
    CONSTRAINT memos_tender_version_unique UNIQUE (tender_id, version)
);

CREATE UNIQUE INDEX ON memos (tender_id) WHERE is_current;
-- Inbox order indexes (APD10)
CREATE INDEX ON memos (is_current, fit_score DESC);
CREATE INDEX ON memos (is_current, fit_score_max DESC);

-- ─── memo_human_inputs ───────────────────────────────────────────────────────

CREATE TABLE memo_human_inputs (
    id                    bigserial PRIMARY KEY,
    tender_id             bigint  NOT NULL UNIQUE REFERENCES tenders (id) ON DELETE CASCADE,
    incumbent             text,
    fit_win_probability   smallint,
    fit_commercial        smallint,
    fit_strategic_value   smallint,
    fit_rationale         jsonb,
    milestones            jsonb,
    row_owners            jsonb,
    risk_overrides        jsonb,
    deadline_realistic    bool,
    price_to_win          text,
    bid_investment        text,
    updated_by            text,
    updated_at            timestamptz NOT NULL DEFAULT now(),
    created_at            timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT memo_human_inputs_win_probability_check
        CHECK (fit_win_probability IS NULL OR
               (fit_win_probability >= 1 AND fit_win_probability <= 5)),
    CONSTRAINT memo_human_inputs_commercial_check
        CHECK (fit_commercial IS NULL OR
               (fit_commercial >= 1 AND fit_commercial <= 5)),
    CONSTRAINT memo_human_inputs_strategic_value_check
        CHECK (fit_strategic_value IS NULL OR
               (fit_strategic_value >= 1 AND fit_strategic_value <= 5))
);

-- ─── approvals ───────────────────────────────────────────────────────────────

CREATE TABLE approvals (
    id           bigserial PRIMARY KEY,
    memo_id      bigint  NOT NULL REFERENCES memos (id),
    decision     text    NOT NULL,
    decided_by   text,
    comment      text,
    decided_at   timestamptz NOT NULL DEFAULT now(),
    crm_status   text    NOT NULL DEFAULT 'not_applicable',
    crm_deal_id  text,
    crm_error    text,
    created_at   timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT approvals_decision_check
        CHECK (decision IN ('approved', 'rejected')),
    CONSTRAINT approvals_crm_status_check
        CHECK (crm_status IN ('not_applicable', 'pending', 'created', 'failed')),

    CONSTRAINT approvals_memo_unique UNIQUE (memo_id)
);

CREATE UNIQUE INDEX ON approvals (crm_deal_id) WHERE crm_deal_id IS NOT NULL;

-- ─── llm_calls ───────────────────────────────────────────────────────────────

CREATE TABLE eval_runs (
    id               bigserial PRIMARY KEY,
    suite            text,
    git_commit       text,
    snapshot_version text,
    config           jsonb,
    metrics          jsonb,
    results_path     text,
    cost_usd         numeric(10,4),
    started_at       timestamptz,
    finished_at      timestamptz,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ON eval_runs (suite, started_at DESC);
CREATE INDEX ON eval_runs (git_commit);

CREATE TABLE llm_calls (
    id                       bigserial PRIMARY KEY,
    run_id                   uuid,
    eval_run_id              bigint  REFERENCES eval_runs (id),
    tender_id                bigint  REFERENCES tenders (id),
    stage                    text,
    provider                 text,
    model                    text,
    prompt_name              text,
    prompt_version           text,
    step_index               int     NOT NULL DEFAULT 0,
    input_tokens             int     NOT NULL DEFAULT 0,
    output_tokens            int     NOT NULL DEFAULT 0,
    cached_tokens            int     NOT NULL DEFAULT 0,
    cost_usd                 numeric(10,6) NOT NULL DEFAULT 0,
    latency_ms               int     NOT NULL DEFAULT 0,
    backoff_ms               int     NOT NULL DEFAULT 0,
    tool_calls               jsonb,
    stop_reason              text,
    validation_retries       int     NOT NULL DEFAULT 0,
    network_retries          int     NOT NULL DEFAULT 0,
    failed_sends             int     NOT NULL DEFAULT 0,
    failed_send_estimate_usd numeric(10,6) NOT NULL DEFAULT 0,
    status                   text,
    error                    text,
    payload_path             text,
    created_at               timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT llm_calls_status_check
        CHECK (status IS NULL OR status IN (
            'ok', 'validation_failed', 'refused', 'truncated', 'provider_error'
        )),
    CONSTRAINT llm_calls_stage_check
        CHECK (stage IS NULL OR stage IN (
            'screening', 'extraction_map', 'extraction_reduce',
            'matching', 'memo', 'chat', 'judge', 'doc_classify'
        ))
);

CREATE INDEX ON llm_calls (tender_id);
CREATE INDEX ON llm_calls (run_id);
CREATE INDEX ON llm_calls (eval_run_id);
CREATE INDEX ON llm_calls (created_at);
CREATE INDEX ON llm_calls (stage, model);

-- ─── tenderned_publications ──────────────────────────────────────────────────

CREATE TABLE tenderned_publications (
    id            bigserial PRIMARY KEY,
    publicatie_id text        NOT NULL UNIQUE,
    ted_number    text,
    published     date,
    seen_at       timestamptz NOT NULL DEFAULT now(),
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX ON tenderned_publications (ted_number) WHERE ted_number IS NOT NULL;
