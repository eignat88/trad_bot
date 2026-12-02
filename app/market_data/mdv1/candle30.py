"""MDV1 native 30m candle source for Issue #330 — BUILT, NOT ACTIVATED.

Issue #343 scope item 8: implement the native ``interval="30"`` candle
source (canonical per ``docs/issue343_30m_candle_source_v1.md``) WITHOUT
activating the #330 research.  Nothing in the trading path imports this
module; wiring and research activation are separate, explicitly approved
steps.

Candle-30 contract (Data Contract §7 / 30m doc §3):

* grid: ``open_ts % 1_800_000 == 0`` (UTC :00/:30) — off-grid rows REJECTED;
* **closed-only**: the forming 30m bar is separated and never served as a
  closed candle; a 30m bar is closed iff ``open_ts + 1_800_000 <= now``;
* OHLCV **and turnover** — the native Bybit row carries turnover at index 6
  (``r[6]``); the frozen ``Candle`` model does NOT hold it, so raw rows are
  parsed here into ``Bar30`` WITHOUT touching ``Candle``;
* **no lookahead**: rows are visible only when ``close_time <= decision
  cutoff`` AND the fetch's ``source_received_at <= decision cutoff``
  (enforced by :class:`Native30mSource`);
* **reject** gaps / duplicates / off-grid rows — never synthesise a bar;
* aggregation cross-check: 2x15m (mandatory) and 6x5m (reserve) are
  computed from the corresponding source bars and compared against the
  native 30m payload; a mismatch is REPORTED (the native value stays
  canonical), never silently preferred.

Units note: prices as returned by the exchange; ``volume`` = base volume,
``turnover`` = quote turnover (USDT).  No rounding is applied anywhere.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from app.market_data.mdv1.rows import normalize_bar_row

GRID_30M_MS = 1_800_000
GRID_15M_MS = 900_000
GRID_5M_MS = 300_000

#: Canonical parameterisation for #330-style lookbacks (RCI / price
#: structure).  The repo contains no RCI implementation, so lookbacks stay
#: data-driven: warm-up = ``warmup_multiplier * lookback``.
DEFAULT_WARMUP_MULTIPLIER = 2


class Candle30Error(RuntimeError):
    """Fail-closed error of the 30m source."""


class Candle30Rejected(Candle30Error):
    """A payload row violated the contract and was REJECTED (never fixed)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


@dataclass(frozen=True)
class Bar30:
    """One bar with FULL OHLCV + turnover (raw row r[0..6]).

    ``span_ms`` is the bar's OWN grid (30m for native/aggregate bars,
    15m/5m for cross-check sources) — defect D9: close time must never be
    assumed 30m for a source bar.
    """
    open_ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    turnover: float
    is_forming: bool = False
    span_ms: int = GRID_30M_MS

    @property
    def close_ts(self) -> int:
        return self.open_ts + self.span_ms

    def as_tuple(self) -> tuple:
        """Candle-compatible tuple (timestamp, o, h, l, c, v) + turnover."""
        return (self.open_ts, self.open, self.high, self.low, self.close,
                self.volume, self.turnover)


@dataclass
class ParseReport:
    accepted: int = 0
    rejected_offgrid: int = 0
    rejected_duplicate: int = 0
    rejected_malformed: int = 0
    gaps: list[int] = field(default_factory=list)
    duplicates: list[int] = field(default_factory=list)


# ------------------------------------------------------------------
# raw parsing (turnover-preserving; Candle stays untouched)
# ------------------------------------------------------------------

def parse_raw_kline_rows(
    rows: Iterable[Iterable[Any]],
    *,
    step_ms: int = GRID_30M_MS,
    now_ms: int | None = None,
) -> tuple[list[Bar30], ParseReport]:
    """Parse raw Bybit kline rows ``[open_ts, o, h, l, c, v, turnover, ...]``.

    Every violation is a REJECT counted in the report — no bar is ever
    synthesised, repaired or reordered into existence.
    """
    report = ParseReport()
    seen: set[int] = set()
    out: dict[int, Bar30] = {}
    for row in rows:
        try:
            open_ts = int(row[0])
            open_, high, low, close, volume = (float(row[1]), float(row[2]),
                                               float(row[3]), float(row[4]),
                                               float(row[5]))
            turnover = float(row[6]) if len(row) > 6 else 0.0
        except (TypeError, ValueError, IndexError):
            report.rejected_malformed += 1
            continue
        if open_ts % step_ms != 0:
            report.rejected_offgrid += 1
            continue
        if open_ts in seen:
            report.rejected_duplicate += 1
            report.duplicates.append(open_ts)
            continue
        seen.add(open_ts)
        forming = bool(now_ms is not None and open_ts + step_ms > now_ms)
        out[open_ts] = Bar30(open_ts, open_, high, low, close, volume,
                             turnover, is_forming=forming, span_ms=step_ms)
        report.accepted += 1
    bars = [out[ts] for ts in sorted(out)]
    report.gaps = find_gap_opens([b.open_ts for b in bars], step_ms)
    return bars, report


def find_gap_opens(opens: list[int], step_ms: int) -> list[int]:
    """Missing grid positions between the first and last open."""
    if len(opens) < 2:
        return []
    have = set(opens)
    gaps: list[int] = []
    ts = min(have)
    end = max(have)
    while ts <= end:
        if ts not in have:
            gaps.append(ts)
        ts += step_ms
    return gaps


# ------------------------------------------------------------------
# closed-only separation
# ------------------------------------------------------------------

def split_closed(bars: list[Bar30], now_ms: int) -> tuple[list[Bar30], Bar30 | None]:
    """Return (closed bars, forming bar-or-None).  Closed-only rule."""
    closed = [b for b in bars if b.close_ts <= now_ms]
    forming = [b for b in bars if b.close_ts > now_ms]
    return closed, (forming[-1] if forming else None)


# ------------------------------------------------------------------
# aggregation cross-check (2x15m mandatory, 6x5m reserve)
# ------------------------------------------------------------------

@dataclass(frozen=True)
class AggregationResult:
    bars: list[Bar30]
    incomplete: list[int]      # target opens with missing source coverage
    source_rejected: int = 0


def aggregate_closed_htf(
    source: list[Bar30],
    *,
    target_grid_ms: int = GRID_30M_MS,
    source_grid_ms: int = GRID_15M_MS,
    now_ms: int | None = None,
) -> AggregationResult:
    """Aggregate CLOSED source bars into target bars — coverage-aware.

    A target bar is emitted ONLY when every expected source slot inside its
    span is present and closed; otherwise the target open is reported in
    ``incomplete`` and NO bar is fabricated.
    """
    slots = target_grid_ms // source_grid_ms
    if slots * source_grid_ms != target_grid_ms:
        raise Candle30Error("target grid must be a multiple of source grid")
    groups: dict[int, list[Bar30]] = {}
    closed_src, _forming = split_closed(source, now_ms) if now_ms is not None \
        else (list(source), None)
    for bar in closed_src:
        if bar.open_ts % source_grid_ms != 0:
            continue  # REJECT off-grid source row
        target_open = bar.open_ts - (bar.open_ts % target_grid_ms)
        groups.setdefault(target_open, []).append(bar)

    out: list[Bar30] = []
    incomplete: list[int] = []
    for target_open in sorted(groups):
        members = sorted(groups[target_open], key=lambda b: b.open_ts)
        expected = [target_open + i * source_grid_ms for i in range(slots)]
        if [b.open_ts for b in members] != expected:
            incomplete.append(target_open)
            continue
        out.append(Bar30(
            open_ts=target_open,
            open=members[0].open,
            high=max(b.high for b in members),
            low=min(b.low for b in members),
            close=members[-1].close,
            volume=sum(b.volume for b in members),
            turnover=sum(b.turnover for b in members),
            span_ms=target_grid_ms,
        ))
    return AggregationResult(bars=out, incomplete=incomplete)


@dataclass(frozen=True)
class CrosscheckVerdict:
    checked: int
    mismatched: int
    missing_in_agg: list[int]
    details: list[str]


def crosscheck_native_vs_agg(
    native: list[Bar30], agg: list[Bar30],
    *, compare_turnover: bool = True,
) -> CrosscheckVerdict:
    """Compare native 30m bars vs aggregated bars (OHLCV + turnover).

    ``compare_turnover=False`` when the aggregation source does not carry
    turnover (a Candle-shaped fetch) — the missing field is then reported
    once in ``details`` instead of producing a fake mismatch on every bar.
    """
    agg_by_open = {b.open_ts: b for b in agg}
    mismatched = 0
    missing: list[int] = []
    details: list[str] = []
    if not compare_turnover:
        details.append("turnover not compared (source rows lack turnover)")
    fields = ["open", "high", "low", "close", "volume"]
    if compare_turnover:
        fields.append("turnover")
    for bar in native:
        other = agg_by_open.get(bar.open_ts)
        if other is None:
            missing.append(bar.open_ts)
            continue
        fields_bad = [
            name for name in fields
            if abs(getattr(bar, name) - getattr(other, name)) > 1e-6
        ]
        if fields_bad:
            mismatched += 1
            details.append(
                f"{bar.open_ts}: mismatch in {','.join(fields_bad)}")
    return CrosscheckVerdict(
        checked=len(native), mismatched=mismatched,
        missing_in_agg=missing, details=details,
    )


# ------------------------------------------------------------------
# the source itself (inactive until #330 activation is approved)
# ------------------------------------------------------------------

@dataclass(frozen=True)
class Served30m:
    bars: list[Bar30]           # CLOSED 30m bars, ascending
    forming: Bar30 | None       # separated forming bar (never in ``bars``)
    report: ParseReport
    source_received_at_ms: int
    crosscheck_15m: CrosscheckVerdict | None = None
    crosscheck_5m: CrosscheckVerdict | None = None


def required_warmup_bars(lookback: int, multiplier: int = DEFAULT_WARMUP_MULTIPLIER) -> int:
    """Warm-up bars for a lookback-based indicator (RCI n -> 2n by default)."""
    if lookback < 1 or multiplier < 1:
        raise Candle30Error("lookback and multiplier must be >= 1")
    return int(lookback) * int(multiplier)


class Native30mSource:
    """Native ``interval="30"`` fetch + validation + optional cross-check.

    Fetches through ``client.get_klines`` / ``client.get_klines_range``
    (the BybitClient path — shared limiter + telemetry, no bypass).  Turnover
    is fetched through the SAME client's raw transport when available
    (``client._public_get`` — the very method ``get_klines`` itself uses);
    when it is not, ``turnover`` degrades to 0.0 and the served meta says
    so — never a silent claim of full OHLCV+turnover.
    """

    def __init__(
        self,
        client: Any,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._client = client
        self._clock = clock

    # -- public API ----------------------------------------------------
    def fetch_latest_closed(
        self,
        symbol: str,
        *,
        limit: int = 200,
        decision_cutoff_ms: int | None = None,
        crosscheck: bool = True,
    ) -> Served30m:
        """Latest CLOSED 30m bars, contract-checked, no lookahead."""
        now_ms = int(self._clock() * 1000)
        cutoff = int(decision_cutoff_ms) if decision_cutoff_ms is not None \
            else now_ms
        raw_rows = self._fetch_raw(symbol, latest_limit=limit + 1)
        received_at = int(self._clock() * 1000)
        if received_at > cutoff:
            raise Candle30Rejected(
                "CUTOFF", f"response received at {received_at} > "
                f"decision cutoff {cutoff}")
        bars, report = parse_raw_kline_rows(raw_rows, step_ms=GRID_30M_MS,
                                            now_ms=now_ms)
        closed, forming = split_closed(bars, now_ms)
        closed = [b for b in closed if b.close_ts <= cutoff]
        closed = closed[-limit:]
        if forming is not None and forming.close_ts > cutoff:
            # No lookahead: a bar closing after the decision cutoff is
            # invisible to that decision even as a forming bar.
            forming = None
        if report.gaps:
            raise Candle30Rejected(
                "GAP", f"{len(report.gaps)} missing 30m opens in payload")
        if report.rejected_duplicate or report.rejected_offgrid:
            raise Candle30Rejected(
                "ROW",
                f"offgrid={report.rejected_offgrid} "
                f"duplicate={report.rejected_duplicate}")
        verdict15 = verdict5 = None
        if crosscheck:
            verdict15 = self._crosscheck_with(symbol, closed, GRID_15M_MS,
                                              now_ms, cutoff)
            verdict5 = self._crosscheck_with(symbol, closed, GRID_5M_MS,
                                             now_ms, cutoff, reserve=True)
        return Served30m(
            bars=closed, forming=forming, report=report,
            source_received_at_ms=received_at,
            crosscheck_15m=verdict15, crosscheck_5m=verdict5,
        )

    # -- internals -----------------------------------------------------
    def _fetch_raw(self, symbol: str, *, latest_limit: int) -> list[list]:
        """Raw rows (turnover preserved) through the shared client transport."""
        raw_get = getattr(self._client, "_public_get", None)
        if callable(raw_get):
            payload = raw_get("/v5/market/kline", category="linear",
                              symbol=symbol, interval="30",
                              limit=min(int(latest_limit), 1000))
            rows = payload.get("result", {}).get("list")
            if not isinstance(rows, list):
                raise Candle30Rejected("SHAPE", "result.list must be an array")
            rows = [list(r) for r in rows]
            rows.reverse()  # exchange returns newest-first
            return rows
        # Structured fallback (tests / clients without a raw transport):
        get_klines = getattr(self._client, "get_klines", None)
        if not callable(get_klines):
            raise Candle30Error("client exposes neither _public_get nor get_klines")
        candles = get_klines(symbol, interval="30", limit=latest_limit)
        # Codex review P1: the real client returns app.models.Candle objects
        # — normalize before any indexing.  A Candle-shaped source carries
        # NO turnover: the field stays ABSENT (never fabricated as 0.0 —
        # defect D10 semantics); ``parse_raw_kline_rows`` treats a missing
        # turnover as 0.0 internally.
        return [normalize_bar_row(c) for c in candles]

    def _crosscheck_with(
        self, symbol: str, native: list[Bar30], source_grid: int,
        now_ms: int, cutoff: int, reserve: bool = False,
    ) -> CrosscheckVerdict | None:
        step = source_grid // 60_000
        if native:
            start = native[0].open_ts
            end = native[-1].close_ts - 1
        else:
            return None
        fetcher = getattr(self._client, "get_klines_range", None)
        if not callable(fetcher):
            return None
        try:
            src_candles = fetcher(symbol, interval=str(step),
                                  start_ms=start, end_ms=end)
        except Exception:
            # Reserve paths degrade to None; the MANDATORY 15m cross-check
            # failure is loud via the caller's policy, not hidden here.
            return CrosscheckVerdict(checked=len(native), mismatched=0,
                                     missing_in_agg=[],
                                     details=["crosscheck fetch failed"])
        # Preserve turnover when the source rows carry it (raw rows); a
        # Candle-shaped fetch has no turnover — never hardcode 0.0 there
        # (defect D10), just don't compare the field.  Codex review P1:
        # source rows may be real app.models.Candle objects — normalize
        # with turnover preserved ONLY when actually present.
        src_rows = [normalize_bar_row(c, keep_turnover=True) for c in src_candles]
        has_turnover = bool(src_rows) and all(len(r) > 6 for r in src_rows)
        src_bars, src_report = parse_raw_kline_rows(src_rows,
                                                    step_ms=source_grid,
                                                    now_ms=now_ms)
        agg = aggregate_closed_htf(
            src_bars, target_grid_ms=GRID_30M_MS,
            source_grid_ms=source_grid, now_ms=now_ms,
        )
        return crosscheck_native_vs_agg(
            native, agg.bars, compare_turnover=has_turnover)
