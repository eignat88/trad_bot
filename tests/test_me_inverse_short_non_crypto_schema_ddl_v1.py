"""Issue #373 — STATIC DDL contract tests of the schema migration set.

Verifies, WITHOUT any database, that the prepared artifacts match the
authoritative spec:
  * reports/.../06_database_schema_design.md §4 (tables), §10 (RI), §11;
  * reports/.../phase05_1_remediation/05_funding_identity_resolution.md §1-§3;
  * reports/.../02_existing_components_reuse_matrix.md row 13 (legacy
    funding identity and the backlog period counter are NOT copied).

Files under test (owned by this issue):
  sql/migrations/104_me_inverse_short_non_crypto_prospective_oos_v1.sql
  sql/migrations/105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql
  sql/rollback/104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql
"""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = REPO_ROOT / "sql"
MIGRATIONS_DIR = SQL_DIR / "migrations"
ROLLBACK_DIR = SQL_DIR / "rollback"

MIGRATION_104 = MIGRATIONS_DIR / "104_me_inverse_short_non_crypto_prospective_oos_v1.sql"
MIGRATION_105 = MIGRATIONS_DIR / "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql"
ROLLBACK = ROLLBACK_DIR / "104_105_me_inverse_short_non_crypto_prospective_oos_rollback.sql"

SCHEMA = "research_me_inverse_short_non_crypto_prospective_oos"

# 06 §4 tables (the minimum contract of Issue #373).
REQUIRED_TABLES = (
    "activation",
    "protocol_manifest",
    "source_event",
    "instrument_reference_snapshot",
    "instrument_classification",
    "source_disposition",
    "event_state",
    "admission_decision",
    "position_ledger",
    "close_leg_ledger",
    "virtual_account_balance",
    "execution_observation",
    "exit_eval_cursor",
    "exit_gap_ledger",
    "funding_obligation",
    "funding_settlement",
    "funding_settlement_audit",
    "runtime_recovery",
    "equity_snapshot",
    "runtime_health",
    "reader_cursor",
    "source_reconciliation",
)

# Append-only ledgers (hard requirement: BEFORE UPDATE OR DELETE RAISE).
IMMUTABLE_TABLES = (
    "funding_obligation",
    "funding_settlement",
    "funding_settlement_audit",
    "execution_observation",
    "close_leg_ledger",
)

PG_REASON = "TEST_PG_DSN not set - PostgreSQL-backed test skipped (isolated test DB only)"


def _sql104() -> str:
    return MIGRATION_104.read_text(encoding="utf-8")


def _sql105() -> str:
    return MIGRATION_105.read_text(encoding="utf-8")


def _rollback_sql() -> str:
    return ROLLBACK.read_text(encoding="utf-8")


def _table_block(sql: str, table: str) -> str:
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS {SCHEMA}\.{re.escape(table)} \((.*?)\n\);",
        sql,
        re.DOTALL,
    )
    assert match is not None, f"table {table} not found in migration 104"
    return match.group(1)


def _function_body(sql: str, name: str) -> str:
    match = re.search(
        rf"CREATE OR REPLACE FUNCTION\s+{SCHEMA}\.{re.escape(name)}\(\)(.*?)\$\$(.*?)\$\$",
        sql,
        re.DOTALL,
    )
    assert match is not None, f"function {name} not found in migration 104"
    return match.group(2)


def _statements(sql: str) -> list:
    return [s.strip() for s in sql.split(";") if s.strip() and not s.strip().startswith("--")]


# ---------------------------------------------------------------------------
# migration 104 — schema contract
# ---------------------------------------------------------------------------


def test_all_required_tables_present():
    sql = _sql104()
    for table in REQUIRED_TABLES:
        assert re.search(
            rf"CREATE TABLE IF NOT EXISTS {SCHEMA}\.{re.escape(table)} \(", sql
        ), f"missing table {SCHEMA}.{table}"


def test_schema_name_matches_shared_protocol_constant():
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.protocol import SCHEMA_NAME

    assert SCHEMA_NAME == SCHEMA
    assert f"CREATE SCHEMA IF NOT EXISTS {SCHEMA};" in _sql104()


def test_funding_business_key_unique_on_both_funding_tables():
    """R3 / REM-04: UNIQUE (position_key, funding_timestamp) on BOTH tables."""
    sql = _sql104()
    for table in ("funding_obligation", "funding_settlement"):
        block = _table_block(sql, table)
        assert re.search(
            r"UNIQUE \(position_key, funding_timestamp\)", block
        ), f"{table} lacks the (position_key, funding_timestamp) business key"
        assert "CONSTRAINT me_isnco_funding_" in block


def test_funding_obligation_mandatory_fields():
    block = _table_block(_sql104(), "funding_obligation")
    for column in (
        "instrument_id",
        "funding_timestamp",
        "funding_rate",
        "rate_observed_at",
        "rate_source",
        "processed_at",
        "amount",
        "notional_basis",
        "settlement_status",
        "accounting_model_version",
    ):
        assert re.search(rf"\b{column}\b", block), f"funding_obligation missing {column}"
    # unknown rate stays UNRESOLVED with NULL amount — never a zero default
    assert "settlement_status = 'UNRESOLVED'" in block
    assert "amount IS NULL" in block
    # one permitted lifecycle vocabulary
    assert "'PENDING','SETTLED','UNRESOLVED'" in block


def test_no_legacy_period_counter_or_legacy_identity():
    sql = _sql104().lower()
    assert "periods_charged" not in sql, "legacy backlog period counter copied (forbidden)"
    # the legacy 102 identity key must not appear on any funding table
    for table in ("funding_obligation", "funding_settlement"):
        block = _table_block(_sql104(), table).lower()
        assert "execution_cycle_id" not in block
        assert "observed_at" not in block.replace("rate_observed_at", "")


def test_immutability_triggers_present():
    sql = _sql104()
    for table in IMMUTABLE_TABLES:
        trigger = re.search(
            rf"CREATE TRIGGER me_isnco_protect_{re.escape(table)}\s+"
            rf"BEFORE UPDATE OR DELETE\s+ON {SCHEMA}\.{re.escape(table)}\s+"
            rf"FOR EACH ROW\s+EXECUTE FUNCTION\s+{SCHEMA}\.(\w+)\(\)",
            sql,
        )
        assert trigger is not None, f"missing append-only trigger on {table}"
        body = _function_body(sql, trigger.group(1))
        assert "RAISE EXCEPTION" in body, f"trigger function of {table} does not RAISE"
    # the obligation guard additionally enforces the PENDING -> SETTLED-only
    # state machine (the single permitted update of the atomic posting)
    obligation_body = _function_body(sql, "protect_funding_obligation")
    assert "'ME_ISNCO_FUNDING_OBLIGATION_IMMUTABLE'" in obligation_body
    assert "OLD.settlement_status = 'PENDING'" in obligation_body


def test_atomic_posting_semantics_documented():
    sql = _sql104()
    assert "ATOMIC POSTING" in sql
    assert "ON CONFLICT DO NOTHING" in sql  # idempotent recovery (properties 4/5)
    assert "signed balance delta" in sql
    assert "funding_settlement_audit" in sql


def test_reader_cursor_columns_exact():
    block = _table_block(_sql104(), "reader_cursor")
    assert re.search(r"cursor_name\s+text\s+PRIMARY KEY", block)
    assert re.search(r"captured_at\s+timestamptz", block)
    assert re.search(r"source_event_key\s+text", block)
    assert re.search(r"updated_at\s+timestamptz", block)


def test_source_reconciliation_contract():
    block = _table_block(_sql104(), "source_reconciliation")
    assert re.search(r"id\s+bigserial\s+PRIMARY KEY", block)
    for column in ("checked_at", "window_start", "window_end", "verdict",
                   "events_expected", "events_seen", "detail"):
        assert re.search(rf"\b{column}\b", block), f"source_reconciliation missing {column}"
    assert "IN ('PASS','DRIFT','GAP_UNRECOVERED','PENDING')" in block
    assert re.search(r"events_expected\s+bigint", block)
    assert re.search(r"events_seen\s+bigint", block)


def test_referential_integrity_summary():
    sql = _sql104()
    # 06 §10: all FKs stay INSIDE the experiment schema
    fk_targets = re.findall(r"REFERENCES\s+([\w\.]+)\s*\(", sql)
    assert fk_targets, "no foreign keys found"
    for target in fk_targets:
        assert target.startswith(f"{SCHEMA}."), f"FK escapes the experiment schema: {target}"
    assert re.search(r"REFERENCES\s+" + SCHEMA + r"\.position_ledger", sql)
    assert re.search(r"REFERENCES\s+" + SCHEMA + r"\.source_event", sql)
    assert re.search(r"REFERENCES\s+" + SCHEMA + r"\.funding_obligation", sql)
    assert re.search(r"REFERENCES\s+" + SCHEMA + r"\.instrument_reference_snapshot", sql)


def test_migration_104_is_transactional_and_idempotent():
    sql = _sql104()
    assert sql.lstrip().startswith("--")  # header first
    assert "\nBEGIN;" in sql and "\nCOMMIT;" in sql  # ONE transaction (06 §8.4)
    assert "CREATE SCHEMA IF NOT EXISTS" in sql
    assert sql.count("CREATE TABLE IF NOT EXISTS") == len(REQUIRED_TABLES)
    assert "DROP TRIGGER IF EXISTS" in sql  # re-applicable triggers


def test_no_production_dsn_in_any_sql_artifact():
    pattern = re.compile(r"(postgresql://|postgres://|password\s*=|pwd\s*=)", re.IGNORECASE)
    for folder in (MIGRATIONS_DIR, ROLLBACK_DIR):
        for sql_file in sorted(folder.glob("*.sql")):
            match = pattern.search(sql_file.read_text(encoding="utf-8"))
            assert match is None, f"{sql_file.name} embeds a DSN/credential fragment"


# ---------------------------------------------------------------------------
# migration 105 — least-privilege grants
# ---------------------------------------------------------------------------


def test_grants_grafana_reader_select_only():
    sql = _sql105()
    assert re.search(r"GRANT SELECT ON ALL TABLES IN SCHEMA\s+" + SCHEMA + r"\s+TO grafana_reader", sql)
    for statement in _statements(sql):
        compact = " ".join(statement.split())
        if "grafana_reader" not in compact or not compact.startswith("GRANT"):
            continue
        assert compact.startswith(("GRANT SELECT", "GRANT USAGE")), (
            f"grafana_reader got a non-SELECT grant: {compact[:120]}"
        )
        assert not re.search(r"\b(INSERT|UPDATE|DELETE|TRUNCATE)\b", compact.split(" TO ")[0]), (
            f"grafana_reader grant is not read-only: {compact[:120]}"
        )


def test_grants_revoke_public_and_least_privilege_runtime():
    sql = _sql105()
    # PUBLIC loses everything on schema / tables / sequences
    assert "REVOKE ALL ON SCHEMA" in sql and "FROM PUBLIC" in sql
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA" in sql
    assert "REVOKE ALL ON ALL SEQUENCES IN SCHEMA" in sql
    # runtime: INSERT + SELECT only, plus column-level UPDATE where state
    # machines require it; NEVER DELETE / TRUNCATE
    assert re.search(
        r"GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA\s+" + SCHEMA + r"\s+TO trad_bot_isnco_oos",
        sql,
    )
    assert "GRANT UPDATE (settlement_status)" in sql  # obligation state machine
    assert "GRANT USAGE ON ALL SEQUENCES IN SCHEMA" in sql
    assert "GRANT ALL" not in sql
    assert not re.search(r"GRANT[^;]*\bDELETE\b", sql)
    assert not re.search(r"GRANT[^;]*\bTRUNCATE\b", sql)


def test_grants_file_is_prepared_not_executed():
    sql = _sql105()
    upper = sql.upper()
    assert "PREPARED" in upper
    assert "NOT EXECUTED AGAINST PRODUCTION" in upper


# ---------------------------------------------------------------------------
# rollback script
# ---------------------------------------------------------------------------


def test_rollback_covers_both_migrations():
    sql = _rollback_sql()
    assert "104_me_inverse_short_non_crypto_prospective_oos_v1.sql" in sql
    assert "105_me_inverse_short_non_crypto_prospective_oos_v1_grants.sql" in sql
    # revokes happen WHILE the relations exist (R2-F06 lesson), then the
    # full schema rollback of 104 (06 §8.4)
    assert "REVOKE ALL ON SCHEMA" in sql
    assert "REVOKE ALL ON ALL TABLES IN SCHEMA" in sql
    assert re.search(r"DROP SCHEMA IF EXISTS\s+" + SCHEMA, sql)
    assert "\nBEGIN;" in sql and "\nCOMMIT;" in sql
    assert "PREPARED" in sql.upper()
