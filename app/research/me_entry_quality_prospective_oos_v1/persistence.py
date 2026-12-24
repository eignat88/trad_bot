"""PostgreSQL persistence for the prospective OOS (migration 098 schema).

Research-only storage.  Every statement is FULLY schema-qualified with
``constants.SCHEMA`` (``research_me_entry_quality_prospective_oos``) and is
parameterised — no value is ever interpolated into SQL text.  The generic
table names (``activation``, ``source_event``) exist in OTHER research
schemas too, so this module never relies on ``search_path``.

Design rules:

* **One transaction per source-event decision** — :meth:`Repository.transaction`
  groups every write that belongs to one decision so a partial write cannot
  occur (all-or-nothing).
* **Idempotent redelivery** — ``source_event`` upserts bump
  ``redelivery_count`` only; the first-seen ``source_payload`` is preserved
  verbatim (mirrors the SQL immutability triggers in 098).
* **Append-only ledgers** — feature snapshots, admission decisions, close
  legs, execution observations, diagnostics and the protocol manifest are
  inserted once and never rewritten (the 098 triggers enforce it).
* **READ_ONLY reporting** — :meth:`Repository.readonly` opens a SEPARATE
  connection with ``default_transaction_read_only=on``; every
  reporting/monitoring query must go through it (it also refuses any
  non-SELECT statement in code).
* **Restart recovery** — :meth:`Repository.load_variant_state` reconstructs a
  complete :class:`~.runtime.VariantState` from the ledgers without
  re-booking any fee or funding (the cash balance and the funding period
  counters are read back, never recomputed forward).

The pure row-mapper / state-builder functions at the bottom are deliberately
DB-free so the mapping is unit-testable without a live PostgreSQL.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator, Mapping, Sequence

import psycopg2
import psycopg2.extras

from .constants import (
    EXPERIMENT_ID,
    INITIAL_BALANCE,
    SCHEMA,
    STATUS_ENTERED,
    VARIANT_IDS,
)
from .decision_index import PersistedDecisionIndex
from .diagnostics import Diagnostics
from .features import FeatureSnapshot
from .observation_capture import ExecutionObservation
from .runtime import (
    AdmissionRecord,
    CloseLeg,
    Position,
    STATUS_CLOSED,
    STATUS_OPEN,
    VariantState,
    short_geometry,
)
from .source import SourceEvent

#: Reserved ``event_state.source_event_key`` prefix for durable pipeline
#: cursor rows.  Real source-event keys are 64-hex digests, so a
#: ``__CURSOR__:<value>`` key can never collide with a real event.
CURSOR_KEY_PREFIX = "__CURSOR__:"

#: ``execution_observation.source_coverage.kind`` marker for the immutable
#: per-settlement funding evidence (see :func:`funding_settlement_observation`).
FUNDING_SETTLEMENT_KIND = "FUNDING_SETTLEMENT"

_S = SCHEMA  # research_me_entry_quality_prospective_oos

# ---------------------------------------------------------------------------
# SQL statements — every one is schema-qualified and parameterised.
# Exported so tests can assert schema qualification of the whole surface.
# ---------------------------------------------------------------------------
SQL_STATEMENTS: dict[str, str] = {
    "upsert_source_event_insert": f"""
        INSERT INTO {_S}.source_event (
            source_event_key, source_identity, event_key, symbol,
            signal_time, captured_at, received_at, setup_state, scanner,
            source_direction, trade_direction, source_payload,
            redelivery_count, backfill_forbidden
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE
        )
        ON CONFLICT (source_event_key) DO NOTHING
        RETURNING source_event_key
    """,
    "upsert_source_event_redeliver": f"""
        UPDATE {_S}.source_event
           SET redelivery_count = redelivery_count + 1
         WHERE source_event_key = %s
        RETURNING redelivery_count
    """,
    "insert_feature_snapshot": f"""
        INSERT INTO {_S}.feature_snapshot (
            source_event_key, variant_id, feature_version, computed_at,
            decision_time, vwap120_distance_pct, upper_wick_ratio,
            signal_age_sec, window_complete, candle_1m_rows, source_coverage
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_event_key, variant_id, feature_version) DO NOTHING
    """,
    "insert_admission_decision": f"""
        INSERT INTO {_S}.admission_decision (
            source_event_key, variant_id, attempt_no, decided_at,
            decision_time, status, status_reason, guards
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_event_key, variant_id, attempt_no) DO NOTHING
    """,
    "insert_position": f"""
        INSERT INTO {_S}.position_ledger (
            position_key, variant_id, source_event_key, symbol, entered_at,
            deadline_at, status, entry_market_price, entry_price,
            position_size, remaining_size, risk_usdt, balance_before,
            entry_fee, entry_slippage, funding_paid, funding_periods_charged,
            exit_reason, closed_at, net_pnl, protocol_fingerprint,
            entry_price_source
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s, %s, %s
        )
        ON CONFLICT (position_key) DO NOTHING
        RETURNING position_key
    """,
    "update_position": f"""
        UPDATE {_S}.position_ledger
           SET status = %s, remaining_size = %s, funding_paid = %s,
               funding_periods_charged = %s, exit_reason = %s,
               closed_at = %s, net_pnl = %s
         WHERE position_key = %s
    """,
    "insert_close_leg": f"""
        INSERT INTO {_S}.close_leg_ledger (
            position_key, leg_seq, exit_reason, quantity, reference_price,
            fill_price, executed_at, gross_pnl, exit_fee, exit_slippage,
            entry_cost_share, net_pnl
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (position_key, leg_seq) DO NOTHING
        RETURNING position_key
    """,
    "upsert_virtual_balance": f"""
        INSERT INTO {_S}.virtual_balance (variant_id, balance, updated_at)
        VALUES (%s, %s, %s)
        ON CONFLICT (variant_id) DO UPDATE
           SET balance = EXCLUDED.balance
    """,
    "insert_execution_observation": f"""
        INSERT INTO {_S}.execution_observation (
            execution_cycle_id, observed_at, received_at, decision_at,
            symbol, observed_market_price, mark_price, price_source, ohlcv,
            funding_rate, funding_observed_at, source_coverage,
            source_event_key, position_key, variant_id,
            protocol_fingerprint, captured_at
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
        )
    """,
    # Durable, retention-free funding evidence (migration 102 / PR #371 R1).
    # Written in the SAME transaction as insert_execution_observation so the
    # lifetime funding history can never depend on the 90-day retention of
    # execution_observation.  ON CONFLICT keeps a redelivered settlement
    # idempotent (natural key = execution_cycle_id + observed_at) and the
    # RETURNING clause turns a conflicting payload into a DETECTED no-op:
    # insert_funding_settlement compares it against select_funding_settlement
    # and raises instead of silently dropping a different settlement (G02).
    "insert_funding_settlement": f"""
        INSERT INTO {_S}.funding_settlement (
            position_key, variant_id, execution_cycle_id, observed_at,
            captured_at, amount, periods_charged, funding_rate,
            protocol_fingerprint
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s, %s
        )
        ON CONFLICT (execution_cycle_id, observed_at) DO NOTHING
        RETURNING funding_settlement_id
    """,
    "select_funding_settlement": f"""
        SELECT position_key, variant_id, amount, periods_charged,
               captured_at, funding_rate
          FROM {_S}.funding_settlement
         WHERE execution_cycle_id = %s AND observed_at = %s
    """,
    "insert_diagnostic": f"""
        INSERT INTO {_S}.diagnostic_feature (
            source_event_key, variant_id, captured_at, delta_ratio_5m,
            open_interest, rsi_14, atr_normalized_vwap, price_extension_pct,
            market_regime, asset_class, trading_session
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (source_event_key, variant_id) DO NOTHING
    """,
    "upsert_event_state": f"""
        INSERT INTO {_S}.event_state (
            variant_id, source_event_key, state, last_attempt_no
        ) VALUES (%s, %s, %s, %s)
        ON CONFLICT (variant_id, source_event_key) DO UPDATE
           SET state = EXCLUDED.state,
               last_attempt_no = GREATEST(
                   {_S}.event_state.last_attempt_no, EXCLUDED.last_attempt_no),
               updated_at = NOW()
         WHERE {_S}.event_state.state NOT LIKE 'TERMINAL%%'
            OR {_S}.event_state.state = EXCLUDED.state
    """,
    "delete_event_state": f"""
        DELETE FROM {_S}.event_state
         WHERE variant_id = %s AND source_event_key = %s
    """,
    # -- exit candle walk cursor (migration 101; durable, п.4.9) ----------
    "upsert_exit_cursor": f"""
        INSERT INTO {_S}.exit_eval_cursor (
            position_key, symbol, variant_id, next_open_ms,
            cursor_provenance, bars_evaluated_total,
            gap_state, gap_start_ms, gap_end_ms, gap_first_seen_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (position_key) DO UPDATE
           SET next_open_ms = EXCLUDED.next_open_ms,
               cursor_provenance = EXCLUDED.cursor_provenance,
               bars_evaluated_total = EXCLUDED.bars_evaluated_total,
               gap_state = EXCLUDED.gap_state,
               gap_start_ms = EXCLUDED.gap_start_ms,
               gap_end_ms = EXCLUDED.gap_end_ms,
               gap_first_seen_at = EXCLUDED.gap_first_seen_at,
               updated_at = NOW()
    """,
    "select_exit_cursor": f"""
        SELECT position_key, symbol, variant_id, next_open_ms,
               cursor_provenance, bars_evaluated_total,
               gap_state, gap_start_ms, gap_end_ms, gap_first_seen_at,
               updated_at
          FROM {_S}.exit_eval_cursor
         WHERE position_key = %s
    """,
    "insert_protocol_manifest": f"""
        INSERT INTO {_S}.protocol_manifest (
            fingerprint, protocol_version, manifest
        ) VALUES (%s, %s, %s)
        ON CONFLICT (fingerprint) DO NOTHING
        RETURNING fingerprint
    """,
    # -- read surface (also used through the READ_ONLY connection) --------
    "select_source_event": f"""
        SELECT * FROM {_S}.source_event WHERE source_event_key = %s
    """,
    "select_source_events_for_keys": f"""
        SELECT * FROM {_S}.source_event
         WHERE source_event_key IN (
               SELECT jsonb_array_elements_text(%s::jsonb))
    """,
    "select_funding_settlements": f"""
        SELECT position_key, ohlcv, source_coverage
          FROM {_S}.execution_observation
         WHERE variant_id = %s
           AND source_coverage->>'kind' = 'FUNDING_SETTLEMENT'
         ORDER BY observed_at, observation_id
    """,
    "select_feature_snapshots": f"""
        SELECT * FROM {_S}.feature_snapshot WHERE variant_id = %s
    """,
    "select_admission_decisions": f"""
        SELECT * FROM {_S}.admission_decision
         WHERE variant_id = %s
         ORDER BY decided_at, attempt_no
    """,
    "select_positions": f"""
        SELECT * FROM {_S}.position_ledger
         WHERE variant_id = %s
         ORDER BY entered_at, position_key
    """,
    "select_close_legs": f"""
        SELECT l.* FROM {_S}.close_leg_ledger l
        JOIN {_S}.position_ledger p ON p.position_key = l.position_key
         WHERE p.variant_id = %s
         ORDER BY l.position_key, l.leg_seq
    """,
    "select_event_states": f"""
        SELECT * FROM {_S}.event_state
         WHERE variant_id = %s
         ORDER BY source_event_key
    """,
    "select_virtual_balance": f"""
        SELECT balance, updated_at FROM {_S}.virtual_balance
         WHERE variant_id = %s
    """,
    "select_activation": f"""
        SELECT * FROM {_S}.activation WHERE experiment_id = %s
    """,
    "select_protocol_manifest": f"""
        SELECT fingerprint, protocol_version, manifest, created_at
          FROM {_S}.protocol_manifest
         WHERE fingerprint = %s
    """,
    "select_latest_protocol_manifest": f"""
        SELECT fingerprint, protocol_version, manifest, created_at
          FROM {_S}.protocol_manifest
         ORDER BY created_at DESC
         LIMIT 1
    """,
    "count_rows": f"""
        SELECT COUNT(*) AS n FROM {_S}.source_event
    """,
    "select_last_decision_at": f"""
        SELECT MAX(decided_at) AS last_decided_at
          FROM {_S}.admission_decision
         WHERE variant_id = %s
    """,
    "select_open_position_count": f"""
        SELECT COUNT(*) AS n FROM {_S}.position_ledger
         WHERE variant_id = %s AND status = 'OPEN'
    """,
    "select_source_event_count": f"""
        SELECT COUNT(*) AS n FROM {_S}.source_event
    """,
    # -- source-capture accounting (migration 100, Issue #359) -------------
    "upsert_source_disposition": f"""
        INSERT INTO {_S}.source_disposition (
            disposition_key, event_key, source_event_key, source_identity,
            symbol, signal_time, captured_at, disposition, reason,
            error_type, error_detail, retryable, attempts, source_lineage
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s)
        ON CONFLICT (disposition_key) DO UPDATE
           SET attempts = {_S}.source_disposition.attempts + 1,
               last_seen_at = NOW()
        RETURNING attempts
    """,
    "select_source_dispositions": f"""
        SELECT * FROM {_S}.source_disposition ORDER BY recorded_at, disposition_key
    """,
    "select_accounted_source_cursors": f"""
        SELECT captured_at, source_identity AS event_key
          FROM {_S}.source_event
         WHERE source_identity <> ''
        UNION ALL
        SELECT captured_at, event_key
          FROM {_S}.source_disposition
         WHERE event_key <> '' AND captured_at IS NOT NULL
         ORDER BY 1, 2
    """,
    "insert_runtime_run": f"""
        INSERT INTO {_S}.runtime_run (
            run_key, started_at, implementation_revision, detail
        ) VALUES (%s, %s, %s, %s)
        ON CONFLICT (run_key) DO NOTHING
        RETURNING run_key
    """,
    "select_runtime_runs": f"""
        SELECT run_key, started_at, implementation_revision, detail
          FROM {_S}.runtime_run
         ORDER BY started_at, run_key
    """,
    "ping": "SELECT 1",
}

#: Tables created by migrations 098/099/100/101 (used by ``migrate-check``).
EXPECTED_TABLES: tuple[str, ...] = (
    "activation", "source_event", "feature_snapshot", "admission_decision",
    "position_ledger", "close_leg_ledger", "virtual_balance",
    "execution_observation", "diagnostic_feature", "event_state",
    "protocol_manifest", "source_disposition", "runtime_run",
    "exit_eval_cursor",
)

#: Functions created by migrations 098/099/100.
EXPECTED_FUNCTIONS: tuple[str, ...] = (
    "protect_activation", "protect_immutable", "guard_source_event_backfill",
    "protect_source_snapshot", "protect_execution_observation",
    "guard_event_state", "touch_updated_at",
    "protect_disposition_snapshot", "protect_runtime_run",
)


class PersistenceError(RuntimeError):
    """A persistence contract was violated (never a silent partial write)."""


class RecoveryConflictError(PersistenceError):
    """Restart recovery found CONTRADICTORY authoritative records.

    Raised (never auto-repaired) when the position ledger, the durable
    ``TERMINAL_ENTERED`` event state and the ``ENTERED`` admission ledger
    disagree — e.g. a committed position whose durable terminal marker is
    missing, or a ``TERMINAL_ENTERED`` marker without a position.  Recovery
    must fail loudly instead of fabricating state or silently dropping a
    financial record (task ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1).

    Non-authoritative history — contradictory *historical* admission rows
    after an entry (``SYMBOL_REJECTED`` etc.) — is NOT an error here: it is
    recorded in ``VariantState.recovery_state["terminal_conflicts"]`` and
    never applied (see :func:`build_variant_state`).
    """


# ---------------------------------------------------------------------------
# Deterministic JSONB payload encoding (Issue #359 source-capture recovery)
# ---------------------------------------------------------------------------
#
# PostgreSQL ``NUMERIC`` is mapped by psycopg2 to ``decimal.Decimal``.
# ``json.dumps`` (and therefore ``psycopg2.extras.Json`` with its default
# ``dumps``) raises ``TypeError: Object of type Decimal is not JSON
# serializable`` the moment such a value reaches a JSONB payload — that is
# EXACTLY the production failure at ``persistence.upsert_source_event`` (see
# Issue #359).  The encoder below replaces the default with a strict,
# deterministic one:
#
# * ``Decimal`` is emitted as an EXACT JSON number (fixed-point digits are
#   preserved verbatim — no float rounding, no string coercion), so financial
#   values keep full precision and PostgreSQL JSONB stores them as ``numeric``;
# * floats are emitted as their shortest round-trip decimal form;
# * object keys are sorted, so equal payloads always serialise byte-identically
#   (required by the immutable ``source_payload`` lineage guard in 098/100);
# * there is NO silent fallback: a non-finite number or an unsupported type
#   raises :class:`PersistenceError` naming the offending path BEFORE any SQL
#   is sent to the server.
#
# ``datetime``/``date`` values are the one documented type mapping (ISO-8601
# strings); every other type is rejected.


def _encode_json(value: Any, path: str = "$") -> str:
    """Recursive, deterministic JSON text for one payload value."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise PersistenceError(
                f"invalid numeric at {path}: {value!r} is not a finite JSON number")
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value or value == float("inf") or value == float("-inf"):
            raise PersistenceError(
                f"invalid numeric at {path}: {value!r} is not a finite JSON number")
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=True)
    if isinstance(value, (dt.datetime, dt.date)):
        return json.dumps(value.isoformat(), ensure_ascii=True)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(
            _encode_json(v, f"{path}[{i}]") for i, v in enumerate(value)) + "]"
    if isinstance(value, Mapping):
        items = []
        for key in sorted(value.keys()):
            if not isinstance(key, str):
                raise PersistenceError(
                    f"unsupported object key type {type(key).__name__} at {path} "
                    "(JSONB object keys must be strings; no silent coercion)")
            items.append(
                json.dumps(key, ensure_ascii=True) + ":"
                + _encode_json(value[key], f"{path}.{key}"))
        return "{" + ",".join(items) + "}"
    raise PersistenceError(
        f"unsupported type {type(value).__name__} at {path} "
        "(not JSON-serialisable; no silent fallback)")


def json_dumps(value: Any) -> str:
    """Deterministic, lossless JSON text for a JSONB payload.

    See :func:`_encode_json` for the exact rules.  The output is pure ASCII
    and byte-stable for equal inputs (sorted keys, exact ``Decimal`` digits),
    which is what the immutable source-lineage guards compare.
    """
    return _encode_json(value)



# ---------------------------------------------------------------------------
# Param/row helpers (pure)
# ---------------------------------------------------------------------------

def _f(value: Any) -> float:
    """NUMERIC -> float; passthrough for floats/ints."""
    if value is None:
        raise PersistenceError("unexpected NULL numeric")
    if isinstance(value, Decimal):
        return float(value)
    return float(value)


def _canonical_decimal(value: Any) -> Decimal | None:
    """Exact decimal from the canonical string form (H02).

    ``Decimal(str(v))`` never performs float arithmetic: ``0.1`` and
    ``Decimal('0.10')`` normalise to the same numeric value, while a
    genuine divergence like ``Decimal('0.10000000000000001')`` vs
    ``0.1`` stays distinct even though IEEE-754 float equality calls
    them equal (both round to the same double).
    """
    if value is None:
        return None
    return Decimal(str(value))


def _exact_decimal(value: Any) -> Decimal:
    """Exact Decimal straight from the evidence value (I01).

    Never through ``float()``: a digit string from ohlcv is parsed
    verbatim, a float is converted via its shortest round-trip repr —
    the very same text psycopg2 binds — so the runtime row, the SQL
    binding and the mirror row are one numeric value.
    """
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _require_pg_numeric_range(value: Decimal, field: str) -> None:
    """Refuse exponents PostgreSQL rejects with SQLSTATE 22003 (I01).

    Empirically probed on PostgreSQL 17.2: ``1e131071`` OK /
    ``1e131072`` -> 22003 (integer side) and ``1e-16383`` OK /
    ``1e-16384`` -> 22003 (fractional side).  The mapper must fail with
    a clear ``PersistenceError`` instead of letting the driver raise a
    raw database error mid-transaction.
    """
    exponent = value.as_tuple().exponent
    if not isinstance(exponent, int) or exponent > 131071 \
            or exponent < -16383:
        raise PersistenceError(
            f"funding settlement with {field} out of range")


def _fo(value: Any) -> float | None:
    if value is None:
        return None
    return _f(value)


def _dt(value: Any) -> dt.datetime:
    if not isinstance(value, dt.datetime):
        raise PersistenceError(f"expected datetime, got {type(value).__name__}")
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value


def _dt_from_ms(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000.0, tz=dt.timezone.utc)


def _json_params(values: Sequence[Any]) -> tuple[Any, ...]:
    """Wrap mapping/list parameters for JSONB columns.

    Every wrapped payload is serialised EAGERLY with :func:`json_dumps`, so a
    non-serialisable value (``Decimal``-hostile defaults, NaN/Infinity, an
    unknown type) raises :class:`PersistenceError` before any SQL reaches the
    server, and the stored JSON text is deterministic (sorted keys, exact
    decimal digits).  Issue #359: psycopg2's default ``Json`` adapter raised
    ``TypeError`` on ``decimal.Decimal`` mid-statement and lost the event.
    """
    out = []
    for v in values:
        if isinstance(v, (dict, list)):
            json_dumps(v)     # eager validation -> PersistenceError, never TypeError
            out.append(psycopg2.extras.Json(v, dumps=json_dumps))
        else:
            out.append(v)
    return tuple(out)


# ---------------------------------------------------------------------------
# Pure row mappers (the in-memory model -> 098 row contract)
# ---------------------------------------------------------------------------

def source_event_row(ev: SourceEvent) -> dict[str, Any]:
    return {
        "source_event_key": ev.source_event_key,
        "source_identity": ev.source_identity,
        "event_key": ev.event_key,
        "symbol": ev.symbol,
        "signal_time": ev.signal_time,
        "captured_at": ev.captured_at,
        "received_at": ev.received_at,
        "setup_state": ev.setup_state,
        "scanner": ev.scanner,
        "source_direction": ev.source_direction,
        "trade_direction": ev.trade_direction,
        "source_payload": dict(ev.source_payload),
        "redelivery_count": ev.redelivery_count,
        "backfill_forbidden": True,
    }


#: Capture dispositions that hold the transport cursor and are retried
#: (a failed event is NEVER skipped silently).
RETRYABLE_DISPOSITIONS: tuple[str, ...] = (
    "PERSIST_FAILED", "DISTRIBUTE_FAILED", "POLL_FAILED",
)


def disposition_key_for(*, event_key: str, disposition: str, reason: str,
                        signal_time: dt.datetime | None) -> str:
    """Deterministic, idempotent key of one capture disposition.

    The same event refused/failed for the same reason always maps to the
    same key, so a redelivery bumps ``attempts`` instead of duplicating the
    evidence — the frozen source lineage is never polluted.
    """
    ts_text = _cursor_ts_text(signal_time) if signal_time is not None else ""
    blob = f"{event_key or ''}|{disposition}|{reason or ''}|{ts_text}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def source_disposition_row(rec: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise one capture-disposition record into its 100 row shape."""
    disposition = str(rec["disposition"])
    signal_time = rec.get("signal_time")
    event_key = str(rec.get("event_key") or "")
    reason = str(rec.get("reason") or "")
    key = str(rec.get("disposition_key") or disposition_key_for(
        event_key=event_key, disposition=disposition, reason=reason,
        signal_time=signal_time))
    return {
        "disposition_key": key,
        "event_key": event_key,
        "source_event_key": rec.get("source_event_key"),
        "source_identity": str(rec.get("source_identity") or ""),
        "symbol": str(rec.get("symbol") or ""),
        "signal_time": signal_time,
        "captured_at": rec.get("captured_at"),
        "disposition": disposition,
        "reason": reason,
        "error_type": rec.get("error_type"),
        "error_detail": rec.get("error_detail"),
        "retryable": disposition in RETRYABLE_DISPOSITIONS,
        "attempts": 1,
        "source_lineage": dict(rec.get("source_lineage") or {}),
    }


def feature_snapshot_row(snapshot: FeatureSnapshot, *, source_event_key: str,
                         variant_id: str,
                         computed_at: dt.datetime | None = None) -> dict[str, Any]:
    decision_time = _dt_from_ms(snapshot.decision_time_ms)
    return {
        "source_event_key": source_event_key,
        "variant_id": variant_id,
        "feature_version": snapshot.feature_version_key,
        "computed_at": computed_at or decision_time,
        "decision_time": decision_time,
        "vwap120_distance_pct": _fo(snapshot.vwap120_distance_pct.value),
        "upper_wick_ratio": _fo(snapshot.upper_wick_ratio.value),
        "signal_age_sec": float(snapshot.signal_age_sec),
        "window_complete": bool(snapshot.window_complete),
        "candle_1m_rows": int(snapshot.candle_1m_rows),
        "source_coverage": dict(snapshot.source_coverage),
    }


def admission_decision_row(rec: AdmissionRecord) -> dict[str, Any]:
    return {
        "source_event_key": rec.source_event_key,
        "variant_id": rec.variant_id,
        "attempt_no": int(rec.attempt_no),
        "decided_at": rec.decided_at,
        "decision_time": _dt_from_ms(rec.decision_time_ms),
        "status": rec.status,
        "status_reason": rec.status_reason,
        "guards": dict(rec.guards),
    }


def position_row(pos: Position) -> dict[str, Any]:
    """Position -> 098 ``position_ledger`` row.

    ``funding_paid`` is a SIGNED cash flow exactly as booked by the frozen
    ``runtime._settle_funding`` (negative = funding RECEIVED, typical for a
    SHORT in contango).  Since migration 099 the column is unbounded (only
    ``funding_periods_charged >= 0`` remains checked), so the value round
    trips verbatim.  The immutable ``execution_observation`` settlement
    evidence (:func:`funding_settlement_observation`) is retained as a
    per-settlement audit trail, not as the source of truth.
    """
    return {
        "position_key": pos.position_key,
        "variant_id": pos.variant_id,
        "source_event_key": pos.source_event_key,
        "symbol": pos.symbol,
        "entered_at": pos.entered_at,
        "deadline_at": pos.deadline_at,
        "status": pos.status,
        "entry_market_price": pos.entry_market_price,
        "entry_price": pos.entry_price,
        "position_size": pos.position_size,
        "remaining_size": pos.remaining_size,
        "risk_usdt": pos.risk_usdt,
        "balance_before": pos.balance_before,
        "entry_fee": pos.entry_fee,
        "entry_slippage": pos.entry_slippage,
        "funding_paid": float(pos.funding_paid),
        "funding_periods_charged": pos.funding_periods_charged,
        "exit_reason": pos.exit_reason,
        "closed_at": pos.closed_at,
        "net_pnl": pos.net_pnl,
        "protocol_fingerprint": pos.protocol_fingerprint,
        "entry_price_source": pos.entry_price_source,
    }


def close_leg_row(position_key: str, leg: CloseLeg) -> dict[str, Any]:
    return {
        "position_key": position_key,
        "leg_seq": int(leg.leg_seq),
        "exit_reason": leg.exit_reason,
        "quantity": leg.quantity,
        "reference_price": leg.reference_price,
        "fill_price": leg.fill_price,
        "executed_at": leg.executed_at,
        "gross_pnl": leg.gross_pnl,
        "exit_fee": leg.exit_fee,
        "exit_slippage": leg.exit_slippage,
        "entry_cost_share": leg.entry_cost_share,
        "net_pnl": leg.net_pnl,
    }


def execution_observation_row(obs: ExecutionObservation) -> dict[str, Any]:
    return {
        "execution_cycle_id": obs.execution_cycle_id,
        "observed_at": obs.observed_at,
        "received_at": obs.received_at,
        "decision_at": obs.decision_at,
        "symbol": obs.symbol,
        "observed_market_price": _fo(obs.observed_market_price),
        "mark_price": _fo(obs.mark_price),
        "price_source": obs.price_source,
        "ohlcv": dict(obs.ohlcv),
        "funding_rate": _fo(obs.funding_rate),
        "funding_observed_at": obs.funding_observed_at,
        "source_coverage": dict(obs.source_coverage),
        "source_event_key": obs.source_event_key,
        "position_key": obs.position_key,
        "variant_id": obs.variant_id,
        "protocol_fingerprint": obs.protocol_fingerprint,
        "captured_at": obs.captured_at or obs.decision_at,
    }


def funding_settlement_row(obs: ExecutionObservation) -> dict[str, Any]:
    """Durable retention-free settlement row (migration 102 / PR #371 R1).

    Derived from the very same immutable observation the runtime writes in
    the same transaction, so the durable copy can never diverge from the
    execution_observation evidence.  A settlement without an amount or a
    period is not evidence and is refused loudly (the reconciliation in
    panels 310/313/940 fails closed without it).

    G01 (new-writer policy = REJECT, never quarantine): fractional,
    negative and overflow ``funding_periods_charged`` values are refused
    with an explicit ``PersistenceError`` (``int()`` would otherwise
    truncate a fraction silently), and a ``captured_at`` that PRECEDES
    ``observed_at`` is refused as incoherent — knowledge time may never
    precede the economic event, so the point-in-time panels can never
    read a settlement before it was observable.

    I01 (exact financial identity): the amount and the rate are handed
    on as the EXACT validated ``Decimal`` — never converted through
    ``float()`` first, which would discard digits before
    ``_ensure_funding_consistent`` ever compares them (``'0.1'`` and
    ``'0.10000000000000001'`` both became ``0.1``).  The same digits
    reach SQL binding and therefore match the SQL mirror row exactly;
    exponents PostgreSQL rejects with 22003 are refused here with a
    clear ``PersistenceError`` (``out of range``) instead of a raw
    driver error mid-transaction.
    """
    if obs.position_key is None or obs.variant_id is None:
        raise PersistenceError("funding settlement without position identity")
    raw_amount = obs.ohlcv.get("funding_amount")
    if isinstance(raw_amount, bool):
        raise PersistenceError("funding settlement without amount/periods")
    try:
        amount = _exact_decimal(raw_amount)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise PersistenceError(
            "funding settlement without amount/periods") from exc
    raw_periods = obs.ohlcv.get("funding_periods_charged")
    if isinstance(raw_periods, bool):
        raise PersistenceError("funding settlement with invalid periods")
    if isinstance(raw_periods, float):
        # int() would silently truncate 1.5 -> 1: refuse the fraction
        if not math.isfinite(raw_periods) or not raw_periods.is_integer():
            raise PersistenceError(
                "funding settlement with invalid periods")
        periods = int(raw_periods)
    else:
        try:
            periods = int(raw_periods)
        except (TypeError, ValueError, OverflowError) as exc:
            raise PersistenceError(
                "funding settlement without amount/periods") from exc
    if periods < 0 or periods > 2147483647:
        raise PersistenceError("funding settlement with invalid periods")
    # R2-F05: neither NaN nor ±Infinity is evidence of a cash flow (the
    # table CHECK refuses them as well — defence in depth, and the mapper
    # fails with a clear PersistenceError instead of a SQL error).
    if not amount.is_finite():
        raise PersistenceError("funding settlement with non-finite amount")
    _require_pg_numeric_range(amount, "amount")
    rate = None
    if obs.funding_rate is not None:
        try:
            rate = _exact_decimal(obs.funding_rate)
        except (InvalidOperation, ValueError, TypeError) as exc:
            raise PersistenceError(
                "funding settlement with non-finite funding_rate") from exc
        if not rate.is_finite():
            raise PersistenceError(
                "funding settlement with non-finite funding_rate")
        _require_pg_numeric_range(rate, "funding_rate")
    # G04: coherent timestamps — knowledge never precedes the event
    captured = obs.captured_at or obs.decision_at
    if captured is None or captured < obs.observed_at:
        raise PersistenceError(
            "funding settlement with incoherent captured_at")
    return {
        "position_key": obs.position_key,
        "variant_id": obs.variant_id,
        "execution_cycle_id": obs.execution_cycle_id,
        "observed_at": obs.observed_at,
        "captured_at": captured,
        "amount": amount,
        "periods_charged": periods,
        "funding_rate": rate,
        "protocol_fingerprint": obs.protocol_fingerprint,
    }


def diagnostic_row(source_event_key: str, variant_id: str,
                   captured_at: dt.datetime, diag: Diagnostics) -> dict[str, Any]:
    return {
        "source_event_key": source_event_key,
        "variant_id": variant_id,
        "captured_at": captured_at,
        **diag.to_row(),
    }


def protocol_manifest_row(manifest: dict[str, Any]) -> dict[str, Any]:
    fingerprint = manifest.get("protocol_fingerprint")
    if not fingerprint:
        raise PersistenceError("manifest without protocol_fingerprint")
    return {
        "fingerprint": fingerprint,
        "protocol_version": str(manifest.get("protocol_version", "")),
        "manifest": dict(manifest),
    }


def funding_settlement_observation(pos: Position, amount: float, *,
                                   at: dt.datetime, periods_charged: int,
                                   rate: float | None = None
                                   ) -> ExecutionObservation:
    """Immutable per-settlement funding evidence (signed amount).

    Written in the SAME transaction that advances
    ``position_ledger.funding_paid`` / ``funding_periods_charged``.  Since
    migration 099 the ledger column itself stores the signed value verbatim,
    so these rows are the per-settlement audit trail (rate + observation
    time + amount), not the source of truth for ``funding_paid``.
    """
    return ExecutionObservation(
        execution_cycle_id=f"funding:{pos.position_key}:{periods_charged}",
        observed_at=at, received_at=at, decision_at=at, symbol=pos.symbol,
        observed_market_price=None, mark_price=None,
        price_source="FUNDING",
        ohlcv={"funding_amount": float(amount),
               "funding_periods_charged": int(periods_charged)},
        funding_rate=float(rate) if rate is not None else None,
        funding_observed_at=at,
        source_coverage={"kind": FUNDING_SETTLEMENT_KIND},
        source_event_key=pos.source_event_key, position_key=pos.position_key,
        variant_id=pos.variant_id,
        protocol_fingerprint=pos.protocol_fingerprint, captured_at=at)


def funding_evidence_from_rows(rows: Sequence[Mapping[str, Any]]
                               ) -> dict[str, float]:
    """Sum the signed settlement evidence per ``position_key`` (audit helper)."""
    out: dict[str, float] = {}
    for row in rows:
        coverage = row.get("source_coverage") or {}
        if isinstance(coverage, str):
            coverage = json.loads(coverage)
        if coverage.get("kind") != FUNDING_SETTLEMENT_KIND:
            continue
        ohlcv = row.get("ohlcv") or {}
        if isinstance(ohlcv, str):
            ohlcv = json.loads(ohlcv)
        amount = ohlcv.get("funding_amount")
        key = str(row.get("position_key") or "")
        if amount is not None and key:
            out[key] = out.get(key, 0.0) + float(amount)
    return out


# ---------------------------------------------------------------------------
# Pure state reconstruction (rows -> VariantState), shared with reconciliation
# ---------------------------------------------------------------------------

@dataclass
class VariantRows:
    """Everything :meth:`Repository.load_variant_state` reads back."""

    variant_id: str
    balance_row: dict[str, Any] | None = None
    positions: list[dict[str, Any]] = field(default_factory=list)
    close_legs: list[dict[str, Any]] = field(default_factory=list)
    admissions: list[dict[str, Any]] = field(default_factory=list)
    event_states: list[dict[str, Any]] = field(default_factory=list)
    source_events: list[dict[str, Any]] = field(default_factory=list)
    funding_settlements: list[dict[str, Any]] = field(default_factory=list)


def close_leg_from_row(row: Mapping[str, Any]) -> CloseLeg:
    return CloseLeg(
        leg_seq=int(row["leg_seq"]),
        exit_reason=str(row["exit_reason"]),
        quantity=_f(row["quantity"]),
        reference_price=_f(row["reference_price"]),
        fill_price=_f(row["fill_price"]),
        executed_at=_dt(row["executed_at"]),
        gross_pnl=_f(row["gross_pnl"]),
        exit_fee=_f(row["exit_fee"]),
        exit_slippage=_f(row["exit_slippage"]),
        entry_cost_share=_f(row["entry_cost_share"]),
        net_pnl=_f(row["net_pnl"]),
    )


def source_event_from_row(row: Mapping[str, Any]) -> SourceEvent:
    payload = row.get("source_payload") or {}
    if isinstance(payload, str):
        payload = json.loads(payload)
    return SourceEvent(
        source_event_key=str(row["source_event_key"]),
        source_identity=str(row["source_identity"]),
        event_key=str(row["event_key"]),
        symbol=str(row["symbol"]),
        signal_time=_dt(row["signal_time"]),
        captured_at=_dt(row["captured_at"]),
        received_at=_dt(row["received_at"]),
        setup_state=str(row.get("setup_state") or "SETUP_READY"),
        scanner=str(row.get("scanner") or ""),
        source_direction=str(row.get("source_direction") or ""),
        trade_direction=str(row.get("trade_direction") or ""),
        source_payload=dict(payload),
        redelivery_count=int(row.get("redelivery_count") or 0),
    )


def position_from_row(row: Mapping[str, Any],
                      legs: Sequence[CloseLeg] = ()) -> Position:
    entry_price = _f(row["entry_price"])
    stop, tp1, tp2, tp3 = short_geometry(entry_price)
    legs = list(legs)
    return Position(
        position_key=str(row["position_key"]),
        source_event_key=str(row["source_event_key"]),
        variant_id=str(row["variant_id"]),
        symbol=str(row["symbol"]),
        entered_at=_dt(row["entered_at"]),
        deadline_at=_dt(row["deadline_at"]),
        entry_market_price=_f(row["entry_market_price"]),
        entry_price=entry_price,
        stop_price=stop, tp1=tp1, tp2=tp2, tp3=tp3,
        position_size=_f(row["position_size"]),
        remaining_size=_f(row["remaining_size"]),
        risk_usdt=_f(row["risk_usdt"]),
        balance_before=_f(row["balance_before"]),
        entry_fee=_f(row["entry_fee"]),
        entry_slippage=_f(row["entry_slippage"]),
        entry_price_source=str(row["entry_price_source"]),
        protocol_fingerprint=str(row.get("protocol_fingerprint") or ""),
        status=str(row["status"]),
        closed_at=_dt(row["closed_at"]) if row.get("closed_at") else None,
        exit_reason=str(row.get("exit_reason") or ""),
        net_pnl=_fo(row.get("net_pnl")),
        gross_pnl=sum(l.gross_pnl for l in legs),
        funding_paid=_f(row.get("funding_paid") or 0.0),
        funding_periods_charged=int(row.get("funding_periods_charged") or 0),
        legs=legs,
    )


def balance_from_positions(positions: Sequence[Position],
                           initial_balance: float = INITIAL_BALANCE) -> float:
    """The exact virtual-balance cash identity, rebuilt from the ledgers.

    Cash flows only: entry costs at entry, leg proceeds at each leg and
    settled funding at settlement — never recomputed PnL.
    """
    balance = float(initial_balance)
    for p in positions:
        balance -= (p.entry_fee + p.entry_slippage)
        for leg in p.legs:
            balance += leg.gross_pnl - leg.exit_fee - leg.exit_slippage
        balance -= p.funding_paid
    return balance


#: event_state.state -> the in-memory terminal marker recorded by the runtime.
TERMINAL_STATE_TO_STATUS = {
    "TERMINAL_ENTERED": "ENTERED",
    "TERMINAL_FILTER_REJECTED": "FILTER_REJECTED",
    "TERMINAL_SOURCE_BLOCKED": "SOURCE_BLOCKED",
    "TERMINAL_EXPIRED": "EXPIRED",
    "TERMINAL_REJECTED": "SYMBOL_REJECTED",
}

#: runtime decision status -> event_state.state.
STATUS_TO_EVENT_STATE = {
    "ENTERED": "TERMINAL_ENTERED",
    "FILTER_REJECTED": "TERMINAL_FILTER_REJECTED",
    "EXPIRED": "TERMINAL_EXPIRED",
    "SOURCE_BLOCKED": "PENDING",          # retryable until TTL
    "CAPACITY_PENDING": "PENDING",
    "CAPACITY_REJECTED": "TERMINAL_REJECTED",
    "SYMBOL_REJECTED": "TERMINAL_REJECTED",
}


def event_state_for_decision(status: str, status_reason: str = "") -> str:
    """Map one admission outcome to its durable ``event_state`` machine state."""
    if status == "SOURCE_BLOCKED" and status_reason == "ENTRY_TTL":
        # SOURCE_BLOCKED at the TTL boundary is terminal.
        return "TERMINAL_SOURCE_BLOCKED"
    return STATUS_TO_EVENT_STATE.get(status, "PENDING")


def is_cursor_key(source_event_key: str) -> bool:
    return source_event_key.startswith(CURSOR_KEY_PREFIX)


# ---------------------------------------------------------------------------
# Transport-cursor helpers (pure).  A composite cursor is
# ``<iso-8601 capture ts>|<upstream event key>``; line/index cursors are
# plain digits (InMemory/JSONL transports).  Both are totally ordered by
# :func:`cursor_sort_key`.
# ---------------------------------------------------------------------------

def _cursor_ts_text(value: dt.datetime) -> str:
    """Canonical cursor timestamp text (UTC, ``isoformat``).

    Always ``+00:00``-normalised: PostgreSQL hands timestamps back in the
    session timezone, and the same instant must produce the SAME cursor text
    whether it was written from a captured event or read back from a ledger.
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).isoformat()


def parse_composite_cursor(cursor: str) -> tuple[dt.datetime, str] | None:
    """Split a composite cursor; ``None`` when the format is different."""
    ts_text, sep, key = cursor.partition("|")
    if not sep:
        return None
    try:
        parsed = dt.datetime.fromisoformat(ts_text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed, key


def cursor_sort_key(cursor: str) -> tuple[int, dt.datetime, int, str]:
    """Total order over every cursor format this pipeline persists.

    Digits (line cursors) order numerically first; composite
    ``ts|event_key`` cursors order by (timestamp, event key) — the SAME
    total order the SQL transport boundary uses, so equal timestamps with
    different event keys can never be skipped.
    """
    if cursor.isdigit():
        return (0, dt.datetime.min.replace(tzinfo=dt.timezone.utc),
                int(cursor), "")
    parsed = parse_composite_cursor(cursor)
    if parsed is not None:
        return (1, parsed[0], 0, parsed[1])
    return (2, dt.datetime.min.replace(tzinfo=dt.timezone.utc), 0, cursor)


def source_event_cursor(ev: SourceEvent) -> str:
    """The composite transport cursor of one persisted source event.

    Valid for transport rows whose upstream ``event_key`` is kept verbatim as
    ``source_identity`` (the ``DatabaseTransport`` contract).
    """
    return f"{_cursor_ts_text(ev.captured_at)}|{ev.source_identity}"


def build_variant_state(rows: VariantRows, *,
                        authoritative: bool | None = None,
                        recent_decisions_limit: int | None = None) -> VariantState:
    """Rebuild a :class:`VariantState` from persisted rows — NO re-booking.

    * balance comes from ``virtual_balance`` (or the exact cash identity when
      no balance row exists yet);
    * ``funding_periods_charged`` is read back, so a later funding settlement
      resumes at the first UNCHARGED period — funding is never charged twice;
    * entry fees / slippage are already reflected in the stored balance and
      are never subtracted again;
    * stop / TP levels are a pure function of ``entry_price`` and are
      recomputed with the frozen :func:`short_geometry`;
    * terminal decisions are restored into ``state.terminal`` so a
      redelivered event can NEVER create a second position (exactly-once).

    ``authoritative`` (review D-3) controls the rule-7 consistency check:
    ``True`` = recovery-grade load — the check RUNS even if a ledger came
    back empty (an empty authoritative ledger with positions is itself a
    conflict); ``False`` = pure projection (``reconcile()`` — never checks);
    ``None`` (default) = infer from ledger presence, which is what direct
    test callers get.  ``load_variant_state`` passes ``True``.
    """
    legs_by_position: dict[str, list[CloseLeg]] = {}
    for row in rows.close_legs:
        legs_by_position.setdefault(str(row["position_key"]), []).append(
            close_leg_from_row(row))
    for legs in legs_by_position.values():
        legs.sort(key=lambda l: l.leg_seq)

    # funding_paid is restored VERBATIM (signed) since migration 099; the
    # settlement evidence rows are retained for audit/cross-checking only.
    positions = [
        position_from_row(row, legs_by_position.get(str(row["position_key"]), ()))
        for row in rows.positions
    ]

    if rows.balance_row is not None and rows.balance_row.get("balance") is not None:
        balance = _f(rows.balance_row["balance"])
    else:
        balance = balance_from_positions(positions)

    state = VariantState(variant_id=rows.variant_id, balance=balance)
    state.positions = positions
    for p in positions:
        if p.status == STATUS_OPEN:
            state.open_by_symbol[p.symbol] = p.position_key
        # The committed entry is the position entry instant (the runtime
        # resets it to entered_at when the position closes).
        prev = state.last_committed_entry.get(p.symbol)
        if prev is None or p.entered_at > prev:
            state.last_committed_entry[p.symbol] = p.entered_at

    # attempts: max over the persisted decision ledger and event_state.
    for row in rows.admissions:
        key = str(row["source_event_key"])
        n = int(row["attempt_no"])
        if n > state.attempts.get(key, 0):
            state.attempts[key] = n

    for row in rows.event_states:
        key = str(row["source_event_key"])
        if is_cursor_key(key):
            continue
        st = str(row["state"])
        n = int(row.get("last_attempt_no") or 0)
        if n > state.attempts.get(key, 0):
            state.attempts[key] = n
        if st.startswith("TERMINAL"):
            state.terminal[key] = TERMINAL_STATE_TO_STATUS.get(st, st)

    # Pending events: PENDING rows joined back to the captured source events.
    pending_keys = {
        str(r["source_event_key"]) for r in rows.event_states
        if not is_cursor_key(str(r["source_event_key"]))
        and str(r["state"]) == "PENDING"
    }
    for row in rows.source_events:
        ev = source_event_from_row(row)
        if ev.source_event_key in pending_keys and \
                ev.source_event_key not in state.terminal:
            state.pending[ev.source_event_key] = ev

    # RC2 repair (ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1):
    # a durable TERMINAL_ENTERED is AUTHORITATIVE.  Contradictory admission
    # rows recorded AFTER the entry (production: 78 post-ENTERED
    # SYMBOL_REJECTED / SYMBOL_ALREADY_OPEN rows over 41 event keys) are
    # surfaced in ``recovery_state["terminal_conflicts"]`` for monitoring
    # but NEVER applied to ``state.terminal`` — the event stays ENTERED and
    # is never re-admitted.  For every other terminal outcome the last
    # admission status remains more specific than the generic event_state
    # mapping (e.g. SYMBOL_REJECTED vs CAPACITY_REJECTED) — unchanged.
    #
    # attempt_no is a PER-KEY counter (runtime._record), so "after the
    # entry" must be judged per key — never against a variant-global max
    # (review D-1: a global max silently drops contradictions of keys that
    # entered at a low attempt while another key entered at a high one).
    entered_attempt_by_key: dict[str, int] = {}
    for r in rows.admissions:
        if str(r["status"]) == STATUS_ENTERED:
            k = str(r["source_event_key"])
            entered_attempt_by_key[k] = max(
                entered_attempt_by_key.get(k, 0), int(r["attempt_no"]))
    terminal_conflicts: list[dict[str, Any]] = []
    for row in rows.admissions:
        key = str(row["source_event_key"])
        status = str(row["status"])
        attempt = int(row["attempt_no"])
        if state.terminal.get(key) == STATUS_ENTERED:
            if (status != STATUS_ENTERED
                    and attempt > entered_attempt_by_key.get(key, 0)):
                terminal_conflicts.append({
                    "variant_id": str(row["variant_id"]),
                    "source_event_key": key,
                    "attempt_no": attempt,
                    "decided_at": _dt(row["decided_at"]).isoformat(),
                    "status": status,
                    "status_reason": str(row.get("status_reason") or ""),
                    "authoritative": "TERMINAL_ENTERED",
                })
            continue
        if key in state.terminal and status in (
                "SYMBOL_REJECTED", "CAPACITY_REJECTED",
                "FILTER_REJECTED", "EXPIRED"):
            state.terminal[key] = status
    if terminal_conflicts:
        state.recovery_state["terminal_conflicts"] = terminal_conflicts

    # Validate all rows, but optionally retain only recent objects.
    decision_records = (
        AdmissionRecord(
            source_event_key=str(r["source_event_key"]),
            variant_id=str(r["variant_id"]),
            attempt_no=int(r["attempt_no"]),
            decided_at=_dt(r["decided_at"]),
            decision_time_ms=int(_dt(r["decision_time"]).timestamp() * 1000),
            status=str(r["status"]),
            status_reason=str(r.get("status_reason") or ""),
            guards=dict(r.get("guards") or {}),
            feature_snapshot=None,
        )
        for r in rows.admissions
    )
    if recent_decisions_limit is None:
        state.decisions = list(decision_records)
    else:
        state.decisions = list(
            deque(decision_records, maxlen=recent_decisions_limit)
        )

    # Rule 7 — AUTHORITATIVE consistency: the position ledger, the durable
    # TERMINAL_ENTERED marker and the ENTERED admission ledger must agree.
    # Every position is written in the SAME transaction as its ENTERED
    # admission and its TERMINAL_ENTERED event_state, so a disagreement can
    # only mean a partially applied entry — which can never be safely
    # reconstructed (double-entry or lost-money risk).  Recovery then FAILS
    # LOUDLY (RecoveryConflictError) instead of fabricating state; the
    # administrative contour decides what to do (never this function).
    #
    # The check runs only when the caller actually LOADED the authoritative
    # ledgers: ``reconcile()`` passes a partial VariantRows (positions and
    # balance only) for a pure financial projection and is not a recovery.
    # An explicit ``authoritative`` argument overrides the inference
    # (review D-3): recovery-grade loads always check, projections never do.
    run_authoritative_checks = (
        bool(rows.admissions or rows.event_states)
        if authoritative is None else authoritative)
    if run_authoritative_checks:
        entered_state_keys = {
            str(r["source_event_key"]) for r in rows.event_states
            if not is_cursor_key(str(r["source_event_key"]))
            and str(r["state"]) == "TERMINAL_ENTERED"
        }
        entered_admission_keys = {
            str(r["source_event_key"]) for r in rows.admissions
            if str(r["status"]) == STATUS_ENTERED
        }
        position_keys = {p.source_event_key for p in positions}
        problems: list[str] = []
        for key in sorted(position_keys - entered_state_keys):
            problems.append(
                f"position without durable TERMINAL_ENTERED (event {key})")
        for key in sorted(entered_state_keys - position_keys):
            problems.append(
                f"durable TERMINAL_ENTERED without a position (event {key})")
        for key in sorted(entered_admission_keys - position_keys):
            problems.append(
                f"ENTERED admission without a position (event {key})")
        for key in sorted(position_keys - entered_admission_keys):
            problems.append(
                f"position without an ENTERED admission (event {key})")
        if problems:
            raise RecoveryConflictError(
                f"recovery conflict for variant {rows.variant_id}: "
                + "; ".join(problems))
    return state


# ---------------------------------------------------------------------------
# READ_ONLY reporting connection
# ---------------------------------------------------------------------------

class ReadOnlyConnection:
    """A separate, read-only connection for reporting / monitoring.

    Enforced twice: PostgreSQL opens the session with
    ``default_transaction_read_only=on`` and the wrapper refuses any
    statement that is not a read.
    """

    _READ_PREFIXES = ("select", "with", "show", "explain")

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn = None

    # -- lifecycle -------------------------------------------------------
    def connect(self) -> "ReadOnlyConnection":
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(
                self._dsn, options="-c default_transaction_read_only=on")
            self._conn.autocommit = True
        return self

    def close(self) -> None:
        if self._conn is not None and not self._conn.closed:
            self._conn.close()
        self._conn = None

    def __enter__(self) -> "ReadOnlyConnection":
        return self.connect()

    def __exit__(self, *exc) -> None:
        self.close()

    # -- queries ---------------------------------------------------------
    def query(self, sql: str, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        if not sql.strip().lower().startswith(self._READ_PREFIXES):
            raise PersistenceError("READ_ONLY connection refuses non-read SQL")
        self.connect()
        with self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, _json_params(tuple(params or ())))
            if cur.description is None:
                return []
            return [dict(r) for r in cur.fetchall()]

    def scalar(self, sql: str, params: Sequence[Any] | None = None) -> Any:
        rows = self.query(sql, params)
        if not rows:
            return None
        return next(iter(rows[0].values()))

    def ping(self) -> dict[str, Any]:
        try:
            self.scalar(SQL_STATEMENTS["ping"])
            return {"reachable": True, "detail": "ok"}
        except Exception as exc:  # noqa: BLE001
            return {"reachable": False, "detail": f"{type(exc).__name__}: {exc}"}

    # -- reporting helpers ----------------------------------------------
    def activation_row(self, experiment_id: str = EXPERIMENT_ID) -> dict[str, Any] | None:
        rows = self.query(SQL_STATEMENTS["select_activation"], (experiment_id,))
        return rows[0] if rows else None

    def manifest_row(self, fingerprint: str | None = None) -> dict[str, Any] | None:
        if fingerprint is None:
            rows = self.query(SQL_STATEMENTS["select_latest_protocol_manifest"])
        else:
            rows = self.query(SQL_STATEMENTS["select_protocol_manifest"], (fingerprint,))
        return rows[0] if rows else None

    def table_count(self, table: str) -> int:
        if table not in EXPECTED_TABLES:
            raise PersistenceError(f"unknown table {table!r}")
        # Table name comes from the fixed EXPECTED_TABLES allow-list only.
        sql = f"SELECT COUNT(*) AS n FROM {_S}.{table}"
        return int(self.scalar(sql) or 0)

    def last_decision_at(self, variant_id: str) -> dt.datetime | None:
        rows = self.query(SQL_STATEMENTS["select_last_decision_at"], (variant_id,))
        value = rows[0]["last_decided_at"] if rows else None
        return _dt(value) if value else None

    def open_position_count(self, variant_id: str) -> int:
        rows = self.query(SQL_STATEMENTS["select_open_position_count"], (variant_id,))
        return int(rows[0]["n"]) if rows else 0

    def missing_objects(self) -> dict[str, list[str]]:
        """Which 098 objects are absent (used by ``migrate-check``)."""
        tables = {
            r["table_name"] for r in self.query(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s", (_S,))
        }
        funcs = {
            r["proname"] for r in self.query(
                "SELECT proname FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = %s", (_S,))
        }
        return {
            "tables": sorted(t for t in EXPECTED_TABLES if t not in tables),
            "functions": sorted(f for f in EXPECTED_FUNCTIONS if f not in funcs),
        }


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------

class Repository:
    """Maps the in-memory models onto the 098 schema (write + recovery).

    Usage::

        with Repository(dsn) as repo:
            with repo.transaction():
                repo.upsert_source_event(ev)
                ...
    """

    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn = None
        self._tx_depth = 0

    # -- lifecycle -------------------------------------------------------
    def connect(self) -> "Repository":
        if self._conn is None or self._conn.closed:
            self._conn = psycopg2.connect(self._dsn)
            self._conn.autocommit = False
        return self

    def close(self) -> None:
        if self._conn is not None and not self._conn.closed:
            try:
                self._conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            self._conn.close()
        self._conn = None

    def __enter__(self) -> "Repository":
        return self.connect()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def readonly(self) -> ReadOnlyConnection:
        """A SEPARATE read-only connection for reporting / monitoring."""
        return ReadOnlyConnection(self._dsn).connect()

    @contextmanager
    def transaction(self) -> Iterator["Repository"]:
        """Group every write of ONE source-event decision atomically."""
        self.connect()
        self._tx_depth += 1
        try:
            yield self
        except BaseException:
            self._tx_depth -= 1
            if self._tx_depth == 0:
                self._conn.rollback()
            raise
        else:
            self._tx_depth -= 1
            if self._tx_depth == 0:
                self._conn.commit()

    def _execute(self, name: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        sql = SQL_STATEMENTS[name]
        self.connect()
        with self._conn.cursor(
                cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, _json_params(tuple(params)))
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
        if self._tx_depth == 0:
            self._conn.commit()
        return rows

    # -- writes ----------------------------------------------------------
    def upsert_source_event(self, ev: SourceEvent) -> bool:
        """Idempotent ingest.  Returns True when the event is NEW.

        A redelivery only increments ``redelivery_count``; the first-seen
        ``source_payload`` stays byte-identical (098 triggers enforce it).
        """
        row = source_event_row(ev)
        inserted = self._execute("upsert_source_event_insert", (
            row["source_event_key"], row["source_identity"], row["event_key"],
            row["symbol"], row["signal_time"], row["captured_at"],
            row["received_at"], row["setup_state"], row["scanner"],
            row["source_direction"], row["trade_direction"],
            row["source_payload"], row["redelivery_count"],
        ))
        if inserted:
            return True
        self._execute("upsert_source_event_redeliver", (row["source_event_key"],))
        return False

    def insert_feature_snapshot(self, snapshot: FeatureSnapshot, *,
                                source_event_key: str, variant_id: str,
                                computed_at: dt.datetime | None = None) -> None:
        row = feature_snapshot_row(
            snapshot, source_event_key=source_event_key, variant_id=variant_id,
            computed_at=computed_at)
        self._execute("insert_feature_snapshot", (
            row["source_event_key"], row["variant_id"], row["feature_version"],
            row["computed_at"], row["decision_time"],
            row["vwap120_distance_pct"], row["upper_wick_ratio"],
            row["signal_age_sec"], row["window_complete"],
            row["candle_1m_rows"], row["source_coverage"],
        ))

    def insert_admission_decision(self, rec: AdmissionRecord) -> None:
        row = admission_decision_row(rec)
        self._execute("insert_admission_decision", (
            row["source_event_key"], row["variant_id"], row["attempt_no"],
            row["decided_at"], row["decision_time"], row["status"],
            row["status_reason"], row["guards"],
        ))

    def insert_position(self, pos: Position) -> bool:
        """Insert-if-absent (exactly-once per position_key).  True when NEW."""
        row = position_row(pos)
        inserted = self._execute("insert_position", (
            row["position_key"], row["variant_id"], row["source_event_key"],
            row["symbol"], row["entered_at"], row["deadline_at"], row["status"],
            row["entry_market_price"], row["entry_price"], row["position_size"],
            row["remaining_size"], row["risk_usdt"], row["balance_before"],
            row["entry_fee"], row["entry_slippage"], row["funding_paid"],
            row["funding_periods_charged"], row["exit_reason"], row["closed_at"],
            row["net_pnl"], row["protocol_fingerprint"], row["entry_price_source"],
        ))
        return bool(inserted)

    def update_position(self, pos: Position) -> None:
        """Advance the natural lifecycle fields (close, funding, remaining)."""
        row = position_row(pos)
        self._execute("update_position", (
            row["status"], row["remaining_size"], row["funding_paid"],
            row["funding_periods_charged"], row["exit_reason"],
            row["closed_at"], row["net_pnl"], row["position_key"],
        ))

    def insert_close_leg(self, position_key: str, leg: CloseLeg) -> bool:
        """Append one immutable close leg.  True when the leg is NEW."""
        row = close_leg_row(position_key, leg)
        inserted = self._execute("insert_close_leg", (
            row["position_key"], row["leg_seq"], row["exit_reason"],
            row["quantity"], row["reference_price"], row["fill_price"],
            row["executed_at"], row["gross_pnl"], row["exit_fee"],
            row["exit_slippage"], row["entry_cost_share"], row["net_pnl"],
        ))
        return bool(inserted)

    def upsert_virtual_balance(self, variant_id: str, balance: float,
                               as_of: dt.datetime) -> None:
        self._execute("upsert_virtual_balance", (variant_id, float(balance), as_of))

    def insert_execution_observation(self, obs: ExecutionObservation) -> None:
        row = execution_observation_row(obs)
        self._execute("insert_execution_observation", (
            row["execution_cycle_id"], row["observed_at"], row["received_at"],
            row["decision_at"], row["symbol"], row["observed_market_price"],
            row["mark_price"], row["price_source"], row["ohlcv"],
            row["funding_rate"], row["funding_observed_at"],
            row["source_coverage"], row["source_event_key"], row["position_key"],
            row["variant_id"], row["protocol_fingerprint"], row["captured_at"],
        ))

    def insert_funding_settlement(self, obs: ExecutionObservation) -> None:
        """Persist the durable retention-free copy of one settlement (102).

        Called in the SAME transaction as :meth:`insert_execution_observation`
        so the lifetime funding history survives the execution_observation
        retention purge (PR #371 R1).

        G02 conflict contract (new-writer policy = REJECT, never
        quarantine): an EXACT redelivery of the same payload is idempotent;
        a CONFLICTING durable payload on the same natural key raises
        ``PersistenceError`` and aborts the whole settlement transaction —
        ``ON CONFLICT DO NOTHING`` may never silently drop a different
        settlement.  The pre-SELECT keeps the common case cheap; the
        ``RETURNING`` re-read closes the race with a concurrent writer.
        """
        row = funding_settlement_row(obs)
        params = (
            row["position_key"], row["variant_id"], row["execution_cycle_id"],
            row["observed_at"], row["captured_at"], row["amount"],
            row["periods_charged"], row["funding_rate"],
            row["protocol_fingerprint"],
        )
        existing = self._execute(
            "select_funding_settlement",
            (row["execution_cycle_id"], row["observed_at"]))
        if existing:
            self._ensure_funding_consistent(existing[0], row)
            return
        inserted = self._execute("insert_funding_settlement", params)
        if not inserted:
            # a concurrent writer won the natural key between the SELECT
            # and the INSERT — re-read and compare, never accept blindly
            existing = self._execute(
                "select_funding_settlement",
                (row["execution_cycle_id"], row["observed_at"]))
            if existing:
                self._ensure_funding_consistent(existing[0], row)

    @staticmethod
    def _ensure_funding_consistent(existing: dict[str, Any],
                                   row: dict[str, Any]) -> None:
        """Canonical payload of an existing durable settlement (G02 + H02).

        First-evidence policy (H02, identical to the mirror and the
        backfill): the FIRST persisted row is canonical — its
        ``captured_at`` (the point-in-time availability) and its
        ``funding_rate`` are never rewritten by a later delivery, and
        any divergence raises instead of being accepted silently.
        Amounts and rates compare EXACTLY through their canonical
        decimal string form (:func:`_canonical_decimal`) — never through
        lossy IEEE-754 float equality.
        """
        if (existing["position_key"] != row["position_key"]
                or existing["variant_id"] != row["variant_id"]
                or _canonical_decimal(existing["amount"])
                != _canonical_decimal(row["amount"])
                or int(existing["periods_charged"]) != row["periods_charged"]
                or existing["captured_at"] != row["captured_at"]
                or _canonical_decimal(existing["funding_rate"])
                != _canonical_decimal(row["funding_rate"])):
            raise PersistenceError(
                "funding settlement conflicts with an existing durable row")

    def insert_diagnostic(self, source_event_key: str, variant_id: str,
                          captured_at: dt.datetime, diag: Diagnostics) -> None:
        row = diagnostic_row(source_event_key, variant_id, captured_at, diag)
        self._execute("insert_diagnostic", (
            row["source_event_key"], row["variant_id"], row["captured_at"],
            row["delta_ratio_5m"], row["open_interest"], row["rsi_14"],
            row["atr_normalized_vwap"], row["price_extension_pct"],
            row["market_regime"], row["asset_class"], row["trading_session"],
        ))

    def upsert_event_state(self, variant_id: str, source_event_key: str,
                           state: str, last_attempt_no: int = 0) -> None:
        """Advance the per-variant admission state machine.

        A TERMINAL_* state is frozen (the 098 trigger + this upsert's WHERE
        clause both refuse a transition away from it).
        """
        self._execute("upsert_event_state", (
            variant_id, source_event_key, state, int(last_attempt_no)))

    # -- exit candle walk cursor (migration 101; durable) -----------------
    def upsert_exit_cursor(self, position_key: str, *, symbol: str,
                           variant_id: str, next_open_ms: int,
                           cursor_provenance: str = "WALK",
                           bars_evaluated_total: int = 0,
                           gap_state: str = "NONE",
                           gap_start_ms: int | None = None,
                           gap_end_ms: int | None = None,
                           gap_first_seen_at: dt.datetime | None = None
                           ) -> None:
        """Persist the exit-walk cursor (п.4.9).

        The cursor marks the open of the next 1-minute candle to walk; it is
        written AFTER the legs of the bars behind it (a crash in between only
        replays those bars, which is idempotent through the frozen stage
        guards — never the other way around).
        """
        self._execute("upsert_exit_cursor", (
            position_key, symbol, variant_id, int(next_open_ms),
            cursor_provenance, int(bars_evaluated_total), gap_state,
            gap_start_ms, gap_end_ms, gap_first_seen_at))

    def get_exit_cursor(self, position_key: str) -> dict[str, Any] | None:
        rows = self._execute("select_exit_cursor", (position_key,))
        return rows[0] if rows else None

    def insert_protocol_manifest(self, manifest: dict[str, Any]) -> bool:
        row = protocol_manifest_row(manifest)
        inserted = self._execute("insert_protocol_manifest", (
            row["fingerprint"], row["protocol_version"], row["manifest"],
        ))
        return bool(inserted)

    # -- durable pipeline cursor (event_state sentinel rows) -------------
    def save_pipeline_cursor(self, variant_id: str, cursor: str) -> None:
        """Persist the last ACKED transport cursor for one variant.

        Stored as an ``event_state`` sentinel row (``__CURSOR__:<value>``);
        real source-event keys are 64-hex digests so no collision is
        possible.  The replace (delete old + upsert new) is ONE transaction:
        a crash can never leave a variant without its cursor row, and a
        failure can never half-advance the cursor.
        """
        key = CURSOR_KEY_PREFIX + cursor
        with self.transaction():
            self._delete_cursor_rows(variant_id, keep=key)
            self._execute("upsert_event_state", (variant_id, key, "PENDING", 0))

    def _delete_cursor_rows(self, variant_id: str, keep: str | None = None) -> None:
        self.connect()
        with self._conn.cursor() as cur:
            cur.execute(
                f"DELETE FROM {_S}.event_state "
                "WHERE variant_id = %s AND source_event_key LIKE %s "
                "AND source_event_key <> %s",
                (variant_id, CURSOR_KEY_PREFIX + "%", keep or ""))
        if self._tx_depth == 0:
            self._conn.commit()

    def load_pipeline_cursor(self, variant_id: str) -> str | None:
        rows = self._execute_read("select_event_states", (variant_id,))
        cursors = [
            str(r["source_event_key"])[len(CURSOR_KEY_PREFIX):]
            for r in rows if is_cursor_key(str(r["source_event_key"]))
        ]
        # Deterministic: the EARLIEST cursor row wins, never an arbitrary one
        # (a leftover duplicate row must not skip unprocessed events).
        return min(cursors, key=cursor_sort_key) if cursors else None

    def load_pipeline_cursors(self) -> dict[str, str | None]:
        return {v: self.load_pipeline_cursor(v) for v in VARIANT_IDS}

    # -- source-capture accounting (Issue #359) --------------------------
    def upsert_source_disposition(self, rec: Mapping[str, Any]) -> bool:
        """Durably record ONE capture disposition / capture failure.

        Idempotent: re-recording the same ``(event, disposition, reason)``
        only bumps ``attempts`` (mirrors ``redelivery_count`` semantics).
        Returns True when the row is NEW.
        """
        row = source_disposition_row(rec)
        params = (
            row["disposition_key"], row["event_key"], row["source_event_key"],
            row["source_identity"], row["symbol"], row["signal_time"],
            row["captured_at"], row["disposition"], row["reason"],
            row["error_type"], row["error_detail"], row["retryable"],
            row["source_lineage"],
        )
        rows = self._execute("upsert_source_disposition", params)
        attempts = int(rows[0]["attempts"]) if rows else 1
        return attempts == 1

    def accounted_source_cursors(self) -> list[str]:
        """Composite transport cursors of every durably accounted event.

        An event is *accounted* when it is either persisted in
        ``source_event`` or recorded in ``source_disposition``.  The durable
        pipeline cursor may legitimately never run ahead of this set — see
        :meth:`.source_integration.SourcePipeline._resume_cursor`.
        """
        rows = self._execute_read("select_accounted_source_cursors", ())
        out = [
            f"{_cursor_ts_text(_dt(r['captured_at']))}|{r['event_key']}"
            for r in rows
        ]
        return sorted(out, key=cursor_sort_key)

    def max_accounted_source_cursor(self) -> str | None:
        cursors = self.accounted_source_cursors()
        return cursors[-1] if cursors else None

    def register_runtime_run(self, run_key: str, started_at: dt.datetime,
                             implementation_revision: str,
                             detail: Mapping[str, Any] | None = None) -> bool:
        """Record one runtime process start (restart accounting)."""
        rows = self._execute("insert_runtime_run", (
            run_key, started_at, implementation_revision,
            dict(detail or {}),
        ))
        return bool(rows)

    def runtime_runs(self) -> list[dict[str, Any]]:
        return self._execute_read("select_runtime_runs", ())

    # -- reads (recovery; reporting goes through readonly()) -------------
    def _execute_read(self, name: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        sql = SQL_STATEMENTS[name]
        self.connect()
        with self._conn.cursor(
                cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, _json_params(tuple(params)))
            return [dict(r) for r in cur.fetchall()]

    def get_source_event(self, source_event_key: str) -> SourceEvent | None:
        rows = self._execute_read("select_source_event", (source_event_key,))
        return source_event_from_row(rows[0]) if rows else None

    def decided_keys(self, variant_id: str) -> set[str]:
        return {
            str(r["source_event_key"])
            for r in self._execute_read("select_admission_decisions", (variant_id,))
        }

    def ingested_keys(self) -> set[str]:
        """Every source_event_key already durably captured."""
        self.connect()
        with self._conn.cursor(
                cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SELECT source_event_key FROM {_S}.source_event")
            return {str(r["source_event_key"]) for r in cur.fetchall()}

    def load_variant_state(self, variant_id: str) -> VariantState:
        return build_variant_state(
            self._load_variant_rows(variant_id),
            authoritative=True,
        )

    def load_variant_state_compact(
        self,
        variant_id: str,
        *,
        recent_limit: int,
        persisted_index: PersistedDecisionIndex,
    ) -> tuple[VariantState, int]:
        rows = self._load_variant_rows(variant_id)

        state = build_variant_state(
            rows,
            authoritative=True,
            recent_decisions_limit=recent_limit,
        )

        for row in rows.admissions:
            persisted_index.add((
                variant_id,
                str(row["source_event_key"]),
                int(row["attempt_no"]),
            ))

        return state, len(rows.admissions)

    def _load_variant_rows(self, variant_id: str) -> VariantRows:
        """Load authoritative recovery rows."""
        if variant_id not in VARIANT_IDS:
            raise PersistenceError(f"unknown variant {variant_id!r}")
        positions = self._execute_read("select_positions", (variant_id,))
        legs = self._execute_read("select_close_legs", (variant_id,))
        admissions = self._execute_read("select_admission_decisions", (variant_id,))
        event_states = self._execute_read("select_event_states", (variant_id,))
        balance_rows = self._execute_read("select_virtual_balance", (variant_id,))
        settlements = self._execute_read("select_funding_settlements",
                                         (variant_id,))
        pending_keys = {
            str(r["source_event_key"]) for r in event_states
            if not is_cursor_key(str(r["source_event_key"]))
            and str(r["state"]) == "PENDING"
        }
        source_events: list[dict[str, Any]] = []
        if pending_keys:
            source_events = self._execute_read(
                "select_source_events_for_keys", (sorted(pending_keys),))
        rows = VariantRows(
            variant_id=variant_id,
            balance_row=balance_rows[0] if balance_rows else None,
            positions=positions,
            close_legs=legs,
            admissions=admissions,
            event_states=event_states,
            source_events=source_events,
            funding_settlements=settlements,
        )
        return rows
