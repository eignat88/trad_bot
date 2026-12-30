"""Phase 07.2 — Historical Replay Acceptance driver (Issue #373).

Research / paper only.  No trading, no Bybit API, no production access, no
network.  The research DuckDB is opened ``read_only=True`` and the frozen
evidence directory is never written.

Purpose
-------
Full historical replay of the NEW implementation (this package) over the
frozen NON_CRYPTO dataset ``20261225T134107Z_v3_oos2`` for the four A/B/C/D
variants, plus a structured 12-layer parity comparison against the frozen
reference run ``R23_20261228T160005Z_17b9f6c7``.

Normative semantics (in this order of authority)
------------------------------------------------
1. ``03_historical_replay_contract.md`` §4.1–§4.20, §6/§7 (admission and
   exit dictionaries) — the contract is normative.
2. ``execution.py`` / ``funding.py`` / ``accounting.py`` / ``protocol.py`` —
   the pure math of the NEW engine, reused verbatim (fill prices, fees,
   stop/target/deadline terms, SL-first exit evaluation incl. the
   ``STOP_LOSS_GAP`` rule ``ref = max(open, stop)``, signed funding,
   ``closed_net_pnl``).
3. The frozen oracle script ``r16_portfolio_replay_v1.py`` (evidence dir) is
   read-only BEHAVIOURAL DOCUMENTATION of the reference run's decision
   ordering and bookkeeping.  Nothing is imported, copied or reimplemented
   from it: the loop below routes every number through the modules of this
   package.

Where the contract and the oracle documentation could differ, the contract
wins and the difference is recorded as a classified discrepancy (see
``classify_discrepancy`` / ``INTENTIONAL_DIFFERENCE_REGISTRY``).  Nothing is
ever tuned to hit the reference numbers.

Documented differences to the shared modules (recorded, not hidden)
-------------------------------------------------------------------
* ``funding.FundingEngine.plan_funding_schedule`` implements the PROSPECTIVE
  RUNTIME funding model (per-instrument 60/240/480-minute grid anchored at
  entry).  Historical Replay Acceptance is contractually scoped to the
  **R16-parity** funding model (03 §4.15.1 row 1): a rate is booked iff the
  merged history table has a ``(symbol, funding_time_ms)`` key at the minute;
  ``funding before exits at the same minute applies; new entries at that
  minute are excluded``.  The grid planner is therefore NOT used here; the
  primitives ``funding.RateObservation`` (one observation bound to exactly
  one ``funding_timestamp``), ``funding.FundingObligation`` (unique
  ``(position_key, funding_timestamp)`` business key) and
  ``funding.compute_signed_amount`` (positive rate credits the SHORT) ARE
  used.  → INTENTIONAL_APPROVED_DIFFERENCE (03 §4.15.1 mandates separation).
* ``accounting.exposure`` values OPEN positions at entry-fill notional; the
  replay contract §4.19 defines ``gross_exposure = Σ mark_price × qty``
  (mark basis, R16:166).  The contract wins; the mark basis is implemented
  here and the difference is recorded.  → INTENTIONAL_APPROVED_DIFFERENCE.
* ``admission.AdmissionEngine`` (prospective runtime gate order:
  instrument→session→source→TTL→capacity→symbol→cooldown→duplicate→market
  data, state vocabulary ``protocol.ADMISSION_STATES``) differs in gate
  ORDER and vocabulary from the replay decision semantics documented by the
  reference run and frozen in 03 §6 (``TTL → SYMBOL_ALREADY_OPEN →
  SYMBOL_COOLDOWN_12H → CAPACITY(pending) → bar → zero-volume(pending) →
  NONPOSITIVE_BALANCE``; vocabulary ``ENTERED``/``SYMBOL_REJECTED``/…).
  The replay implements the §6 dictionary/order — it is the parity target —
  and the crosswalk to ``protocol.ADMISSION_STATES`` is kept in
  ``REPLAY_TO_RUNTIME_ADMISSION_STATE``.  → INTENTIONAL_APPROVED_DIFFERENCE
  (historical counterfactual vs prospective runtime lifecycle).

Assumptions made (reported honestly)
------------------------------------
* Candle prices of the parquet sources arrive as VARCHAR and are cast to
  ``DECIMAL(38,18)`` before ``float()`` — the identical conversion the
  reference run performed (bit-identical floats).
* ``signal_time``/``available_at`` are µs timestamps with sub-minute
  components.  The bridge into the ms-based ``execution.py`` helpers is
  ``ceil(µs / 1000)`` (never truncation): with that bridge
  ``execution.ready_minute_ms`` and ``execution.is_entry_expired`` are
  provably equivalent to the reference's µs formulas (03 R-3).
* The 25 universe symbols are used EXACTLY as stored
  (``SKHYUSDT`` and ``SKHYNIXUSDT`` are DISTINCT instruments).
* Equity-curve minutes run from ``min(ready)`` to ``cutoff`` inclusive, one
  row per minute (reference rows confirm the same cardinality).
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from . import accounting, execution, funding as funding_mod, protocol
from .replay import (
    CONTROL_VALUES,
    DEFAULT_RESEARCH_DB,
    DEFAULT_TOLERANCE_POLICY,
    DATASET_SNAPSHOT_ID,
    ComparisonResult,
    FieldDifference,
    MetricComparator,
    R23_PRIMARY_RUN_ID,
    ReferenceLoader,
    ReferenceRun,
    TolerancePolicy,
    VARIANT_ALIAS_R23,
)

__all__ = [
    "DEFAULT_CANDLES_ROOTS",
    "EXPECTED_SIGNALS",
    "EXPECTED_SYMBOLS",
    "EXPECTED_FUNDING_ROWS",
    "REFERENCE_BARS_COUNT",
    "REFERENCE_METRIC_NAMES",
    "VARIANT_PARAMS",
    "MissingDataError",
    "ReplayInputError",
    "ReplaySignal",
    "ReplayInputs",
    "VariantParams",
    "ReplayOutput",
    "Discrepancy",
    "ParityComparator",
    "load_inputs",
    "run_variant",
    "run_full_replay",
    "compare_to_reference",
    "classify_discrepancy",
]

# ---------------------------------------------------------------------------
# Environment / control constants
# ---------------------------------------------------------------------------

#: Parquet candle roots (read-only inputs; both folders are unioned).
DEFAULT_CANDLES_ROOTS = (
    Path(r"D:\py_pro\trad_bot_research\data\candles\bybit_linear_1m_v3_oos2\parquet"),
    Path(
        r"D:\py_pro\trad_bot_research\data\candles"
        r"\bybit_linear_1m_v3_non_crypto_portfolio\parquet"
    ),
)

#: Frozen input controls (03 §4.1/§5; the loader validates the first three
#: and REPORTS the bars count against :data:`REFERENCE_BARS_COUNT`).
EXPECTED_SIGNALS = 325
EXPECTED_SYMBOLS = 25
EXPECTED_FUNDING_ROWS = 1689
REFERENCE_BARS_COUNT = 501_920
SNAPSHOT_TOTAL_ROWS = 2173

#: The 18 frozen summary metric columns of
#: ``experiments.r16_portfolio_summary_v1`` (03 §8 — the brief calls them
#: "the 17 reference metric names"; the frozen table carries 18 metric
#: columns plus ``variant``/``sl_pct``/``sizing``; both counts are reported).
REFERENCE_METRIC_NAMES = (
    "signals",
    "entered",
    "closed",
    "open_positions",
    "closed_net_pnl",
    "avg_r",
    "win_rate",
    "profit_factor",
    "balance",
    "equity",
    "funding_signed",
    "max_equity_dd_pct",
    "max_balance_dd_pct",
    "max_open",
    "max_gross_exposure_pct",
    "expired",
    "pending_at_cutoff",
    "delayed_timeouts",
)

#: Frozen per-position columns of ``experiments.r16_portfolio_trades_v1``.
POSITION_FIELDS = (
    "symbol", "asset_class", "signal_us", "available_us", "entered_ms",
    "deadline_ms", "entry_reference", "entry_price", "entry_notional",
    "quantity", "balance_before", "risk_usdt", "entry_fee", "stop_price",
    "target_price", "funding_signed", "funding_count", "mark_price",
    "status", "close_ms", "exit_reason", "exit_reference", "exit_price",
    "exit_fee", "gross_pnl", "net_pnl", "r_multiple", "unrealized_pnl",
)

#: Frozen per-event columns of ``experiments.r16_portfolio_admissions_v1``.
EVENT_FIELDS = (
    "symbol", "asset_class", "signal_us", "available_us", "decision_ms",
    "status", "reason",
)

#: Frozen equity-curve columns of ``experiments.r16_portfolio_equity_v1``.
CURVE_FIELDS = (
    "balance", "equity", "open_positions", "gross_exposure", "drawdown_pct",
)

#: The 12 parity layers (Issue #373 Phase 07.2), in reporting order.
#: Each entry: (row source, key fields, compared fields).
PARITY_LAYERS: tuple[tuple[str, str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("per_event_admission_parity", "events", ("variant", "event_key"),
     ("symbol", "status", "reason", "decision_ms", "signal_us", "available_us")),
    ("per_position_entry_parity", "positions", ("variant", "event_key"),
     ("entered_ms", "entry_reference", "entry_price")),
    ("position_size_parity", "positions", ("variant", "event_key"),
     ("entry_notional", "quantity")),
    ("exit_timestamp_parity", "positions", ("variant", "event_key"),
     ("close_ms",)),
    ("exit_reason_parity", "positions", ("variant", "event_key"),
     ("status", "exit_reason")),
    ("exit_price_parity", "positions", ("variant", "event_key"),
     ("exit_reference", "exit_price")),
    ("fee_parity", "positions", ("variant", "event_key"),
     ("entry_fee", "exit_fee")),
    ("funding_parity", "positions", ("variant", "event_key"),
     ("funding_signed", "funding_count")),
    ("equity_curve_parity", "equity_curve", ("variant", "time_ms"),
     ("equity",)),
    ("balance_curve_parity", "equity_curve", ("variant", "time_ms"),
     ("balance",)),
    ("max_drawdown_parity", "summary", ("variant",),
     ("max_equity_dd_pct", "max_balance_dd_pct")),
    ("exposure_parity", "equity_curve", ("variant", "time_ms"),
     ("gross_exposure",)),
)

#: Extra (non-layer) full-shape comparisons produced for completeness.
EXTRA_COMPARISONS = ("summary_parity", "position_full_parity",
                     "equity_curve_full_parity")

#: Fields whose reference-vs-replay divergence is contract-mandated and thus
#: classified ``INTENTIONAL_APPROVED_DIFFERENCE`` (see module docstring).
INTENTIONAL_DIFFERENCE_REGISTRY = frozenset({
    "funding_schedule_model",
    "exposure_basis",
    "admission_gate_order",
})

#: Crosswalk from replay outcome vocabulary (03 §6 — the parity target) to
#: the prospective runtime admission vocabulary of ``protocol.ADMISSION_STATES``
#: (``admission.py``).  Recorded for traceability; the replay never emits the
#: runtime vocabulary.
REPLAY_TO_RUNTIME_ADMISSION_STATE = {
    ("ENTERED", ""): "ADMITTED",
    ("EXPIRED", "ENTRY_TTL"): "REJECTED_TTL_EXPIRED",
    ("SYMBOL_REJECTED", "SYMBOL_ALREADY_OPEN"): "REJECTED_SYMBOL_OPEN",
    ("SYMBOL_REJECTED", "SYMBOL_COOLDOWN_12H"): "REJECTED_COOLDOWN",
    ("RISK_REJECTED", "NONPOSITIVE_BALANCE"): "REJECTED_INCOMPLETE_MARKET_DATA",
    ("PENDING_AT_CUTOFF", "RIGHT_CENSORED"): "PENDING",
}

MS_PER_MINUTE = execution.CANDLE_INTERVAL_MS


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ReplayInputError(RuntimeError):
    """Frozen input validation failed (counts / invariants)."""


class MissingDataError(ReplayInputError):
    """Fail-closed: a required candle or active path is missing.

    Never zero-filled, never forward-filled (03 §10.4).
    """


# ---------------------------------------------------------------------------
# Input model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReplaySignal:
    """One NON_CRYPTO universe signal (03 §4.1).

    ``signal_us``/``available_us`` keep the reference µs precision.  The ms
    bridge is CEIL (never truncation) so ``execution.ready_minute_ms`` and
    ``execution.is_entry_expired`` reproduce the reference µs formulas
    exactly (see module docstring).
    """

    event_key: str
    symbol: str
    asset_class: str
    signal_us: int
    available_us: int
    required_start_ms: int
    required_end_ms: int
    snapshot_end_ms: int
    #: UNCLIPPED window end (``full_required_end_ms``).  The universe stores
    #: ``required_end_ms = least(full_required_end_ms, snapshot_end_ms)`` —
    #: the clipped window the dataset can evidence (verified: 0 mismatches
    #: over all 325 signals).  ``full_required_end_ms > required_end_ms``
    #: marks a RIGHT_CENSORED-capable signal (35 rows = the 35
    #: ``maturity='RIGHT_CENSORED'`` rows).
    full_required_end_ms: int | None = None

    @staticmethod
    def _ms_ceil(us: int) -> int:
        return (us + 999) // 1000

    @property
    def signal_time_ms(self) -> int:
        """``ceil(signal_us / 1000)`` — exact ms bridge for TTL math."""
        return self._ms_ceil(self.signal_us)

    @property
    def available_at_ms(self) -> int:
        """``ceil(available_us / 1000)`` — exact ms bridge for ready math."""
        return self._ms_ceil(self.available_us)

    @property
    def ready_ms(self) -> int:
        """First fully completed minute after availability (03 R-3).

        ``execution.ready_minute_ms`` with the CEIL bridge equals the
        reference formula ``ceil(available_us → minute) + 1 minute``
        (including the "+1 minute even on a boundary" quirk).
        """
        return execution.ready_minute_ms(self.available_at_ms)

    def expires_ms(self) -> int:
        """TTL expiry instant (ms), anchored at ``signal_time`` (03 §4.3)."""
        return execution.entry_ttl_expiry_ms(self.signal_time_ms)

    def is_expired(self, decision_minute_ms: int) -> bool:
        """``t >= expires`` — exact CEIL bridge to the µs comparison."""
        return execution.is_entry_expired(decision_minute_ms, self.signal_time_ms)


@dataclass(frozen=True)
class ReplayInputs:
    """Validated frozen inputs of the replay (all read-only)."""

    signals: tuple[ReplaySignal, ...]
    bars: Mapping[tuple[str, int], execution.Candle]
    funding: Mapping[tuple[str, int], float]  # rate by (symbol, funding_time_ms)
    cutoff_ms: int
    report: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VariantParams:
    """Frozen parameters of one A/B/C/D variant (protocol-sourced)."""

    variant: str  # 'A'..'D' — protocol key (drives execution.VARIANT_* math)
    alias: str  # 'NC10_H120' etc. — reference run variant name
    sl_pct: int  # reference summary ``sl_pct`` (10 / 3)
    stop_fraction: float
    holding_s: int
    take_profit_fraction: float
    sizing: str = "FIXED"


#: A=NC10_H120, B=NC3_H120, C=NC10_H24, D=NC3_H24 (all FIXED, TP 10% full).
VARIANT_PARAMS: dict[str, VariantParams] = {
    "A": VariantParams(
        "A", "NC10_H120", 10,
        protocol.VARIANT_STOP_LOSS["A"], protocol.VARIANT_HOLDING_S["A"],
        protocol.VARIANT_TAKE_PROFIT["A"],
    ),
    "B": VariantParams(
        "B", "NC3_H120", 3,
        protocol.VARIANT_STOP_LOSS["B"], protocol.VARIANT_HOLDING_S["B"],
        protocol.VARIANT_TAKE_PROFIT["B"],
    ),
    "C": VariantParams(
        "C", "NC10_H24", 10,
        protocol.VARIANT_STOP_LOSS["C"], protocol.VARIANT_HOLDING_S["C"],
        protocol.VARIANT_TAKE_PROFIT["C"],
    ),
    "D": VariantParams(
        "D", "NC3_H24", 3,
        protocol.VARIANT_STOP_LOSS["D"], protocol.VARIANT_HOLDING_S["D"],
        protocol.VARIANT_TAKE_PROFIT["D"],
    ),
}


@dataclass
class ReplayOutput:
    """One variant's replay result.

    ``summary`` carries the frozen reference metric names
    (:data:`REFERENCE_METRIC_NAMES`) plus ``variant``/``sl_pct``/``sizing``;
    ``positions``/``events``/``equity_curve`` carry the frozen row schemas of
    ``experiments.r16_portfolio_trades_v1`` / ``_admissions_v1`` /
    ``_equity_v1`` (plus a ``funding_periods`` evidence list on positions).
    """

    variant: str
    summary: dict[str, Any]
    positions: list[dict[str, Any]]
    events: list[dict[str, Any]]
    equity_curve: list[dict[str, Any]]
    diagnostics: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# load_inputs — read-only frozen data intake
# ---------------------------------------------------------------------------


def load_inputs(
    duckdb_path: Path | str = DEFAULT_RESEARCH_DB,
    candles_roots: Sequence[Path | str] = DEFAULT_CANDLES_ROOTS,
) -> ReplayInputs:
    """Load and validate the frozen replay inputs (strictly read-only).

    Validates 325 signals / 25 symbols / 1689 funding rows (raises on
    mismatch) and REPORTS the deduped bar count against
    :data:`REFERENCE_BARS_COUNT` (501 920) either way.  REQUIRED_WINDOW_GAPS
    and FUNDING_WINDOW_GAP are fail-closed (03 §4.15/§10.4).
    """
    import duckdb  # lazy: tiny-fixture tests need no driver

    db_path = Path(duckdb_path)
    roots = tuple(Path(r) for r in candles_roots)
    if not db_path.is_file():
        raise ReplayInputError(f"research duckdb not found: {db_path}")

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        report: dict[str, Any] = {
            "duckdb_path": str(db_path),
            "candles_roots": [str(r) for r in roots],
        }

        # -- snapshot metadata (03 §5) ---------------------------------
        meta = con.execute(
            "SELECT epoch_ms(snapshot_time_utc), total_rows "
            "FROM metadata.me_v3_oos2_snapshots_v1 WHERE snapshot_id = ?",
            [DATASET_SNAPSHOT_ID],
        ).fetchall()
        if len(meta) != 1 or meta[0][1] != SNAPSHOT_TOTAL_ROWS:
            raise ReplayInputError(
                f"snapshot metadata mismatch: {meta!r} (expected 1 row, "
                f"total_rows={SNAPSHOT_TOTAL_ROWS})"
            )
        snapshot_time_ms = int(meta[0][0])

        # -- signals (03 §4.1) -----------------------------------------
        rows = con.execute(
            "SELECT event_key, symbol, asset_class, "
            "       epoch_us(signal_time), epoch_us(captured_at), "
            "       epoch_us(available_at), required_start_ms, "
            "       required_end_ms, full_required_end_ms, snapshot_end_ms "
            "FROM replay.r16_signal_universe_v1 "
            "WHERE asset_class IN ('EQUITY','ETF','COMMODITY') "
            "  AND snapshot_id = ? "
            "ORDER BY signal_time, event_key",
            [DATASET_SNAPSHOT_ID],
        ).fetchall()
        signals = tuple(
            ReplaySignal(
                event_key=str(r[0]),
                symbol=str(r[1]),
                asset_class=str(r[2]),
                signal_us=int(r[3]),
                available_us=int(r[5]),
                required_start_ms=int(r[6]),
                required_end_ms=int(r[7]),
                snapshot_end_ms=int(r[9]),
                full_required_end_ms=int(r[8]),
            )
            for r in rows
        )
        symbols = sorted({s.symbol for s in signals})
        if len(signals) != EXPECTED_SIGNALS:
            raise ReplayInputError(
                f"NON_CRYPTO universe mismatch: {len(signals)} signals "
                f"(expected {EXPECTED_SIGNALS})"
            )
        if len({s.event_key for s in signals}) != EXPECTED_SIGNALS:
            raise ReplayInputError("duplicate event_key in the signal universe")
        if len(symbols) != EXPECTED_SYMBOLS:
            raise ReplayInputError(
                f"universe symbol mismatch: {len(symbols)} (expected "
                f"{EXPECTED_SYMBOLS})"
            )
        cutoffs = {s.snapshot_end_ms for s in signals}
        if len(cutoffs) != 1:
            raise ReplayInputError(f"mixed cutoffs: {sorted(cutoffs)!r}")
        cutoff_ms = cutoffs.pop()
        if cutoff_ms != (snapshot_time_ms // MS_PER_MINUTE) * MS_PER_MINUTE:
            raise ReplayInputError(
                f"cutoff {cutoff_ms} is not the snapshot minute "
                f"{snapshot_time_ms}"
            )
        # Window sanity (structural only — an end-of-dataset window is NOT
        # invalid: ``required_end_ms`` is already clipped at the snapshot and
        # signals whose FULL window extends past the snapshot are admitted
        # normally and right-censored at cutoff, exactly like the reference).
        for s in signals:
            if not (
                s.signal_us <= s.available_us <= snapshot_time_ms * 1000 + 999
                and s.required_start_ms % MS_PER_MINUTE == 0
                and s.required_end_ms % MS_PER_MINUTE == 0
                and 0 <= s.required_start_ms < s.required_end_ms
            ):
                raise ReplayInputError(f"invalid signal window: {s!r}")
        right_censored_capable = [
            s.event_key for s in signals
            if s.full_required_end_ms is not None
            and s.full_required_end_ms > s.required_end_ms
        ]
        report["right_censored_capable_signals"] = len(right_censored_capable)
        report["right_censored_capable_event_keys"] = right_censored_capable
        report["signals"] = len(signals)
        report["symbols"] = len(symbols)
        report["symbol_names"] = symbols
        report["cutoff_ms"] = cutoff_ms

        # -- candles: DuckDB table ∪ parquet folders, deduped ----------
        symbol_list = ",".join("'" + s.replace("'", "''") + "'" for s in symbols)
        table_sql = (
            "SELECT symbol, open_ms, close_ms_exclusive, open_price, "
            "high_price, low_price, close_price, volume, turnover "
            "FROM market_data.bybit_candles_1m "
            "WHERE exchange='bybit' AND category='linear' "
            f"  AND symbol IN ({symbol_list})"
        )
        raw_rows: list[tuple[Any, ...]] = list(con.execute(table_sql).fetchall())
        report["bars_duckdb_table"] = len(raw_rows)
        bars_parquet = 0
        for root in roots:
            if not root.is_dir():
                raise ReplayInputError(f"missing parquet root: {root}")
            glob = (root.as_posix().replace("'", "''") + "/**/*.parquet")
            parquet_sql = (
                "SELECT symbol, open_ms, close_ms_exclusive, "
                'CAST("open" AS DECIMAL(38,18)), '
                "CAST(high AS DECIMAL(38,18)), "
                "CAST(low AS DECIMAL(38,18)), "
                'CAST("close" AS DECIMAL(38,18)), '
                "CAST(volume AS DECIMAL(38,18)), "
                "CAST(turnover AS DECIMAL(38,18)) "
                f"FROM read_parquet('{glob}') "
                "WHERE exchange='bybit' AND category='linear' "
                "  AND interval='1' "
                f"  AND symbol IN ({symbol_list})"
            )
            part = con.execute(parquet_sql).fetchall()
            bars_parquet += len(part)
            raw_rows.extend(part)
        report["bars_parquet"] = bars_parquet

        bars: dict[tuple[str, int], execution.Candle] = {}
        identical_duplicates = 0
        conflicting: list[tuple[str, int]] = []
        for r in raw_rows:
            key = (str(r[0]), int(r[1]))
            values = tuple(r[2:])
            existing = bars.get(key)
            if existing is not None:
                prev = (
                    existing.close_ms, float(existing.open), float(existing.high),
                    float(existing.low), float(existing.close),
                    float(existing.volume),
                )
                cur = (
                    int(r[2]), float(r[3]), float(r[4]), float(r[5]),
                    float(r[6]), float(r[7]),
                )
                if prev == cur:
                    identical_duplicates += 1
                    continue
                conflicting.append(key)
                continue
            turnover = r[8]
            if turnover is None or float(turnover) < 0:
                raise MissingDataError(f"invalid turnover for {key}: {r[8]!r}")
            candle = execution.Candle(
                open_ms=int(r[1]),
                close_ms=int(r[2]),
                open=float(r[3]),
                high=float(r[4]),
                low=float(r[5]),
                close=float(r[6]),
                volume=float(r[7]),
            )
            execution.validate_candle(candle)  # fail-closed sanity (03 §5)
            bars[key] = candle
        if conflicting:
            raise ReplayInputError(
                f"{len(conflicting)} conflicting (symbol, open_ms) candle keys, "
                f"e.g. {conflicting[:5]!r}"
            )
        report["bars_raw_rows"] = len(raw_rows)
        report["bars_deduplicated_identical"] = identical_duplicates
        report["bars_conflicting_keys"] = 0
        report["bars_total_deduped"] = len(bars)
        report["bars_reference_expected"] = REFERENCE_BARS_COUNT
        report["bars_match_reference"] = len(bars) == REFERENCE_BARS_COUNT
        per_symbol: dict[str, int] = {}
        for sym, _open_ms in bars:
            per_symbol[sym] = per_symbol.get(sym, 0) + 1
        report["bars_per_symbol"] = dict(sorted(per_symbol.items()))

        # -- REQUIRED_WINDOW_GAPS (fail-closed, 03 §4.1/§5) -------------
        gaps_events = 0
        gaps_missing = 0
        gap_examples: list[tuple[str, str, int]] = []
        for s in signals:
            missing = 0
            for t in range(s.required_start_ms, s.required_end_ms, MS_PER_MINUTE):
                if (s.symbol, t) not in bars:
                    missing += 1
            if missing:
                gaps_events += 1
                gaps_missing += missing
                if len(gap_examples) < 10:
                    gap_examples.append((s.symbol, s.event_key, missing))
        report["required_window_events_with_gaps"] = gaps_events
        report["required_window_missing_bars"] = gaps_missing
        if gaps_missing:
            raise MissingDataError(
                f"REQUIRED_WINDOW_GAPS events={gaps_events} "
                f"missing_bars_in_windows={gaps_missing} examples={gap_examples}"
            )

        # -- funding (03 §4.15) ----------------------------------------
        frows = con.execute(
            "SELECT symbol, funding_time_ms, funding_rate "
            "FROM funding.r16_history_merged_v2 "
            "WHERE exchange='bybit' AND category='linear' "
            f"  AND symbol IN ({symbol_list}) "
            "ORDER BY symbol, funding_time_ms"
        ).fetchall()
        funding: dict[tuple[str, int], float] = {}
        times: dict[str, list[int]] = {}
        for sym, ts, rate in frows:
            if ts is None or rate is None:
                raise ReplayInputError(f"NULL funding row: {(sym, ts, rate)!r}")
            ts = int(ts)
            value = float(rate)
            if ts % MS_PER_MINUTE != 0 or not math.isfinite(value):
                raise ReplayInputError(f"invalid funding row: {(sym, ts, rate)!r}")
            key = (str(sym), ts)
            if key in funding:
                raise ReplayInputError(f"duplicate funding key: {key!r}")
            funding[key] = value
            times.setdefault(str(sym), []).append(ts)
        if len(funding) != EXPECTED_FUNDING_ROWS:
            raise ReplayInputError(
                f"funding rows mismatch: {len(funding)} (expected "
                f"{EXPECTED_FUNDING_ROWS})"
            )
        report["funding_rows"] = len(funding)

        # -- FUNDING_WINDOW_GAP cadence control (fail-closed) ----------
        cadence_special = {"XAGUSDT", "XAUUSDT"}
        funding_window_gaps = 0
        for s in signals:
            ts = times.get(s.symbol, [])
            cadence = (4 if s.symbol in cadence_special else 8) * 3600 * 1000
            a = bisect.bisect_right(ts, s.required_start_ms) - 1
            b = bisect.bisect_right(ts, s.required_end_ms) - 1
            ok = (
                a >= 0 and b >= a
                and s.required_start_ms - ts[a] <= cadence
                and s.required_end_ms - ts[b] <= cadence
                and all(
                    y - x <= cadence
                    for x, y in zip(ts[a:b], ts[a + 1:b + 1])
                )
            )
            if not ok:
                funding_window_gaps += 1
        report["funding_window_gaps"] = funding_window_gaps
        if funding_window_gaps:
            raise MissingDataError(
                f"FUNDING_WINDOW_GAP events={funding_window_gaps}"
            )

        # -- instruments (informational only) --------------------------
        try:
            inst_total = con.execute(
                "SELECT count(*) FROM reference.bybit_instruments"
            ).fetchone()[0]
            inst_matching = con.execute(
                "SELECT count(*) FROM reference.bybit_instruments "
                f"WHERE symbol IN ({symbol_list})"
            ).fetchone()[0]
        except Exception as exc:  # pragma: no cover - informational only
            inst_total, inst_matching = None, f"unavailable: {exc}"
        report["instrument_rows_total"] = inst_total
        report["instrument_rows_matching_universe"] = inst_matching
    finally:
        con.close()

    return ReplayInputs(
        signals=signals,
        bars=bars,
        funding=funding,
        cutoff_ms=cutoff_ms,
        report=report,
    )


# ---------------------------------------------------------------------------
# run_variant — the replay itself (all math via execution/funding/accounting)
# ---------------------------------------------------------------------------


def run_variant(inputs: ReplayInputs, variant_params: VariantParams) -> ReplayOutput:
    """Replay ONE variant over the validated inputs (03 §4 semantics).

    Decision order per minute (03 §4.2–§4.6, §6; reference run documented
    behaviour): funding booked for previously-open positions → exits on the
    completed candle (SL first, gap rule, TP, timeout close proxy; zero
    volume = touch/no-fill and the timeout WAITS) → newly ready signals in
    FIFO ``(signal_time, event_key)`` order evaluated TTL → SYMBOL_ALREADY_OPEN
    → SYMBOL_COOLDOWN_12H → CAPACITY (pending) → entry bar → zero volume
    (pending) → NONPOSITIVE_BALANCE → entry fill.

    Every number routes through the package modules: entry/exit fills,
    fees, stop/target/deadline and SL-first exit evaluation from
    ``execution.py``; signed funding from ``funding.py``; closed net PnL
    from ``accounting.closed_net_pnl`` (slippage is embedded in the fill
    prices, so ``TradeFills.slippage_usd = 0`` — no double counting).
    """
    params = variant_params
    if params.variant not in protocol.VARIANTS:
        raise ValueError(f"unknown variant: {params.variant!r}")
    stop_frac = params.stop_fraction
    tp_frac = params.take_profit_fraction
    hold_s = params.holding_s

    signals = sorted(
        inputs.signals, key=lambda s: (s.ready_ms, s.signal_us, s.event_key)
    )
    cutoff = inputs.cutoff_ms
    bars = inputs.bars
    funding_rates = inputs.funding

    active: dict[str, dict[str, Any]] = {}  # symbol -> position record
    last_entry: dict[str, int] = {}
    pending: list[ReplaySignal] = []
    trades: list[dict[str, Any]] = []
    admissions: list[dict[str, Any]] = []
    curve: list[dict[str, Any]] = []

    cash = protocol.INITIAL_BALANCE
    peak = protocol.INITIAL_BALANCE
    peak_balance = protocol.INITIAL_BALANCE
    dd = 0.0
    dd_balance = 0.0
    max_exposure = 0.0
    max_open = 0

    def admit(s: ReplaySignal, t: int, status: str, reason: str) -> None:
        admissions.append({
            "variant": params.alias,
            "event_key": s.event_key,
            "symbol": s.symbol,
            "asset_class": s.asset_class,
            "signal_us": s.signal_us,
            "available_us": s.available_us,
            "decision_ms": t,
            "status": status,
            "reason": reason,
        })

    if not signals:
        raise ReplayInputError("empty signal universe")
    start = min(s.ready_ms for s in signals)
    cursor = 0  # index of the next pre-sorted signal to move into pending

    for t in range(start, cutoff + 1, MS_PER_MINUTE):
        # -- funding (before exits) + exits on the candle closing at t --
        for sym, p in list(active.items()):
            rate = funding_rates.get((sym, t))
            if rate is not None:
                # R16-parity funding (03 §4.15): the historical rate of THIS
                # minute, on the fixed entry-notional basis.  A positive rate
                # credits the SHORT.  The RateObservation is bound to its own
                # funding_timestamp — one rate never covers several periods.
                observation = funding_mod.RateObservation(
                    rate=float(rate),
                    observed_at_ms=t,
                    source="funding.r16_history_merged_v2",
                    funding_timestamp_ms=t,
                )
                amount = funding_mod.compute_signed_amount(
                    observation.rate, p["entry_notional"], funding_mod.DIRECTION_SHORT
                )
                obligation = funding_mod.FundingObligation(
                    position_key=p["event_key"],
                    instrument_id=sym,
                    funding_timestamp=observation.funding_timestamp_ms,
                    rate=observation.rate,
                    rate_observed_at=observation.observed_at_ms,
                    rate_source=observation.source,
                    processed_at=t,
                    amount=amount,
                    notional_basis=p["entry_notional"],
                    status=funding_mod.OBLIGATION_STATUS_SETTLED,
                )
                if (p["event_key"], t) in p["funding_seen"]:
                    raise ReplayInputError(
                        f"duplicate funding obligation {p['event_key']} @ {t}"
                    )
                p["funding_seen"].add((p["event_key"], t))
                p["funding_obligations"].append(obligation)
                p["funding_periods"].append(
                    {"funding_timestamp_ms": t, "rate": observation.rate,
                     "amount": amount}
                )
                cash += amount
                p["funding_signed"] += amount
                p["funding_count"] += 1

            candle = bars.get((sym, t - MS_PER_MINUTE))
            if candle is None:
                raise MissingDataError(
                    f"ACTIVE_PATH_MISSING {params.alias} {sym} "
                    f"{t - MS_PER_MINUTE}; deadline={p['deadline_ms']}"
                )
            p["mark_price"] = candle.close  # mark updates on zero volume too
            evaluation = execution.evaluate_exit_candle(p["terms"], candle)
            if evaluation.fill is None:
                # touch/no-fill (zero volume) or nothing triggered yet —
                # a zero-volume deadline bar makes the timeout WAIT.
                continue
            fill = evaluation.fill
            closed_fills = accounting.TradeFills(
                entry_fill=p["entry_price"],
                exit_fill=fill.fill_price,
                qty=p["quantity"],
                entry_fee=p["entry_fee"],
                exit_fee=fill.exit_fee,
                slippage_usd=0.0,  # slippage is embedded in the fill prices
                funding_signed=p["funding_signed"],
            )
            gross = accounting.gross_pnl(closed_fills)
            net = accounting.closed_net_pnl(closed_fills)
            cash += gross - fill.exit_fee  # entry fee already left cash at entry
            p.update(
                status="CLOSED",
                close_ms=fill.exit_at_ms,
                exit_reason=fill.reason,
                exit_reference=fill.ref_price,
                exit_price=fill.fill_price,
                exit_fee=fill.exit_fee,
                gross_pnl=gross,
                net_pnl=net,
                r_multiple=net / p["risk_usdt"] if p["risk_usdt"] else float("nan"),
                mark_price=fill.ref_price,
                unrealized_pnl=0.0,
            )
            trades.append(p)
            del active[sym]

        # -- FIFO pending intake + admission decisions -----------------
        while cursor < len(signals) and signals[cursor].ready_ms <= t:
            pending.append(signals[cursor])
            cursor += 1
        pending.sort(key=lambda s: (s.signal_us, s.event_key))
        retry: list[ReplaySignal] = []
        for s in pending:
            sym = s.symbol
            if s.is_expired(t):
                admit(s, t, "EXPIRED", "ENTRY_TTL")
                continue
            if sym in active:
                admit(s, t, "SYMBOL_REJECTED", "SYMBOL_ALREADY_OPEN")
                continue
            last = last_entry.get(sym)
            if last is not None and t - last < protocol.COOLDOWN_S * 1000:
                admit(s, t, "SYMBOL_REJECTED", "SYMBOL_COOLDOWN_12H")
                continue
            if len(active) >= protocol.MAX_OPEN_POSITIONS:
                retry.append(s)  # non-terminal: retried next minute
                continue
            candle = bars.get((sym, t - MS_PER_MINUTE))
            if candle is None:
                raise MissingDataError(
                    f"ENTRY_PATH_MISSING {params.alias} {sym} {t - MS_PER_MINUTE}"
                )
            if not candle.is_positive_volume:
                retry.append(s)  # touch/no-fill entry bar (03 §4.2)
                continue
            if cash <= 0:
                admit(s, t, "RISK_REJECTED", "NONPOSITIVE_BALANCE")
                continue
            entry_signal = execution.EntrySignal(
                source_event_key=s.event_key,
                symbol=sym,
                signal_time_ms=s.signal_time_ms,
                available_at_ms=s.available_at_ms,
                variant=params.variant,
                cash=cash,
            )
            evaluation = execution.evaluate_entry_minute(
                entry_signal, t, candle, capacity_available=True
            )
            if evaluation.outcome == execution.OUTCOME_ENTERED:
                fill = evaluation.entry
                assert fill is not None
                terms = execution.position_terms(
                    s.event_key,
                    fill,
                    stop_fraction=stop_frac,
                    take_profit_fraction=tp_frac,
                    holding_s=hold_s,
                )
                p = {
                    "variant": params.alias,
                    "event_key": s.event_key,
                    "symbol": sym,
                    "asset_class": s.asset_class,
                    "signal_us": s.signal_us,
                    "available_us": s.available_us,
                    "entered_ms": t,
                    "deadline_ms": terms.deadline_ms,
                    "entry_reference": fill.entry_ref_price,
                    "entry_price": fill.entry_fill_price,
                    "entry_notional": fill.notional,
                    "quantity": fill.quantity,
                    "balance_before": cash,
                    "risk_usdt": fill.risk_usdt,
                    "entry_fee": fill.entry_fee,
                    "stop_price": terms.stop_price,
                    "target_price": terms.target_price,
                    "funding_signed": 0.0,
                    "funding_count": 0,
                    "mark_price": fill.entry_ref_price,
                    "status": "OPEN",
                    "close_ms": None,
                    "exit_reason": None,
                    "exit_reference": None,
                    "exit_price": None,
                    "exit_fee": None,
                    "gross_pnl": None,
                    "net_pnl": None,
                    "r_multiple": None,
                    "unrealized_pnl": None,
                    "funding_periods": [],
                    "funding_obligations": [],
                    "funding_seen": set(),
                    "terms": terms,
                }
                active[sym] = p
                cash -= fill.entry_fee
                last_entry[sym] = t
                admit(s, t, "ENTERED", "")
            elif evaluation.outcome == execution.OUTCOME_RETRY_ZERO_VOLUME:
                retry.append(s)  # unreachable: volume checked above
            elif evaluation.outcome == execution.OUTCOME_ENTRY_PATH_MISSING:
                raise MissingDataError(
                    f"ENTRY_PATH_MISSING {params.alias} {sym} {t - MS_PER_MINUTE}"
                )
            else:  # pragma: no cover - expiry handled before capacity
                raise ReplayInputError(
                    f"unexpected entry outcome {evaluation.outcome!r}"
                )
        pending = retry

        # -- minute-end portfolio snapshot (03 §4.17–§4.19) ------------
        unreal = sum(
            (p["entry_price"] - p["mark_price"]) * p["quantity"]
            for p in active.values()
        )
        equity = cash + unreal
        peak = max(peak, equity)
        peak_balance = max(peak_balance, cash)
        dd = max(dd, (peak - equity) / peak)
        dd_balance = max(dd_balance, (peak_balance - cash) / peak_balance)
        exposure = sum(
            p["mark_price"] * p["quantity"] for p in active.values()
        )
        max_exposure = max(
            max_exposure, exposure / equity if equity > 0 else math.inf
        )
        max_open = max(max_open, len(active))
        curve.append({
            "variant": params.alias,
            "time_ms": t,
            "balance": cash,
            "equity": equity,
            "open_positions": len(active),
            "gross_exposure": exposure,
            "drawdown_pct": 100 * (peak - equity) / peak,
        })

    # -- cutoff outcomes for everything still pending ------------------
    for s in pending + signals[cursor:]:
        expired = s.expires_ms() <= cutoff
        admit(
            s,
            cutoff,
            "EXPIRED" if expired else "PENDING_AT_CUTOFF",
            "ENTRY_TTL" if expired else "RIGHT_CENSORED",
        )

    # -- right-censored positions stay OPEN (03 §4.14) -----------------
    # No artificial closing at cutoff: mark from the last admissible candle
    # observation (``p['mark_price']``), unrealized from that mark.  This is
    # exactly the reference behaviour for positions whose holding window
    # extends past the snapshot end (deadline > cutoff), and equally for any
    # position still open at cutoff for any other reason.
    for p in active.values():
        p["unrealized_pnl"] = (p["entry_price"] - p["mark_price"]) * p["quantity"]
        p["right_censored"] = True
        trades.append(p)

    closed = [p for p in trades if p["status"] == "CLOSED"]
    nets = [p["net_pnl"] for p in closed]
    gains = sum(n for n in nets if n > 0)
    losses = -sum(n for n in nets if n < 0)

    # -- hard invariants (03 §6/§10) -----------------------------------
    if len(admissions) != len(signals) or len({a["event_key"] for a in admissions}) != len(signals):
        raise ReplayInputError("admission cardinality invariant failed")
    if len(trades) != sum(1 for a in admissions if a["status"] == "ENTERED"):
        raise ReplayInputError("trade cardinality invariant failed")
    if not all(p["close_ms"] is None or p["close_ms"] > p["entered_ms"] for p in trades):
        raise ReplayInputError("same-bar exit invariant failed")
    expected_cash = (
        protocol.INITIAL_BALANCE
        + sum(nets)
        + sum(p["funding_signed"] - p["entry_fee"] for p in active.values())
    )
    cash_delta = cash - expected_cash
    if abs(cash_delta) >= 1e-6:
        raise ReplayInputError(
            f"cash reconciliation failed: delta={cash_delta!r}"
        )

    summary: dict[str, Any] = {
        "variant": params.alias,
        "sl_pct": params.sl_pct,
        "sizing": params.sizing,
        "signals": len(signals),
        "entered": len(trades),
        "closed": len(closed),
        "open_positions": len(active),
        "closed_net_pnl": sum(nets),
        "avg_r": (
            sum(p["r_multiple"] for p in closed) / len(closed) if closed else None
        ),
        "win_rate": (
            100 * sum(1 for n in nets if n > 0) / len(nets) if nets else None
        ),
        "profit_factor": gains / losses if losses else None,
        "balance": cash,
        "equity": cash + sum(p["unrealized_pnl"] for p in active.values()),
        "funding_signed": sum(p["funding_signed"] for p in trades),
        "max_equity_dd_pct": dd * 100,
        "max_balance_dd_pct": dd_balance * 100,
        "max_open": max_open,
        "max_gross_exposure_pct": max_exposure * 100,
        "expired": sum(1 for a in admissions if a["status"] == "EXPIRED"),
        "pending_at_cutoff": sum(
            1 for a in admissions if a["status"] == "PENDING_AT_CUTOFF"
        ),
        "delayed_timeouts": sum(
            1 for p in closed if p["exit_reason"] == "TIMEOUT_DELAYED"
        ),
    }

    # -- output rows (frozen schemas + funding evidence) ---------------
    positions: list[dict[str, Any]] = []
    for p in trades:
        row = {
            "variant": params.alias,
            "event_key": p["event_key"],
            **{name: p[name] for name in POSITION_FIELDS},
            "right_censored": bool(p.get("right_censored", False)),
            "funding_periods": list(p["funding_periods"]),
        }
        positions.append(row)

    diagnostics = {
        "cash_reconciliation_expected": expected_cash,
        "cash_reconciliation_delta": cash_delta,
        "curve_minutes": len(curve),
        "first_curve_minute": curve[0]["time_ms"] if curve else None,
        "last_curve_minute": curve[-1]["time_ms"] if curve else None,
        "right_censored_open_positions": [
            p["event_key"] for p in active.values()
        ],
        "open_positions_deadline_beyond_cutoff": [
            p["event_key"] for p in active.values()
            if p["deadline_ms"] > cutoff
        ],
    }
    return ReplayOutput(
        variant=params.alias,
        summary=summary,
        positions=positions,
        events=list(admissions),
        equity_curve=curve,
        diagnostics=diagnostics,
    )


def run_full_replay(
    duckdb_path: Path | str = DEFAULT_RESEARCH_DB,
    candles_roots: Sequence[Path | str] = DEFAULT_CANDLES_ROOTS,
    inputs: ReplayInputs | None = None,
) -> dict[str, ReplayOutput]:
    """Run the replay for A/B/C/D (keys 'A'..'D'; ``output.variant`` = alias).

    Loads the frozen inputs once (unless given) and replays every variant
    with :data:`VARIANT_PARAMS` — no tuning, no reference-driven adjustment.
    """
    if inputs is None:
        inputs = load_inputs(duckdb_path, candles_roots)
    outputs: dict[str, ReplayOutput] = {}
    for letter in protocol.VARIANTS:
        outputs[letter] = run_variant(inputs, VARIANT_PARAMS[letter])
    return outputs


# ---------------------------------------------------------------------------
# Parity comparison
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Discrepancy:
    """One classified replay-vs-reference difference, with magnitude."""

    layer: str
    key: tuple[Any, ...]
    field: str
    reference_value: Any
    candidate_value: Any
    delta: float | None
    relative_delta: float | None
    within_tolerance: bool
    reference_row: Mapping[str, Any] | None = None
    candidate_row: Mapping[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "key": list(self.key),
            "field": self.field,
            "reference_value": self.reference_value,
            "candidate_value": self.candidate_value,
            "delta": self.delta,
            "relative_delta": self.relative_delta,
            "abs_magnitude": abs(self.delta) if self.delta is not None else None,
            "within_tolerance": self.within_tolerance,
            "classification": classify_discrepancy(self),
        }


DISCREPANCY_CLASSES = (
    "IMPLEMENTATION_DEFECT",
    "REFERENCE_DEFECT",
    "INTENTIONAL_APPROVED_DIFFERENCE",
    "PRECISION_DIFFERENCE",
    "MISSING_EVIDENCE",
)


def _row_invariant_violation(row: Mapping[str, Any]) -> bool:
    """True when a reference/candidate row violates its OWN documented math.

    Position rows (03 §7): ``net = gross − entry_fee − exit_fee +
    funding_signed``, ``gross = (entry_price − exit_price) × qty``,
    ``r_multiple = net / risk_usdt``, and ``close_ms is None`` ⇔ OPEN.
    """
    if row.get("net_pnl") is not None and row.get("gross_pnl") is not None:
        try:
            net = float(row["net_pnl"])
            gross = float(row["gross_pnl"])
            expected_net = (
                gross
                - float(row["entry_fee"])
                - float(row["exit_fee"])
                + float(row["funding_signed"])
            )
            if abs(net - expected_net) > 1e-9:
                return True
            if row.get("exit_price") is not None:
                expected_gross = (
                    float(row["entry_price"]) - float(row["exit_price"])
                ) * float(row["quantity"])
                if abs(gross - expected_gross) > 1e-9:
                    return True
            risk = float(row.get("risk_usdt") or 0.0)
            if risk and row.get("r_multiple") is not None:
                if abs(float(row["r_multiple"]) - net / risk) > 1e-9:
                    return True
        except (TypeError, ValueError):
            return True
    status = row.get("status")
    if status in ("OPEN", "CLOSED"):
        if (row.get("close_ms") is None) != (status == "OPEN"):
            return True
    return False


def classify_discrepancy(diff: Any) -> str:
    """Classify ONE replay-vs-reference difference.

    Accepts a :class:`Discrepancy`, a :class:`FieldDifference` or a mapping
    with the same attribute names.  Rules, in order (first match wins):

    1. ``MISSING_EVIDENCE`` — the reference side has no value (``None``) or
       no row at all while the replay produced one: nothing to compare
       against.
    2. ``INTENTIONAL_APPROVED_DIFFERENCE`` — the field is registered in
       :data:`INTENTIONAL_DIFFERENCE_REGISTRY` (contract-mandated
       divergence, see the module docstring).
    3. ``PRECISION_DIFFERENCE`` — numeric, non-zero, but inside the
       tolerance band the comparison already resolved (float noise).
    4. ``REFERENCE_DEFECT`` — the reference row violates its own documented
       invariants while the replay row does not (positive evidence against
       the reference).
    5. ``IMPLEMENTATION_DEFECT`` — everything else (exact-field mismatch,
       count mismatch, out-of-band numeric delta).  The default blames the
       NEW implementation until proven otherwise — discrepancies are
       findings, never tuned away.

    ``MISSING_EVIDENCE`` for row-level keys (a whole position/event/curve
    row absent on one side) is handled by :func:`compare_to_reference`.
    """

    def _get(name: str, default: Any = None) -> Any:
        if isinstance(diff, Mapping):
            return diff.get(name, default)
        return getattr(diff, name, default)

    field_name = _get("field", "")
    ref = _get("reference_value")
    cand = _get("candidate_value")
    if ref is None and cand is not None:
        return "MISSING_EVIDENCE"
    if field_name in INTENTIONAL_DIFFERENCE_REGISTRY:
        return "INTENTIONAL_APPROVED_DIFFERENCE"
    delta = _get("delta")
    within = bool(_get("within_tolerance", False))
    if (
        isinstance(delta, (int, float))
        and not isinstance(delta, bool)
        and delta != 0
        and within
    ):
        return "PRECISION_DIFFERENCE"
    ref_row = _get("reference_row")
    cand_row = _get("candidate_row")
    if isinstance(ref_row, Mapping) and isinstance(cand_row, Mapping):
        if _row_invariant_violation(ref_row) and not _row_invariant_violation(cand_row):
            return "REFERENCE_DEFECT"
    return "IMPLEMENTATION_DEFECT"


class ParityComparator(MetricComparator):
    """``MetricComparator`` extended with field-subset layer comparisons.

    The frozen comparators (``compare_events`` / ``compare_positions`` /
    ``compare_equity_curves`` / ``compare_summaries``) are used wherever the
    shape matches; the 12 parity layers need field subsets and go through
    :meth:`compare_layer` (same row comparison, same tolerance resolution).
    """

    def compare_layer(
        self,
        kind: str,
        reference_rows: Sequence[Mapping[str, Any]],
        candidate_rows: Sequence[Mapping[str, Any]],
        key_fields: tuple[str, ...],
        fields: Sequence[str],
    ) -> ComparisonResult:
        return self._compare_rows(kind, reference_rows, candidate_rows, key_fields, tuple(fields))


def _rows_for(rows: Sequence[Mapping[str, Any]], alias: str) -> list[Mapping[str, Any]]:
    return [dict(r) for r in rows if r.get("variant") == alias]


def compare_to_reference(
    outputs: Mapping[str, ReplayOutput],
    tolerance: TolerancePolicy | None = None,
    *,
    reference_run: ReferenceRun | None = None,
    duckdb_path: Path | str = DEFAULT_RESEARCH_DB,
) -> dict[str, Any]:
    """Structured parity report of the replay against the frozen reference.

    Reuses ``replay.MetricComparator`` for row comparison and its
    ``TolerancePolicy`` (``R16_R23_PARITY_TOLERANCE_V1`` — flagged
    ``AWAITING_OWNER_APPROVAL``).  Every difference is classified by
    :func:`classify_discrepancy` with its magnitude; nothing is tuned away.
    """
    policy = tolerance or DEFAULT_TOLERANCE_POLICY
    if reference_run is None:
        reference_run = ReferenceLoader(db_path=duckdb_path).load_run(
            R23_PRIMARY_RUN_ID
        )
    comparator = ParityComparator(policy)

    variants_report: dict[str, Any] = {}
    discrepancies: list[dict[str, Any]] = []
    layer_verdicts: dict[str, bool] = {}
    overall = True

    def _consume(result: ComparisonResult, layer: str,
                 ref_rows: Sequence[Mapping[str, Any]],
                 cand_rows: Sequence[Mapping[str, Any]],
                 key_fields: tuple[str, ...]) -> dict[str, Any]:
        nonlocal overall
        ref_index = {tuple(r.get(f) for f in key_fields): r for r in ref_rows}
        cand_index = {tuple(r.get(f) for f in key_fields): r for r in cand_rows}
        for key in result.missing_keys:
            discrepancies.append(Discrepancy(
                layer=layer, key=key, field="__row__",
                reference_value=ref_index.get(key), candidate_value=None,
                delta=None, relative_delta=None, within_tolerance=False,
                reference_row=ref_index.get(key),
            ).as_dict())
        for key in result.extra_keys:
            discrepancies.append(Discrepancy(
                layer=layer, key=key, field="__row__",
                reference_value=None, candidate_value=cand_index.get(key),
                delta=None, relative_delta=None, within_tolerance=False,
                candidate_row=cand_index.get(key),
            ).as_dict())
        for d in result.differences:
            key = tuple(d.key)
            discrepancies.append(Discrepancy(
                layer=layer, key=key, field=d.field,
                reference_value=d.reference_value,
                candidate_value=d.candidate_value,
                delta=d.delta, relative_delta=d.relative_delta,
                within_tolerance=d.within_tolerance,
                reference_row=ref_index.get(key),
                candidate_row=cand_index.get(key),
            ).as_dict())
        overall = overall and result.within_tolerance
        return result.as_dict()

    for letter, output in sorted(outputs.items()):
        alias = output.variant
        ref_events = _rows_for(reference_run.events, alias)
        ref_positions = _rows_for(reference_run.positions, alias)
        ref_curve = _rows_for(reference_run.equity_curve, alias)
        ref_summary = reference_run.summaries.get(alias)
        if ref_summary is None:
            raise ReplayInputError(
                f"reference run {reference_run.run_id} has no summary for {alias}"
            )
        cand_summary = {alias: output.summary}
        ref_summaries = {alias: dict(ref_summary.values)}

        layers: dict[str, Any] = {}
        verdicts: dict[str, bool] = {}
        for name, source, key_fields, fields in PARITY_LAYERS:
            if source == "events":
                result = comparator.compare_layer(
                    name, ref_events, output.events, key_fields, fields
                )
            elif source == "positions":
                result = comparator.compare_layer(
                    name, ref_positions, output.positions, key_fields, fields
                )
            elif source == "equity_curve":
                result = comparator.compare_layer(
                    name, ref_curve, output.equity_curve, key_fields, fields
                )
            else:  # summary
                result = comparator.compare_layer(
                    name,
                    [dict(v, variant=k) for k, v in ref_summaries.items()],
                    [dict(v, variant=k) for k, v in cand_summary.items()],
                    key_fields, fields,
                )
            layers[name] = _consume(
                result, name,
                ref_events if source == "events" else
                ref_positions if source == "positions" else
                ref_curve if source == "equity_curve" else
                [dict(v, variant=k) for k, v in ref_summaries.items()],
                output.events if source == "events" else
                output.positions if source == "positions" else
                output.equity_curve if source == "equity_curve" else
                [dict(v, variant=k) for k, v in cand_summary.items()],
                key_fields,
            )
            verdicts[name] = result.within_tolerance
            layer_verdicts[name] = layer_verdicts.get(name, True) and result.within_tolerance

        # -- full-shape extras ----------------------------------------
        full = {
            "summary_parity": _consume(
                comparator.compare_summaries(ref_summaries, cand_summary),
                "summary_parity",
                [dict(v, variant=k) for k, v in ref_summaries.items()],
                [dict(v, variant=k) for k, v in cand_summary.items()],
                ("variant",),
            ),
            "position_full_parity": _consume(
                comparator.compare_positions(ref_positions, output.positions),
                "position_full_parity", ref_positions, output.positions,
                ("variant", "event_key"),
            ),
            "equity_curve_full_parity": _consume(
                comparator.compare_equity_curves(ref_curve, output.equity_curve),
                "equity_curve_full_parity", ref_curve, output.equity_curve,
                ("variant", "time_ms"),
            ),
        }
        variants_report[alias] = {
            "variant_letter": letter,
            "layers": layers,
            "layer_verdicts": verdicts,
            "extra_comparisons": full,
        }

    classified = [dict(d, classification=classify_discrepancy(d)) for d in discrepancies]
    return {
        "reference_run_id": reference_run.run_id,
        "reference_snapshot_id": reference_run.snapshot_id,
        "policy": {
            "name": policy.name,
            "owner_approved": policy.owner_approved,
            "approval_status": policy.approval_status,
        },
        "variants": variants_report,
        "layer_verdicts": layer_verdicts,
        "discrepancies": classified,
        "discrepancy_counts_by_class": {
            cls: sum(1 for d in classified if d["classification"] == cls)
            for cls in DISCREPANCY_CLASSES
        },
        # parity within the (AWAITING_OWNER_APPROVAL) tolerance policy:
        "within_tolerance": overall,
        "all_recorded_differences_within_tolerance": all(
            bool(d["within_tolerance"]) for d in classified
        ),
    }
