"""Issue #373 — persistence for the NON_CRYPTO prospective-OOS research schema.

Two implementations behind ONE interface (mirroring the discipline of
``app/research/me_upstream_source_v1/store.py``):

``InMemoryResearchStore``
    Process-local store for unit tests and dry-runs.  Enforces the same
    funding invariants as the PostgreSQL store (one obligation per
    (position_key, funding_timestamp); one primary posting per obligation;
    idempotent settlement; UNRESOLVED obligations never zero-filled; a
    posting requires the position and its variant balance row).

``PgResearchStore``
    PostgreSQL implementation over a DEDICATED connection, writing ONLY to
    the experiment's own schema ``research_me_inverse_short_non_crypto_
    prospective_oos`` (PAPER / RESEARCH only — never dds.*, never any
    trading table, never production).

Transaction discipline (Issue #360, mirrored from the upstream store):
* every statement is self-committing — INCLUDING the standalone reads,
  which commit their read transaction before returning (row AND empty
  result), so a dedicated connection is never left ``idle in
  transaction`` between runtime cycles;
* a failed statement rolls back and marks the store ``broken`` — the
  caller discards it and reconnects; if the ROLLBACK itself does not
  complete, the connection is QUARANTINED (all further I/O refused and
  the socket closed) so an unfinished transaction can never be sealed
  by a later commit;
* one settlement is ONE atomic transaction (Phase 05.1 property 3):
  ``funding_settlement`` INSERT (``ON CONFLICT DO NOTHING``) + obligation
  ``PENDING -> SETTLED`` + signed ``virtual_account_balance`` delta +
  ``funding_settlement_audit`` evidence row — all-or-nothing, idempotent
  on the UNIQUE business key (properties 4/5: a restart never re-charges);
* corrections touch ``funding_settlement_audit`` ONLY (signed adjustment
  rows) — a posted settlement is immutable (trigger-enforced in the
  schema).

Connection handling: the store accepts ANY DB-API connection (pg8000 or
psycopg2 semantics: ``%s`` placeholders, JSON passed as a canonical string
with explicit ``::jsonb`` casts).  ``connect_pg_store(dsn)`` opens a
dedicated connection from a CALLER-SUPPLIED DSN — no DSN, host or
credential is hardcoded anywhere in this module (the only sanctioned
source in tests is the optional ``TEST_PG_DSN`` environment variable of
an isolated local test database).
"""
from __future__ import annotations

import json
import logging
import os
import shlex
from datetime import datetime, timezone
from typing import Any, Mapping, Optional
from urllib.parse import unquote, urlparse

from .funding import (
    ALREADY_POSTED,
    OBLIGATION_STATUS_PENDING,
    POSTED,
    SAVE_DUPLICATE,
    SAVE_SAVED,
    DuplicateObligationError,
    FundingObligation,
)
from .protocol import SCHEMA_NAME

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema / table identity (module-local constants — see the report)
# ---------------------------------------------------------------------------

SCHEMA = SCHEMA_NAME
ACTIVATION_TABLE = f"{SCHEMA}.activation"
PROTOCOL_MANIFEST_TABLE = f"{SCHEMA}.protocol_manifest"
SOURCE_EVENT_TABLE = f"{SCHEMA}.source_event"
POSITION_TABLE = f"{SCHEMA}.position_ledger"
CLOSE_LEG_TABLE = f"{SCHEMA}.close_leg_ledger"
BALANCE_TABLE = f"{SCHEMA}.virtual_account_balance"
EXECUTION_OBSERVATION_TABLE = f"{SCHEMA}.execution_observation"
OBLIGATION_TABLE = f"{SCHEMA}.funding_obligation"
SETTLEMENT_TABLE = f"{SCHEMA}.funding_settlement"
AUDIT_TABLE = f"{SCHEMA}.funding_settlement_audit"
EQUITY_SNAPSHOT_TABLE = f"{SCHEMA}.equity_snapshot"
RUNTIME_HEALTH_TABLE = f"{SCHEMA}.runtime_health"
READER_CURSOR_TABLE = f"{SCHEMA}.reader_cursor"
SOURCE_RECONCILIATION_TABLE = f"{SCHEMA}.source_reconciliation"

#: Honest obligation-persistence outcomes (re-exported contract).
__all__ = [
    "StoreIntegrityError",
    "DuplicateObligationError",
    "InMemoryResearchStore",
    "PgResearchStore",
    "ResearchStore",
    "connect_pg_store",
    "connect_pg_store_from_env",
    "parse_dsn",
]

#: Environment variable of the ONLY optional test DSN (isolated local DB).
TEST_PG_DSN_ENV = "TEST_PG_DSN"

VARIANT_IDS = ("A", "B", "C", "D")


class StoreIntegrityError(RuntimeError):
    """A write would violate a funding/ledger invariant of the schema."""


# ---------------------------------------------------------------------------
# DSN handling — caller-supplied only, never hardcoded
# ---------------------------------------------------------------------------


def parse_dsn(dsn: str) -> dict:
    """Parse a PostgreSQL DSN into pg8000 connection kwargs.

    Accepts the URI form (``postgresql://user:pass@host:port/dbname``) and
    the libpq keyword form (``host=... dbname=... user=... password=...``).
    Returns ``{'host', 'port', 'database', 'user', 'password'}``.  The DSN
    itself is never logged and never stored.
    """
    if not isinstance(dsn, str) or not dsn.strip():
        raise ValueError("dsn must be a non-empty string")
    text = dsn.strip()

    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme not in ("postgresql", "postgres"):
            raise ValueError(f"unsupported DSN scheme {parsed.scheme!r}")
        database = (parsed.path or "").lstrip("/")
        if not database:
            raise ValueError("DSN URI must carry a database name")
        params = {
            "host": parsed.hostname or "",
            "port": parsed.port or 5432,
            "database": unquote(database),
            "user": unquote(parsed.username or ""),
            "password": unquote(parsed.password or ""),
        }
    else:
        raw: dict = {}
        for token in shlex.split(text):
            if "=" not in token:
                raise ValueError("keyword DSN entries must be key=value")
            key, _, value = token.partition("=")
            raw[key.strip().lower()] = value
        if "dbname" not in raw and "database" not in raw:
            raise ValueError("keyword DSN must carry dbname=...")
        params = {
            "host": raw.get("host", ""),
            "port": int(raw.get("port", "5432") or 5432),
            "database": raw.get("dbname", raw.get("database", "")),
            "user": raw.get("user", ""),
            "password": raw.get("password", ""),
        }

    if not params["database"]:
        raise ValueError("DSN must carry a database name")
    if not params["user"]:
        raise ValueError("DSN must carry a user")
    return params


def connect_pg_store(dsn: str, *, timeout: float = 10.0) -> "PgResearchStore":
    """Open a DEDICATED pg8000 connection from a caller-supplied DSN.

    Never shared with any trading/scanner transaction; every socket
    operation is bounded (``timeout``, default 10s).  No DSN is ever
    hardcoded here — the caller passes it (tests use ``TEST_PG_DSN``).
    """
    import pg8000  # lazy: no driver import at module import time

    params = parse_dsn(dsn)
    conn = pg8000.connect(timeout=timeout, **params)
    return PgResearchStore(conn)


def connect_pg_store_from_env(env_var: str = TEST_PG_DSN_ENV) -> "PgResearchStore":
    """Connect using the DSN in ``env_var`` (default ``TEST_PG_DSN``).

    The ONLY sanctioned automatic DSN source: an isolated local test
    database.  Raises when the variable is unset — production DSNs are
    never guessed, never defaulted.
    """
    dsn = os.environ.get(env_var)
    if not dsn:
        raise RuntimeError(f"{env_var} is not set — refusing to guess a database DSN")
    return connect_pg_store(dsn)


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------


class ResearchStore:
    """Interface of the experiment's persistence layer.

    ``broken`` — set when the underlying connection failed; callers must
    then DISCARD the store and reconnect.
    """

    broken: bool = False

    def save_position(self, **fields: Any) -> None:
        raise NotImplementedError

    def save_close_leg(self, **fields: Any) -> None:
        raise NotImplementedError

    def upsert_balance(self, variant_id: str, balance: float) -> None:
        raise NotImplementedError

    def save_obligation(self, obligation: FundingObligation) -> str:
        raise NotImplementedError

    def get_obligation(self, position_key: str, funding_timestamp: int) -> Optional[FundingObligation]:
        raise NotImplementedError

    def post_funding_settlement(self, obligation: FundingObligation) -> str:
        raise NotImplementedError

    def record_funding_correction(self, **fields: Any) -> str:
        raise NotImplementedError

    def save_equity_snapshot(self, **fields: Any) -> None:
        raise NotImplementedError

    def save_runtime_health(self, **fields: Any) -> None:
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - trivial
        return None


# ---------------------------------------------------------------------------
# Shared validation (identical for both implementations)
# ---------------------------------------------------------------------------

_POSITION_REQUIRED = (
    "position_key", "variant_id", "source_event_key", "symbol", "instrument_id",
    "entered_at", "deadline_at", "status", "entry_market_price", "entry_price",
    "position_size", "remaining_size", "entry_notional", "risk_usdt",
    "balance_before", "entry_fee", "entry_slippage", "entry_price_source",
)
_POSITION_OPTIONAL = (
    "funding_paid", "funding_signed", "stop_price", "target_price",
    "exit_reason", "closed_at", "net_pnl", "protocol_fingerprint",
)
_CLOSE_LEG_REQUIRED = (
    "position_key", "leg_seq", "exit_reason", "quantity", "reference_price",
    "fill_price", "executed_at", "gross_pnl", "exit_fee", "exit_slippage",
    "entry_cost_share", "net_pnl",
)
_EQUITY_REQUIRED = (
    "variant_id", "as_of", "balance", "unrealized_pnl", "equity",
    "open_positions", "valuation_complete", "marked_positions", "unmarked_positions",
)
_HEALTH_REQUIRED = ("status",)
_HEALTH_OPTIONAL = (
    "recorded_at", "heartbeat_at", "rss_bytes", "cgroup_memory_bytes",
    "cycle_duration_ms", "last_successful_cycle_at", "error_count",
    "counters", "details",
)


def _require_fields(fields: Mapping[str, Any], required: tuple, label: str) -> dict:
    values = dict(fields)
    missing = [name for name in required if values.get(name) is None]
    if missing:
        raise StoreIntegrityError(f"{label}: missing required fields {missing}")
    return values


def _validate_position(values: Mapping[str, Any]) -> dict:
    values = _require_fields(values, _POSITION_REQUIRED, "position")
    if values["variant_id"] not in VARIANT_IDS:
        raise StoreIntegrityError(f"position: unknown variant_id {values['variant_id']!r}")
    if values["status"] not in ("OPEN", "CLOSED"):
        raise StoreIntegrityError(f"position: unknown status {values['status']!r}")
    values = dict(values)
    # time columns accept a datetime or an epoch-ms int (normalized once)
    for column in ("entered_at", "deadline_at", "closed_at"):
        if column in values:
            values[column] = _as_dt(values[column])
    if values["status"] == "CLOSED":
        if values.get("closed_at") is None or values.get("net_pnl") is None or float(values["remaining_size"]) != 0:
            raise StoreIntegrityError(
                "position: a CLOSED position needs closed_at, net_pnl and remaining_size = 0"
            )
    return values


def _validate_close_leg(values: Mapping[str, Any]) -> dict:
    values = _require_fields(values, _CLOSE_LEG_REQUIRED, "close_leg")
    if int(values["leg_seq"]) < 1:
        raise StoreIntegrityError("close_leg: leg_seq must be >= 1")
    values = dict(values)
    values["executed_at"] = _as_dt(values["executed_at"])
    return values


def _validate_equity(values: Mapping[str, Any]) -> dict:
    values = _require_fields(values, _EQUITY_REQUIRED, "equity_snapshot")
    if values["variant_id"] not in VARIANT_IDS:
        raise StoreIntegrityError(f"equity_snapshot: unknown variant_id {values['variant_id']!r}")
    values = dict(values)
    values["as_of"] = _as_dt(values["as_of"])
    return values


def _validate_health(values: Mapping[str, Any]) -> dict:
    values = _require_fields(values, _HEALTH_REQUIRED, "runtime_health")
    return dict(values)


def _validate_balance(variant_id: str, balance: float) -> float:
    if variant_id not in VARIANT_IDS:
        raise StoreIntegrityError(f"balance: unknown variant_id {variant_id!r}")
    number = float(balance)
    if number != number or number in (float("inf"), float("-inf")):
        raise StoreIntegrityError("balance: must be finite")
    return number


def _ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc)


def _as_dt(value: Any) -> Any:
    """Normalize a time column: datetime passes through, epoch-ms int converts."""
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StoreIntegrityError(f"time columns need a datetime or epoch-ms number, got {value!r}")
    return _ms_to_dt(int(value))


def _dt_to_ms(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return int(value.timestamp() * 1000)
    return int(value)


def _obligation_values(obligation: FundingObligation) -> tuple:
    return (
        obligation.obligation_key,
        obligation.position_key,
        obligation.instrument_id,
        _ms_to_dt(obligation.funding_timestamp),
        None if obligation.rate is None else float(obligation.rate),
        None if obligation.rate_observed_at is None else _ms_to_dt(obligation.rate_observed_at),
        obligation.rate_source,
        _ms_to_dt(obligation.processed_at),
        None if obligation.amount is None else float(obligation.amount),
        float(obligation.notional_basis),
        obligation.status,
        obligation.accounting_model_version,
    )


# ---------------------------------------------------------------------------
# In-memory implementation (unit tests / dry-run)
# ---------------------------------------------------------------------------


class InMemoryResearchStore(ResearchStore):
    """Process-local store with the same funding invariants as the PG store."""

    def __init__(self) -> None:
        self._positions: dict[str, dict] = {}
        self._close_legs: dict[tuple, dict] = {}
        self._balances: dict[str, float] = {}
        self._obligations: dict[tuple, FundingObligation] = {}
        self._settlements: dict[tuple, dict] = {}
        self._audit: list[dict] = []
        self._correction_keys: set[str] = set()
        self._equity: dict[tuple, dict] = {}
        self._health: list[dict] = []
        self._settlement_seq = 0
        self.writes = 0

    # -- ledgers ---------------------------------------------------------
    def save_position(self, **fields: Any) -> None:
        values = _validate_position(fields)
        key = values["position_key"]
        if key in self._positions:
            raise StoreIntegrityError(f"position {key!r} already exists (PK violation)")
        self._positions[key] = values
        self.writes += 1

    def save_close_leg(self, **fields: Any) -> None:
        values = _validate_close_leg(fields)
        key = (values["position_key"], int(values["leg_seq"]))
        if key[0] not in self._positions:
            raise StoreIntegrityError(f"close_leg references unknown position {key[0]!r}")
        if key in self._close_legs:
            raise StoreIntegrityError(f"close_leg {key!r} already exists (PK violation)")
        self._close_legs[key] = values
        self.writes += 1

    def upsert_balance(self, variant_id: str, balance: float) -> None:
        self._balances[variant_id] = _validate_balance(variant_id, balance)
        self.writes += 1

    # -- funding --------------------------------------------------------
    def save_obligation(self, obligation: FundingObligation) -> str:
        if not isinstance(obligation, FundingObligation):
            raise StoreIntegrityError("save_obligation requires a FundingObligation")
        key = (obligation.position_key, int(obligation.funding_timestamp))
        if key in self._obligations:
            # ONE obligation per (position_key, funding_timestamp) —
            # a duplicate insert is rejected (never a silent overwrite).
            raise DuplicateObligationError(
                f"obligation for {key!r} already exists (business key violation)"
            )
        if obligation.position_key not in self._positions:
            raise StoreIntegrityError(
                f"obligation references unknown position {obligation.position_key!r}"
            )
        self._obligations[key] = obligation
        self.writes += 1
        return SAVE_SAVED

    def get_obligation(self, position_key: str, funding_timestamp: int) -> Optional[FundingObligation]:
        return self._obligations.get((position_key, int(funding_timestamp)))

    def post_funding_settlement(self, obligation: FundingObligation) -> str:
        if not isinstance(obligation, FundingObligation):
            raise StoreIntegrityError("post_funding_settlement requires a FundingObligation")
        key = (obligation.position_key, int(obligation.funding_timestamp))

        # Idempotent restart: the UNIQUE business key already carries the
        # primary posting -> NO side effect at all (no double charge).
        if key in self._settlements:
            return ALREADY_POSTED

        stored = self._obligations.get(key)
        if stored is None or stored.obligation_key != obligation.obligation_key:
            raise StoreIntegrityError(
                f"settlement references unknown obligation {obligation.obligation_key!r}"
            )
        if stored.status != obligation.status:
            raise StoreIntegrityError("settlement obligation state drifted from the stored row")
        position = self._positions.get(obligation.position_key)
        if position is None:  # pragma: no cover - save_obligation already enforces
            raise StoreIntegrityError("settlement references unknown position")
        if obligation.position_key not in self._positions:
            raise StoreIntegrityError("settlement references unknown position")
        if position["variant_id"] not in self._balances:
            raise StoreIntegrityError(
                f"posting requires the virtual_account_balance row of variant "
                f"{position['variant_id']!r} (nothing is posted without a balance)"
            )
        if obligation.status != OBLIGATION_STATUS_PENDING or obligation.amount is None:
            raise StoreIntegrityError("only a PENDING obligation with a signed amount can be posted")

        # ONE atomic posting (property 3): settlement row + obligation
        # status + signed balance delta + audit row — all together.
        self._settlement_seq += 1
        self._settlements[key] = {
            "funding_settlement_id": self._settlement_seq,
            "settlement_key": obligation.settlement_key,
            "obligation_key": obligation.obligation_key,
            "position_key": obligation.position_key,
            "instrument_id": obligation.instrument_id,
            "funding_timestamp": int(obligation.funding_timestamp),
            "amount": float(obligation.amount),
            "funding_rate": float(obligation.rate),
            "rate_observed_at": int(obligation.rate_observed_at),
            "rate_source": obligation.rate_source,
            "notional_basis": float(obligation.notional_basis),
            "accounting_model_version": obligation.accounting_model_version,
        }
        self._obligations[key] = stored.settled()
        self._balances[position["variant_id"]] = (
            self._balances[position["variant_id"]] + float(obligation.amount)
        )
        self._audit.append({
            "funding_settlement_id": self._settlement_seq,
            "obligation_key": obligation.obligation_key,
            "position_key": obligation.position_key,
            "funding_timestamp": int(obligation.funding_timestamp),
            "source": "ENGINE",
            "reason": "SETTLEMENT_POSTED",
            "adjustment": 0.0,
            "detail": "",
            "correction_key": None,
        })
        self.writes += 1
        return POSTED

    def record_funding_correction(self, **fields: Any) -> str:
        correction_key = fields.get("correction_key")
        reason = fields.get("reason")
        if not str(correction_key or "").strip():
            raise StoreIntegrityError("correction requires a deterministic correction_key")
        if not str(reason or "").strip():
            raise StoreIntegrityError("correction requires a durable reason")
        if correction_key in self._correction_keys:
            return SAVE_DUPLICATE
        adjustment = float(fields.get("adjustment", 0.0))
        if adjustment != adjustment or adjustment in (float("inf"), float("-inf")):
            raise StoreIntegrityError("correction adjustment must be finite")
        # Corrections NEVER rewrite a posting: they are signed adjustment
        # evidence rows only (property 2).
        self._correction_keys.add(correction_key)
        self._audit.append({
            "funding_settlement_id": fields.get("funding_settlement_id"),
            "obligation_key": fields.get("obligation_key"),
            "position_key": fields.get("position_key"),
            "funding_timestamp": fields.get("funding_timestamp"),
            "source": "CORRECTION",
            "reason": str(reason),
            "adjustment": adjustment,
            "detail": str(fields.get("detail", "")),
            "correction_key": correction_key,
        })
        self.writes += 1
        return SAVE_SAVED

    # -- reporting ------------------------------------------------------
    def save_equity_snapshot(self, **fields: Any) -> None:
        values = _validate_equity(fields)
        key = (values["variant_id"], values["as_of"])
        self._equity.setdefault(key, values)  # idempotent (PK) re-write
        self.writes += 1

    def save_runtime_health(self, **fields: Any) -> None:
        values = _validate_health(fields)
        self._health.append(values)
        self.writes += 1

    # -- test helpers ---------------------------------------------------
    @property
    def positions(self) -> dict:
        return dict(self._positions)

    @property
    def close_legs(self) -> dict:
        return dict(self._close_legs)

    @property
    def balances(self) -> dict:
        return dict(self._balances)

    @property
    def obligations(self) -> dict:
        return dict(self._obligations)

    @property
    def settlements(self) -> dict:
        return dict(self._settlements)

    @property
    def audit_rows(self) -> list:
        return list(self._audit)

    @property
    def equity_snapshots(self) -> dict:
        return dict(self._equity)

    @property
    def runtime_health(self) -> list:
        return list(self._health)


# ---------------------------------------------------------------------------
# PostgreSQL implementation (DB-API: pg8000 or psycopg2)
# ---------------------------------------------------------------------------


class PgResearchStore(ResearchStore):
    """PostgreSQL store over a dedicated connection (Issue #360 discipline).

    Driver-agnostic DB-API semantics (``%s`` placeholders; JSON as a
    canonical string with explicit ``::jsonb`` casts).
    """

    def __init__(self, connection: Any) -> None:
        self._conn = connection
        self.broken = False
        # Pre-merge safety gate (Issue #360 §1): set when a ROLLBACK did
        # NOT complete — the connection is then quarantined and closed.
        self._io_blocked = False

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug("research store close failed", exc_info=True)

    # -- transaction discipline (Issue #360) ----------------------------
    def _rollback(self) -> bool:
        try:
            self._conn.rollback()
            return True
        except Exception:  # pragma: no cover - defensive
            logger.debug("research store rollback failed", exc_info=True)
            return False

    def _quarantine(self) -> None:
        self._io_blocked = True
        try:
            self._conn.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug("research store quarantine close failed", exc_info=True)

    def _ensure_io_allowed(self) -> None:
        if self._io_blocked:
            raise RuntimeError(
                "research store: connection quarantined after a failed rollback — "
                "no further DB I/O (Issue #360 §1)"
            )

    def _invalidate(self) -> None:
        self.broken = True
        if not self._rollback():
            self._quarantine()

    def _semantic_rollback(self, message: str) -> StoreIntegrityError:
        """Deliberate rollback of a rejected write (connection stays usable)."""
        if not self._rollback():
            self._quarantine()
        return StoreIntegrityError(message)

    def _close_cursor(self, cur: Any) -> None:
        try:
            cur.close()
        except Exception:  # pragma: no cover - defensive
            logger.debug("research store cursor close failed", exc_info=True)

    def _execute(self, sql: str, params: tuple = ()) -> Any:
        self._ensure_io_allowed()
        cur = None
        try:
            cur = self._conn.cursor()
            cur.execute(sql, params)
            return cur
        except Exception:
            if cur is not None:
                self._close_cursor(cur)
            self._invalidate()
            raise

    def _fetchone(self, cur: Any) -> Any:
        try:
            return cur.fetchone()
        except Exception:
            self._invalidate()
            raise

    def _commit(self) -> None:
        self._ensure_io_allowed()
        try:
            self._conn.commit()
        except Exception:
            self._invalidate()
            raise

    def _read_one(self, sql: str, params: tuple = ()) -> Any:
        """ONE standalone read: execute + fetch + FINISH the transaction.

        A read — a row OR an empty result — always commits before
        returning, so the dedicated connection is never left ``idle in
        transaction`` (Issue #360 AC1/AC2).  Failures invalidate the store
        and re-raise (AC3) — never swallowed.
        """
        cur = self._execute(sql, params)
        try:
            row = self._fetchone(cur)
        finally:
            self._close_cursor(cur)
        self._commit()
        return row

    def _insert(
        self,
        table: str,
        columns: tuple,
        values: tuple,
        *,
        on_conflict: str = "",
        jsonb_columns: tuple = (),
    ) -> bool:
        conflict = f" {on_conflict}" if on_conflict else ""
        placeholders = ", ".join(
            "%s::jsonb" if column in jsonb_columns else "%s" for column in columns
        )
        cur = self._execute(
            f"INSERT INTO {table} ({', '.join(columns)}) "
            f"VALUES ({placeholders}){conflict} "
            f"RETURNING {columns[0]}",
            values,
        )
        try:
            inserted = self._fetchone(cur) is not None
        finally:
            self._close_cursor(cur)
        self._commit()
        return inserted

    # -- ledgers --------------------------------------------------------
    def save_position(self, **fields: Any) -> None:
        values = _validate_position(fields)
        columns = tuple(c for c in _POSITION_REQUIRED + _POSITION_OPTIONAL if c in values)
        self._insert(POSITION_TABLE, columns, tuple(values[c] for c in columns))

    def save_close_leg(self, **fields: Any) -> None:
        values = _validate_close_leg(fields)
        self._insert(CLOSE_LEG_TABLE, _CLOSE_LEG_REQUIRED, tuple(values[c] for c in _CLOSE_LEG_REQUIRED))

    def upsert_balance(self, variant_id: str, balance: float) -> None:
        number = _validate_balance(variant_id, balance)
        self._insert(
            BALANCE_TABLE,
            ("variant_id", "balance"),
            (variant_id, number),
            on_conflict="ON CONFLICT (variant_id) DO UPDATE SET balance = EXCLUDED.balance, updated_at = NOW()",
        )

    # -- funding --------------------------------------------------------
    def save_obligation(self, obligation: FundingObligation) -> str:
        columns = (
            "obligation_key", "position_key", "instrument_id", "funding_timestamp",
            "funding_rate", "rate_observed_at", "rate_source", "processed_at",
            "amount", "notional_basis", "settlement_status", "accounting_model_version",
        )
        inserted = self._insert(
            OBLIGATION_TABLE,
            columns,
            _obligation_values(obligation),
            on_conflict="ON CONFLICT (position_key, funding_timestamp) DO NOTHING",
        )
        if not inserted:
            raise DuplicateObligationError(
                f"obligation for ({obligation.position_key}, {obligation.funding_timestamp}) "
                "already exists (business key violation)"
            )
        return SAVE_SAVED

    def get_obligation(self, position_key: str, funding_timestamp: int) -> Optional[FundingObligation]:
        row = self._read_one(
            f"""
            SELECT obligation_key, instrument_id, funding_timestamp, funding_rate,
                   rate_observed_at, rate_source, processed_at, amount, notional_basis,
                   settlement_status, accounting_model_version
            FROM {OBLIGATION_TABLE}
            WHERE position_key = %s AND funding_timestamp = %s
            """,
            (position_key, _ms_to_dt(funding_timestamp)),
        )
        if row is None:
            return None
        return FundingObligation(
            position_key=position_key,
            instrument_id=row[1],
            funding_timestamp=_dt_to_ms(row[2]),
            rate=None if row[3] is None else float(row[3]),
            rate_observed_at=_dt_to_ms(row[4]),
            rate_source=row[5],
            processed_at=_dt_to_ms(row[6]),
            amount=None if row[7] is None else float(row[7]),
            notional_basis=float(row[8]),
            status=row[9],
            accounting_model_version=row[10],
        )

    def post_funding_settlement(self, obligation: FundingObligation) -> str:
        """ONE atomic posting (property 3) — all four writes or none."""
        self._ensure_io_allowed()
        try:
            cur = self._conn.cursor()
        except Exception:
            self._invalidate()
            raise
        try:
            # 1. the primary posting — idempotent on the UNIQUE business key
            cur.execute(
                f"""
                INSERT INTO {SETTLEMENT_TABLE} (
                    settlement_key, obligation_key, position_key, instrument_id,
                    funding_timestamp, amount, funding_rate, rate_observed_at,
                    rate_source, notional_basis, accounting_model_version
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (position_key, funding_timestamp) DO NOTHING
                RETURNING funding_settlement_id
                """,
                (
                    obligation.settlement_key,
                    obligation.obligation_key,
                    obligation.position_key,
                    obligation.instrument_id,
                    _ms_to_dt(obligation.funding_timestamp),
                    None if obligation.amount is None else float(obligation.amount),
                    None if obligation.rate is None else float(obligation.rate),
                    None if obligation.rate_observed_at is None else _ms_to_dt(obligation.rate_observed_at),
                    obligation.rate_source,
                    float(obligation.notional_basis),
                    obligation.accounting_model_version,
                ),
            )
            posting = cur.fetchone()
            if posting is None:
                # Restart idempotency: nothing to post, NOTHING changes.
                self._close_cursor(cur)
                self._commit()
                return ALREADY_POSTED
            settlement_id = posting[0]

            # 2. obligation state machine PENDING -> SETTLED
            cur.execute(
                f"""
                UPDATE {OBLIGATION_TABLE}
                SET settlement_status = 'SETTLED'
                WHERE obligation_key = %s AND settlement_status = 'PENDING'
                RETURNING obligation_key
                """,
                (obligation.obligation_key,),
            )
            if cur.fetchone() is None:
                self._close_cursor(cur)
                raise self._semantic_rollback(
                    f"obligation {obligation.obligation_key!r} is not PENDING — posting aborted"
                )

            # 3. signed balance delta of the position's variant
            cur.execute(
                f"""
                UPDATE {BALANCE_TABLE}
                SET balance = balance + %s, updated_at = NOW()
                WHERE variant_id = (
                    SELECT variant_id FROM {POSITION_TABLE} WHERE position_key = %s
                )
                RETURNING balance
                """,
                (float(obligation.amount), obligation.position_key),
            )
            if cur.fetchone() is None:
                self._close_cursor(cur)
                raise self._semantic_rollback(
                    f"no virtual_account_balance row for the variant of "
                    f"{obligation.position_key!r} — posting aborted"
                )

            # 4. durable audit evidence of the posting
            cur.execute(
                f"""
                INSERT INTO {AUDIT_TABLE} (
                    funding_settlement_id, obligation_key, position_key,
                    funding_timestamp, source, reason, adjustment, detail
                ) VALUES (%s, %s, %s, %s, 'ENGINE', 'SETTLEMENT_POSTED', 0, '')
                """,
                (
                    settlement_id,
                    obligation.obligation_key,
                    obligation.position_key,
                    _ms_to_dt(obligation.funding_timestamp),
                ),
            )
            self._close_cursor(cur)
            self._commit()
            return POSTED
        except StoreIntegrityError:
            raise
        except Exception:
            if not self._io_blocked:
                self._close_cursor(cur)
            self._invalidate()
            raise

    def record_funding_correction(self, **fields: Any) -> str:
        correction_key = fields.get("correction_key")
        reason = fields.get("reason")
        if not str(correction_key or "").strip():
            raise StoreIntegrityError("correction requires a deterministic correction_key")
        if not str(reason or "").strip():
            raise StoreIntegrityError("correction requires a durable reason")
        adjustment = float(fields.get("adjustment", 0.0))
        if adjustment != adjustment or adjustment in (float("inf"), float("-inf")):
            raise StoreIntegrityError("correction adjustment must be finite")
        inserted = self._insert(
            AUDIT_TABLE,
            ("correction_key", "funding_settlement_id", "obligation_key", "position_key",
             "funding_timestamp", "source", "reason", "adjustment", "detail"),
            (
                correction_key,
                fields.get("funding_settlement_id"),
                fields.get("obligation_key"),
                fields.get("position_key"),
                None if fields.get("funding_timestamp") is None else _ms_to_dt(fields["funding_timestamp"]),
                "CORRECTION",
                str(reason),
                adjustment,
                str(fields.get("detail", "")),
            ),
            on_conflict="ON CONFLICT (correction_key) DO NOTHING",
        )
        return SAVE_SAVED if inserted else SAVE_DUPLICATE

    # -- reporting ------------------------------------------------------
    def save_equity_snapshot(self, **fields: Any) -> None:
        values = _validate_equity(fields)
        self._insert(
            EQUITY_SNAPSHOT_TABLE,
            _EQUITY_REQUIRED,
            tuple(values[c] for c in _EQUITY_REQUIRED),
            on_conflict="ON CONFLICT (variant_id, as_of) DO NOTHING",
        )

    def save_runtime_health(self, **fields: Any) -> None:
        values = _validate_health(fields)
        columns = tuple(c for c in _HEALTH_REQUIRED + _HEALTH_OPTIONAL if c in values)
        payloads = tuple(
            json.dumps(values[c], allow_nan=False) if c in ("counters", "details") else values[c]
            for c in columns
        )
        self._insert(
            RUNTIME_HEALTH_TABLE,
            columns,
            payloads,
            jsonb_columns=("counters", "details"),
        )
