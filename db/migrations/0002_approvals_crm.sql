-- Migration 0002: add CRM sync columns and constraints to approvals.
-- Part of crm.md step C3.
--
-- Adds:
--   crm_attempts  int not null default 0
--   crm_updated_at timestamptz (nullable; set when a sync attempt starts or finishes)
--
-- Adds two CHECK constraints:
--   1. When crm_status = 'created', crm_deal_id must be present.
--   2. When decision = 'rejected', crm_status must be 'not_applicable'.

ALTER TABLE approvals
    ADD COLUMN crm_attempts    int         NOT NULL DEFAULT 0,
    ADD COLUMN crm_updated_at  timestamptz;

ALTER TABLE approvals
    ADD CONSTRAINT approvals_crm_created_has_deal_id
        CHECK (crm_status <> 'created' OR crm_deal_id IS NOT NULL),
    ADD CONSTRAINT approvals_rejected_not_applicable
        CHECK (decision <> 'rejected' OR crm_status = 'not_applicable');
