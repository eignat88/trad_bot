-- =====================================================================
-- 100_me_entry_quality_source_capture_accounting_v1.sql
--
-- Experiment: ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1
-- Target DB : trad_bot  (RESEARCH schema only; touches no dds.* table)
-- Purpose   : Issue #359 (P0) — source-capture recovery accounting.
--
-- Incident (production read-only audit 2026-12-12 12:05 UTC)
-- -----------------------------------------------------------
--   The durable pipeline cursor of all four variants had advanced to the
--   newest upstream PRE_FILTER_SOURCE event while source_event contained 0
--   rows: events were refused/failed but the transport cursor was ACKed past
--   them SILENTLY (and the Decimal-in-JSONB crash + a drifting prospective
--   boundary turned eligible events into "backfill" refusals after every
--   restart).  Nothing in the database could show WHICH events were lost.
--
-- Fix (this migration)
-- --------------------
--   1. source_disposition — a durable, append-only per-event disposition
--      ledger: every event that is NOT persisted as source_event gets an
--      auditable row (freeze/backfill refusal, invalid row, or a capture
--      failure that is held and retried).  "No silent event loss" becomes a
--      checkable property: an event is either in source_event or in
--      source_disposition.
--   2. runtime_run — one row per runtime process start, carrying the
--      implementation revision and the fix deployment timestamp (needed for
--      the "runtime restart count" monitoring metric and for §7 of the fix).
--
-- Safety
-- ------
--   * Schema-local: research_me_entry_quality_prospective_oos only.
--   * No production table, no scanner, no execution path is touched.
--   * Idempotent: CREATE TABLE IF NOT EXISTS; triggers DROP + CREATE.
--   * Append-only like the other ledgers: only the redelivery-style counters
--     (attempts / last_seen_at) may change on re-delivery.
--   * Point of no return: NONE (new tables only).
--
-- Authorisation
-- -------------
--   Deployment and schema changes require separate owner approval; this
--   migration belongs to the Issue #359 fix release and is applied only to
--   the research schema of the prospective OOS contour.
-- =====================================================================

\set ON_ERROR_STOP on

BEGIN;

SET LOCAL search_path = public;

-- ---------------------------------------------------------------------------
-- 1. source_disposition — durable per-event capture accounting.
-- ---------------------------------------------------------------------------
-- disposition semantics:
--   FREEZE_REFUSED / BACKFILL_REFUSED — terminal frozen-protocol refusal
--       (the event is outside the prospective window by construction; the
--       transport cursor MAY advance past it, and this row is the evidence).
--   INVALID_ROW — terminal: the upstream row can never be parsed/validated.
--   PERSIST_FAILED / DISTRIBUTE_FAILED / POLL_FAILED — RETRYABLE capture
--       failure: the transport cursor is HELD (never advanced past the
--       event) and the failure is retried; this row keeps the diagnosable
--       error state until the event is finally accounted for.
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.source_disposition (
    disposition_key text PRIMARY KEY,
    event_key text NOT NULL DEFAULT '',
    source_event_key text,
    source_identity text NOT NULL DEFAULT '',
    symbol text NOT NULL DEFAULT '',
    signal_time timestamptz,
    captured_at timestamptz,
    disposition text NOT NULL,
    reason text NOT NULL DEFAULT '',
    error_type text,
    error_detail text,
    retryable boolean NOT NULL DEFAULT FALSE,
    attempts integer NOT NULL DEFAULT 1,
    source_lineage jsonb NOT NULL DEFAULT '{}'::jsonb,
    recorded_at timestamptz NOT NULL DEFAULT NOW(),
    last_seen_at timestamptz NOT NULL DEFAULT NOW(),
    CONSTRAINT me_pqo_source_disposition_kind_chk CHECK (disposition IN (
        'FREEZE_REFUSED', 'BACKFILL_REFUSED', 'INVALID_ROW',
        'PERSIST_FAILED', 'DISTRIBUTE_FAILED', 'POLL_FAILED')),
    CONSTRAINT me_pqo_source_disposition_attempts_chk CHECK (attempts >= 1),
    CONSTRAINT me_pqo_source_disposition_retryable_chk CHECK (
        (retryable AND disposition IN
            ('PERSIST_FAILED', 'DISTRIBUTE_FAILED', 'POLL_FAILED'))
        OR (NOT retryable AND disposition NOT IN
            ('PERSIST_FAILED', 'DISTRIBUTE_FAILED', 'POLL_FAILED')))
);

COMMENT ON TABLE research_me_entry_quality_prospective_oos.source_disposition
    IS 'Issue #359: durable per-event source-capture accounting. Every '
       'PRE_FILTER_SOURCE event that is not persisted in source_event is '
       'recorded here with its disposition and reason (no silent event loss). '
       'Terminal refusals may advance the transport cursor; retryable capture '
       'failures hold the cursor and are retried.';
COMMENT ON COLUMN research_me_entry_quality_prospective_oos.source_disposition.disposition_key
    IS 'Deterministic idempotent key: sha256(event_key|disposition|reason|signal_time); '
       're-delivery only bumps attempts / last_seen_at.';
COMMENT ON COLUMN research_me_entry_quality_prospective_oos.source_disposition.retryable
    IS 'TRUE = the transport cursor is held and the event is retried; '
       'FALSE = terminal frozen-protocol disposition.';

CREATE INDEX IF NOT EXISTS idx_me_pqo_source_disposition_kind
    ON research_me_entry_quality_prospective_oos.source_disposition
    (disposition, recorded_at);
CREATE INDEX IF NOT EXISTS idx_me_pqo_source_disposition_signal
    ON research_me_entry_quality_prospective_oos.source_disposition
    (signal_time);

-- Only the redelivery counters may change on re-delivery (mirrors
-- protect_source_snapshot of 098); the first-seen snapshot is immutable.
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_disposition_snapshot()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.disposition_key IS DISTINCT FROM OLD.disposition_key
       OR NEW.event_key IS DISTINCT FROM OLD.event_key
       OR NEW.source_event_key IS DISTINCT FROM OLD.source_event_key
       OR NEW.source_identity IS DISTINCT FROM OLD.source_identity
       OR NEW.symbol IS DISTINCT FROM OLD.symbol
       OR NEW.signal_time IS DISTINCT FROM OLD.signal_time
       OR NEW.captured_at IS DISTINCT FROM OLD.captured_at
       OR NEW.disposition IS DISTINCT FROM OLD.disposition
       OR NEW.reason IS DISTINCT FROM OLD.reason
       OR NEW.error_type IS DISTINCT FROM OLD.error_type
       OR NEW.error_detail IS DISTINCT FROM OLD.error_detail
       OR NEW.retryable IS DISTINCT FROM OLD.retryable
       OR NEW.source_lineage IS DISTINCT FROM OLD.source_lineage
       OR NEW.recorded_at IS DISTINCT FROM OLD.recorded_at
    THEN
        RAISE EXCEPTION 'ME_PQO_DISPOSITION_IMMUTABLE';
    END IF;
    NEW.last_seen_at := NOW();
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_protect_disposition
ON research_me_entry_quality_prospective_oos.source_disposition;
CREATE TRIGGER me_pqo_protect_disposition
BEFORE UPDATE ON research_me_entry_quality_prospective_oos.source_disposition
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_disposition_snapshot();

DROP TRIGGER IF EXISTS me_pqo_guard_disposition_delete
ON research_me_entry_quality_prospective_oos.source_disposition;
CREATE TRIGGER me_pqo_guard_disposition_delete
BEFORE DELETE ON research_me_entry_quality_prospective_oos.source_disposition
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_immutable();

-- ---------------------------------------------------------------------------
-- 2. runtime_run — one row per runtime process start.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS research_me_entry_quality_prospective_oos.runtime_run (
    run_key text PRIMARY KEY,
    started_at timestamptz NOT NULL,
    implementation_revision text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}'::jsonb
);

COMMENT ON TABLE research_me_entry_quality_prospective_oos.runtime_run
    IS 'One row per prospective-OOS runtime process start: implementation '
       'revision + fix deployment timestamp (Issue #359 §7) and the restart '
       'count shown on the Grafana dashboard.';

-- Append-only: a run record is written once and never rewritten.
CREATE OR REPLACE FUNCTION
research_me_entry_quality_prospective_oos.protect_runtime_run()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'ME_PQO_ROW_IMMUTABLE';
END;
$$;

DROP TRIGGER IF EXISTS me_pqo_protect_runtime_run
ON research_me_entry_quality_prospective_oos.runtime_run;
CREATE TRIGGER me_pqo_protect_runtime_run
BEFORE UPDATE OR DELETE ON research_me_entry_quality_prospective_oos.runtime_run
FOR EACH ROW
EXECUTE FUNCTION
research_me_entry_quality_prospective_oos.protect_runtime_run();

COMMIT;
