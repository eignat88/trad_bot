"""Shared test support for the ME entry-quality prospective OOS v1 suite.

Contains:

* PostgreSQL probe + scratch-database helpers (skip-if-unavailable pattern:
  when no PostgreSQL is reachable the DB tests are SKIPPED with a clear
  reason, never failed);
* :class:`InMemoryRepository` — a dict-backed reference implementation of the
  ``persistence.Repository`` contract, storing ROWS (not live objects) so a
  test restart is a real round-trip through the persisted-row mapping.

Research-only.  This module is test infrastructure; it never touches any
production schema.
"""
from __future__ import annotations

import datetime as dt
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pytest

from app.research.me_entry_quality_prospective_oos_v1.constants import (
    INITIAL_BALANCE,
    VARIANT_IDS,
)
from app.research.me_entry_quality_prospective_oos_v1.diagnostics import Diagnostics
from app.research.me_entry_quality_prospective_oos_v1.features import FeatureSnapshot
from app.research.me_entry_quality_prospective_oos_v1.observation_capture import (
    ExecutionObservation,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    SQL_STATEMENTS,
    VariantRows,
    admission_decision_row,
    build_variant_state,
    close_leg_row,
    diagnostic_row,
    event_state_for_decision,
    feature_snapshot_row,
    position_row,
    protocol_manifest_row,
    source_event_row,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    AdmissionRecord,
    CloseLeg,
    Position,
    VariantState,
)
from app.research.me_entry_quality_prospective_oos_v1.source import SourceEvent

REPO_ROOT = Path(__file__).resolve().parents[1]
# 098 creates the schema; 099 is the authorised correction that makes
# position_ledger.funding_paid a SIGNED cash flow (the frozen runtime books
# negative funding for SHORTs that receive it).
MIGRATION_PATHS = (
    REPO_ROOT / "sql" / "migrations" / "098_me_entry_quality_prospective_oos_v1.sql",
    REPO_ROOT / "sql" / "migrations"
    / "099_me_entry_quality_prospective_oos_funding_signed_v1.sql",
    REPO_ROOT / "sql" / "migrations"
    / "100_me_entry_quality_source_capture_accounting_v1.sql",
    REPO_ROOT / "sql" / "migrations"
    / "101_me_entry_quality_exit_path_integrity_v1.sql",
    # PR #371 R1 — durable, retention-free funding settlement storage.
    REPO_ROOT / "sql" / "migrations"
    / "102_me_entry_quality_funding_settlement_durable_v1.sql",
)

PG_HOST = os.environ.get("ME_PQO_TEST_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("ME_PQO_TEST_PORT", "5455"))
PG_USER = os.environ.get("ME_PQO_TEST_USER", "postgres")
PG_MAINT_DB = os.environ.get("ME_PQO_TEST_MAINT_DB", "postgres")


def admin_dsn(dbname: str = PG_MAINT_DB) -> str:
    return (f"host={PG_HOST} port={PG_PORT} dbname={dbname} "
            f"user={PG_USER} connect_timeout=5")


def pg_probe() -> tuple[bool, str]:
    """Try to reach the configured test PostgreSQL.  Never raises."""
    try:
        import psycopg2
    except Exception as exc:  # noqa: BLE001
        return False, f"psycopg2 unavailable: {exc}"
    try:
        conn = psycopg2.connect(admin_dsn())
        conn.close()
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return (False,
                f"PostgreSQL unreachable at {PG_HOST}:{PG_PORT} "
                f"({type(exc).__name__}: {exc}) — DB tests are skipped; "
                f"start the throwaway cluster under var\\_pqo_pgcheck "
                f"(_pg_binaries\\bin) to run them")


PG_AVAILABLE, PG_SKIP_REASON = pg_probe()
requires_pg = pytest.mark.skipif(not PG_AVAILABLE, reason=PG_SKIP_REASON)


@contextmanager
def scratch_database(prefix: str = "me_pqo_it") -> Iterator[str]:
    """Own scratch database with migrations 098+099 applied; dropped after."""
    import psycopg2
    name = f"{prefix}_{uuid4().hex[:10]}"
    conn = psycopg2.connect(admin_dsn())
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    conn.close()
    try:
        conn = psycopg2.connect(admin_dsn(name))
        conn.autocommit = True
        with conn.cursor() as cur:
            for path in MIGRATION_PATHS:
                sql = "\n".join(
                    line for line in path.read_text(encoding="utf-8").splitlines()
                    if not line.lstrip().startswith("\\"))   # psql meta-commands
                cur.execute(sql)
        conn.close()
        yield admin_dsn(name)
    finally:
        conn = psycopg2.connect(admin_dsn())
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()", (name,))
            cur.execute(f'DROP DATABASE IF EXISTS "{name}"')
        conn.close()


# ---------------------------------------------------------------------------
# InMemoryRepository — dict-backed reference implementation (rows, not refs)
# ---------------------------------------------------------------------------

class _InMemoryReadOnly:
    def __init__(self, repo: "InMemoryRepository"):
        self.repo = repo

    def connect(self):
        return self

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def ping(self) -> dict[str, Any]:
        return {"reachable": True, "detail": "in-memory"}

    def activation_row(self, experiment_id: str | None = None) -> dict[str, Any] | None:
        row = self.repo.activation
        return dict(row) if row else None

    def manifest_row(self, fingerprint: str | None = None) -> dict[str, Any] | None:
        rows = list(self.repo.manifest_rows.values())
        if fingerprint is not None:
            row = self.repo.manifest_rows.get(fingerprint)
            return dict(row) if row else None
        return dict(rows[-1]) if rows else None

    def query(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        params = tuple(params or ())
        vid = params[0] if params else None
        if sql == SQL_STATEMENTS["select_positions"]:
            return [dict(r) for r in self.repo.position_rows.values()
                    if r["variant_id"] == vid]
        if sql == SQL_STATEMENTS["select_close_legs"]:
            keys = {k for k, r in self.repo.position_rows.items()
                    if r["variant_id"] == vid}
            return [dict(r) for r in self.repo.leg_rows
                    if r["position_key"] in keys]
        if sql == SQL_STATEMENTS["select_virtual_balance"]:
            row = self.repo.balance_rows.get(vid)
            return [{"balance": row[0], "updated_at": row[1]}] if row else []
        if sql == SQL_STATEMENTS["select_admission_decisions"]:
            return [dict(r) for r in self.repo.admission_rows
                    if r["variant_id"] == vid]
        if sql == SQL_STATEMENTS["select_event_states"]:
            return [dict(r) for r in self.repo.event_state_rows.values()
                    if r["variant_id"] == vid]
        if sql == SQL_STATEMENTS["select_activation"]:
            return [dict(self.repo.activation)] if self.repo.activation else []
        raise AssertionError(f"unexpected read SQL in test double: {sql[:60]}")

    def open_position_count(self, variant_id: str) -> int:
        return sum(1 for r in self.repo.position_rows.values()
                   if r["variant_id"] == variant_id and r["status"] == "OPEN")

    def last_decision_at(self, variant_id: str):
        rows = [r for r in self.repo.admission_rows if r["variant_id"] == variant_id]
        return max((r["decided_at"] for r in rows), default=None)

    def missing_objects(self) -> dict[str, list[str]]:
        return {"tables": [], "functions": []}


class InMemoryRepository:
    """Row-store emulation of :class:`persistence.Repository` for tests.

    Every write stores the mapped ROW (via the same pure mappers the real
    repository uses), so :meth:`load_variant_state` is exercised through the
    exact persisted-row reconstruction path.  ``transaction()`` snapshots
    the row stores and restores them on failure — the same all-or-nothing
    guarantee the SQL transaction gives.
    """

    def __init__(self) -> None:
        self.source_event_rows: dict[str, dict[str, Any]] = {}
        self.feature_rows: list[dict[str, Any]] = []
        self.admission_rows: list[dict[str, Any]] = []
        self.position_rows: dict[str, dict[str, Any]] = {}
        self.leg_rows: list[dict[str, Any]] = []
        self.balance_rows: dict[str, tuple[float, dt.datetime]] = {}
        self.observation_rows: list[dict[str, Any]] = []
        self.funding_settlement_rows: list[dict[str, Any]] = []
        self.diagnostic_rows: list[dict[str, Any]] = []
        self.event_state_rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.manifest_rows: dict[str, dict[str, Any]] = {}
        self.disposition_rows: dict[str, dict[str, Any]] = {}
        self.runtime_run_rows: list[dict[str, Any]] = []
        self.cursors: dict[str, str] = {}
        self.exit_cursor_rows: dict[str, dict[str, Any]] = {}
        self.activation: dict[str, Any] | None = None
        self.fail_next_write = False
        self.commits = 0

    # -- lifecycle -------------------------------------------------------
    def connect(self):
        return self

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def readonly(self) -> _InMemoryReadOnly:
        return _InMemoryReadOnly(self)

    @contextmanager
    def transaction(self) -> Iterator["InMemoryRepository"]:
        import copy
        snapshot = copy.deepcopy({
            "source": self.source_event_rows, "feature": self.feature_rows,
            "admission": self.admission_rows, "pos": self.position_rows,
            "legs": self.leg_rows, "bal": self.balance_rows,
            "obs": self.observation_rows, "diag": self.diagnostic_rows,
            "funding": self.funding_settlement_rows,
            "state": self.event_state_rows, "man": self.manifest_rows,
            "disp": self.disposition_rows, "runs": self.runtime_run_rows,
            "cursors": self.cursors,
            "exit_cursors": self.exit_cursor_rows,
        })
        try:
            yield self
            if self.fail_next_write:
                self.fail_next_write = False
                raise RuntimeError("injected transaction failure")
        except BaseException:
            self.source_event_rows = snapshot["source"]
            self.feature_rows = snapshot["feature"]
            self.admission_rows = snapshot["admission"]
            self.position_rows = snapshot["pos"]
            self.leg_rows = snapshot["legs"]
            self.balance_rows = snapshot["bal"]
            self.observation_rows = snapshot["obs"]
            self.diagnostic_rows = snapshot["diag"]
            self.funding_settlement_rows = snapshot["funding"]
            self.event_state_rows = snapshot["state"]
            self.manifest_rows = snapshot["man"]
            self.disposition_rows = snapshot["disp"]
            self.runtime_run_rows = snapshot["runs"]
            self.cursors = snapshot["cursors"]
            self.exit_cursor_rows = snapshot["exit_cursors"]
            raise
        else:
            self.commits += 1

    # -- writes ----------------------------------------------------------
    def upsert_source_event(self, ev: SourceEvent) -> bool:
        row = source_event_row(ev)
        key = row["source_event_key"]
        if key in self.source_event_rows:
            self.source_event_rows[key]["redelivery_count"] += 1
            return False
        self.source_event_rows[key] = row
        return True

    def insert_feature_snapshot(self, snapshot: FeatureSnapshot, *,
                                source_event_key: str, variant_id: str,
                                computed_at: dt.datetime | None = None) -> None:
        self.feature_rows.append(feature_snapshot_row(
            snapshot, source_event_key=source_event_key, variant_id=variant_id,
            computed_at=computed_at))

    def insert_admission_decision(self, rec: AdmissionRecord) -> None:
        self.admission_rows.append(admission_decision_row(rec))

    def insert_position(self, pos: Position) -> bool:
        key = pos.position_key
        if key in self.position_rows:
            return False
        self.position_rows[key] = position_row(pos)
        return True

    def update_position(self, pos: Position) -> None:
        self.position_rows[pos.position_key] = position_row(pos)

    def insert_close_leg(self, position_key: str, leg: CloseLeg) -> bool:
        row = close_leg_row(position_key, leg)
        for existing in self.leg_rows:
            if (existing["position_key"] == row["position_key"]
                    and existing["leg_seq"] == row["leg_seq"]):
                return False
        self.leg_rows.append(row)
        return True

    def upsert_virtual_balance(self, variant_id: str, balance: float,
                               as_of: dt.datetime) -> None:
        self.balance_rows[variant_id] = (float(balance), as_of)

    def insert_execution_observation(self, obs: ExecutionObservation) -> None:
        from app.research.me_entry_quality_prospective_oos_v1.persistence import (
            execution_observation_row,
        )
        self.observation_rows.append(execution_observation_row(obs))

    def insert_funding_settlement(self, obs: ExecutionObservation) -> None:
        """Durable retention-free settlement copy (migration 102, R1/G02).

        Mirrors the SQL natural key (execution_cycle_id, observed_at): a
        redelivered settlement with the SAME payload is idempotent, never
        duplicated; a CONFLICTING payload on the same key raises
        PersistenceError exactly like the real Repository (ON CONFLICT
        DO NOTHING may never silently drop a different settlement).
        """
        from app.research.me_entry_quality_prospective_oos_v1.persistence import (
            PersistenceError,
            funding_settlement_row,
        )
        row = funding_settlement_row(obs)
        key = (row["execution_cycle_id"], row["observed_at"])
        for existing in self.funding_settlement_rows:
            if (existing["execution_cycle_id"], existing["observed_at"]) == key:
                if (existing["position_key"] != row["position_key"]
                        or existing["variant_id"] != row["variant_id"]
                        or float(existing["amount"]) != float(row["amount"])
                        or int(existing["periods_charged"])
                        != row["periods_charged"]):
                    raise PersistenceError(
                        "funding settlement conflicts with an existing "
                        "durable row")
                return
        self.funding_settlement_rows.append(row)

    def insert_diagnostic(self, source_event_key: str, variant_id: str,
                          captured_at: dt.datetime, diag: Diagnostics) -> None:
        self.diagnostic_rows.append(diagnostic_row(
            source_event_key, variant_id, captured_at, diag))

    def upsert_event_state(self, variant_id: str, source_event_key: str,
                           state: str, last_attempt_no: int = 0) -> None:
        key = (variant_id, source_event_key)
        existing = self.event_state_rows.get(key)
        if existing is not None and str(existing["state"]).startswith("TERMINAL") \
                and existing["state"] != state:
            raise RuntimeError("ME_PQO_TERMINAL_STATE_FROZEN")
        self.event_state_rows[key] = {
            "variant_id": variant_id, "source_event_key": source_event_key,
            "state": state, "last_attempt_no": int(last_attempt_no),
        }

    def insert_protocol_manifest(self, manifest: dict[str, Any]) -> bool:
        row = protocol_manifest_row(manifest)
        if row["fingerprint"] in self.manifest_rows:
            return False
        self.manifest_rows[row["fingerprint"]] = row
        return True

    # -- exit candle walk cursor (migration 101) --------------------------
    def upsert_exit_cursor(self, position_key: str, *, symbol: str,
                           variant_id: str, next_open_ms: int,
                           cursor_provenance: str = "WALK",
                           bars_evaluated_total: int = 0,
                           gap_state: str = "NONE",
                           gap_start_ms: int | None = None,
                           gap_end_ms: int | None = None,
                           gap_first_seen_at: dt.datetime | None = None) -> None:
        self.exit_cursor_rows[position_key] = {
            "position_key": position_key, "symbol": symbol,
            "variant_id": variant_id, "next_open_ms": int(next_open_ms),
            "cursor_provenance": cursor_provenance,
            "bars_evaluated_total": int(bars_evaluated_total),
            "gap_state": gap_state,
            "gap_start_ms": gap_start_ms, "gap_end_ms": gap_end_ms,
            "gap_first_seen_at": gap_first_seen_at,
        }

    def get_exit_cursor(self, position_key: str) -> dict[str, Any] | None:
        row = self.exit_cursor_rows.get(position_key)
        return dict(row) if row is not None else None

    # -- cursor ----------------------------------------------------------
    def save_pipeline_cursor(self, variant_id: str, cursor: str) -> None:
        self.cursors[variant_id] = cursor

    def load_pipeline_cursor(self, variant_id: str) -> str | None:
        return self.cursors.get(variant_id)

    def load_pipeline_cursors(self) -> dict[str, str | None]:
        return {v: self.cursors.get(v) for v in VARIANT_IDS}

    # -- source-capture accounting (Issue #359 contract) ------------------
    def upsert_source_disposition(self, rec) -> bool:
        from app.research.me_entry_quality_prospective_oos_v1.persistence import (
            source_disposition_row,
        )
        row = source_disposition_row(rec)
        key = row["disposition_key"]
        existing = self.disposition_rows.get(key)
        if existing is not None:
            existing["attempts"] += 1
            return False
        self.disposition_rows[key] = row
        return True

    def accounted_source_cursors(self) -> list[str]:
        from app.research.me_entry_quality_prospective_oos_v1.persistence import (
            _cursor_ts_text,
            cursor_sort_key,
        )
        out = []
        for row in self.source_event_rows.values():
            out.append(
                f"{_cursor_ts_text(row['captured_at'])}|{row['source_identity']}")
        for row in self.disposition_rows.values():
            if row.get("event_key") and row.get("captured_at") is not None:
                out.append(
                    f"{_cursor_ts_text(row['captured_at'])}|{row['event_key']}")
        return sorted(set(out), key=cursor_sort_key)

    def max_accounted_source_cursor(self) -> str | None:
        cursors = self.accounted_source_cursors()
        return cursors[-1] if cursors else None

    def register_runtime_run(self, run_key: str, started_at: dt.datetime,
                             implementation_revision: str,
                             detail=None) -> bool:
        self.runtime_run_rows.append({
            "run_key": run_key, "started_at": started_at,
            "implementation_revision": implementation_revision,
            "detail": dict(detail or {}),
        })
        return True

    def runtime_runs(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.runtime_run_rows]

    # -- reads -----------------------------------------------------------
    def decided_keys(self, variant_id: str) -> set[str]:
        return {r["source_event_key"] for r in self.admission_rows
                if r["variant_id"] == variant_id}

    def ingested_keys(self) -> set[str]:
        return set(self.source_event_rows)

    def load_variant_state(self, variant_id: str) -> VariantState:
        rows = VariantRows(
            variant_id=variant_id,
            balance_row=(
                {"balance": self.balance_rows[variant_id][0],
                 "updated_at": self.balance_rows[variant_id][1]}
                if variant_id in self.balance_rows else None),
            positions=[dict(r) for r in self.position_rows.values()
                       if r["variant_id"] == variant_id],
            close_legs=[dict(r) for r in self.leg_rows],
            admissions=[dict(r) for r in self.admission_rows
                        if r["variant_id"] == variant_id],
            event_states=[dict(r) for r in self.event_state_rows.values()
                          if r["variant_id"] == variant_id],
            source_events=[dict(r) for r in self.source_event_rows.values()],
            funding_settlements=[dict(r) for r in self.observation_rows
                                 if r.get("variant_id") == variant_id],
        )
        return build_variant_state(rows)


def set_activation(repo: InMemoryRepository, status: str,
                   freeze_ts: dt.datetime | None = None) -> None:
    """Simulate the ADMINISTRATIVE contour writing the activation row.

    Only tests (and the administrative contour, outside this codebase) ever
    call this — the runtime contour cannot.
    """
    repo.activation = {
        "experiment_id": "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1",
        "status": status, "freeze_ts": freeze_ts,
    }


def event_state_for(status: str, reason: str = "") -> str:
    return event_state_for_decision(status, reason)


def initial_balance() -> float:
    return INITIAL_BALANCE
