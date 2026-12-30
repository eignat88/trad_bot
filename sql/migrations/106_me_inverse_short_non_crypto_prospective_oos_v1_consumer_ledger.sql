-- ===========================================================================
-- Issue #373 — ME_INVERSE_SHORT_NON_CRYPTO_PROSPECTIVE_OOS_V1
-- Migration 106: consumer consumption ledger (source delivery & recovery
-- contract, phase05_1_remediation/03 §5).
--
-- The canonical-source consumer (source_reader/source_store) needs a durable
-- consumption ledger for duplicate protection and the consumer-side
-- redelivery counter.  The upstream capture tables stay immutable; this
-- ledger belongs to the CONTOUR schema and is the consumer's own memory.
--
-- PREPARED script — never executed against production in Phase 06.
-- ===========================================================================

CREATE TABLE IF NOT EXISTS
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log (
    id                BIGSERIAL PRIMARY KEY,
    source_event_key  TEXT NOT NULL UNIQUE,
    source_identity   TEXT,
    status            TEXT NOT NULL,
    captured_at       TIMESTAMPTZ,
    signal_time       TIMESTAMPTZ,
    redelivery_count  BIGINT NOT NULL DEFAULT 0,
    first_seen_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    payload           JSONB NOT NULL DEFAULT '{}'::jsonb,

    CONSTRAINT me_isnco_consumer_status_chk
        CHECK (status IN ('DELIVERED', 'QUARANTINED'))
);

-- Idempotency: ON CONFLICT (source_event_key) DO UPDATE redelivery_count+1
-- (source_store.py contract).  Capture-order window scans use captured_at.
CREATE INDEX IF NOT EXISTS me_isnco_consumer_captured_idx
    ON research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log (captured_at);

-- Consumer ledger is mutable ONLY through the consumer's own idempotent
-- upsert (redelivery counter + quarantine status); no other write path.
COMMENT ON TABLE
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log
IS 'ME_INVERSE_SHORT_NON_CRYPTO_OOS_V1 consumer consumption ledger: duplicate protection + consumer-side redelivery_count (contract 03 §5); upstream capture remains immutable.';

-- ---------------------------------------------------------------------------
-- F-07-GRANT closure (Phase 08.1, REM-04): migration 105's
-- ``GRANT SELECT ON ALL TABLES IN SCHEMA`` covers only tables that EXIST at
-- its run time.  Applied in canonical order 104 -> 105 -> 106 this table is
-- created AFTER 105 and therefore stayed ungranted (the Phase 07 PG
-- acceptance noted this as ordering finding F-07-GRANT).  Panel 1304
-- ("Overlap Recovery Events") DOES query this ledger under grafana_reader,
-- so the grants are declared WITH the table and the apply order stops
-- mattering.  Read-only for the reporting role; SELECT+INSERT (+ sequence)
-- for the runtime role — mirroring 105's per-role surface exactly.
-- ---------------------------------------------------------------------------
GRANT SELECT ON
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log
TO grafana_reader;

GRANT SELECT, INSERT ON
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log
TO trad_bot_isnco_oos;

-- F-08-2-001 closure (Phase 08.3 REM-02): the consumer's idempotent upsert
-- (source_store.py:635-647 ``INSERT ... ON CONFLICT (source_event_key) DO
-- UPDATE SET redelivery_count = consumer_event_log.redelivery_count + 1,
-- last_seen_at = NOW()``) needs column-level UPDATE on EXACTLY these two
-- mutable columns.  Identity and immutable event attributes
-- (id, source_event_key, source_identity, status, captured_at, signal_time,
-- first_seen_at, payload) stay read-only for the runtime role; no DELETE,
-- no TRUNCATE, no DDL.  Declared WITH the table so the apply order
-- (104 -> 105 -> 106) never matters (F-07-GRANT closure).
GRANT UPDATE (redelivery_count, last_seen_at) ON
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log
TO trad_bot_isnco_oos;

GRANT USAGE ON SEQUENCE
research_me_inverse_short_non_crypto_prospective_oos.consumer_event_log_id_seq
TO trad_bot_isnco_oos;
