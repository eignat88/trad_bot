"""PQO Production Market Adapter — MDV1/Bybit (Issue #359).

``ME_INVERSE_SHORT_ENTRY_QUALITY_PRODUCTION_MARKET_FEED_INTEGRATION_V1``

Connects the REAL production market feed to the A/C/J/K research runtime so
paper positions can complete their full lifecycle.  The adapter is a
``MarketFeed`` + ``CandleSource`` + ``PriceFundingProvider`` implementation
built ONLY from existing components:

* ``app/exchange/bybit_client.py``      — every HTTP call goes through the
  shared ``BybitClient`` and therefore the GLOBAL API rate limiter
  (``GLOBAL_BYBIT_RATE_LIMITER_V1``);
* ``app/market_data/mdv1/rows.py``      — turnover-preserving raw kline
  normalization (the standard ``get_klines`` path drops Bybit's seventh
  field, ``turnover``, which VWAP120 is defined over — see below);
* ``app/market_data/mdv1/provider.py``  — (store/contract used for the cache
  identity bookkeeping);
* ``app/paper/me_long_v2_inverse_short_oos2_v2/market_data.py`` — the mature
  freshness-triaged provider reused for PRICES and the PERIOD-AWARE confirmed
  funding stream (Issue #341), without changing any of its consumers.

Design rules enforced here (frozen research contract):

* **No JSONL collector** — nothing is written anywhere; the feed only reads.
* **Turnover is the EXACT exchange field.**  ``close x volume`` is FORBIDDEN,
  a missing turnover is NEVER zero-filled, a malformed row is REJECTED and
  counted (``app.market_data.mdv1.rows``), never repaired.  Because the
  standard MDV1 cache contract (``get_klines`` -> ``app.models.Candle``)
  cannot carry turnover, candles travel through an ISOLATED cache identity
  ``MDV1_KLINE1M_TURNOVER_V1`` that never touches existing cache entries or
  consumers.
* **Closed candles only.**  A still-forming row (``open_ms + 60s > now``) is
  excluded at parse time and is never served as a completed observation; a
  gap is REPORTED by a short run — an older candle is never substituted.
* **Point-in-time (PIT).**  Every served value carries its real
  ``received_at`` (the wall clock at which the value physically arrived) and
  is served only when it was already available at the queried instant
  (``received_at <= at_ms``).  Decision time is NEVER used as the receipt
  time.  Values that would leak across the queried instant are PIT-rejected
  and counted.  A quote older than ``max_quote_age_s`` is ``SOURCE_STALE``.
* **Shared observations.**  One ``begin_cycle`` fetch per symbol serves ALL
  four variants (A/C/J/K) — no per-variant requests, deduplicated API usage.
* **Funding is never synthetic.**  ``funding_rate_at`` serves the last
  CONFIRMED rate whose funding instant and observation both precede the
  queried instant (period-aware, Issue #341; percent units, signed).  A
  missing rate is ``SOURCE_MISSING`` (the runtime books an obligation and
  recovers later) — never ``0.01``, never a future rate, never another
  period's rate.
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Any, Sequence

from ...market_data.mdv1.rows import (
    TURNOVER_CACHE_IDENTITY,
    Kline1m,
    KlineParseReport,
    parse_kline_rows,
)
from ...paper.me_long_v2_inverse_short_oos2_v2.market_data import (
    MarketDataConfig,
    MarketDataProvider,
)
from .constants import VWAP120_WINDOW_MINUTES
from .features import (
    SOURCE_MISSING,
    SOURCE_OK,
    Candle,
    FeatureValue,
    MINUTE_MS,
)

logger = logging.getLogger(__name__)

PROVIDER_NAME = "MDV1"
SOURCE_QUALITY_TICKER = "BYBIT_TICKER_LAST_PRICE"
SOURCE_QUALITY_KLINE = "BYBIT_KLINE_1M_TURNOVER"
SOURCE_QUALITY_FUNDING = "BYBIT_FUNDING_CONFIRMED_PERIOD"

#: Bybit's per-request kline limit — historical ranges are fetched in
#: sequential chunks FROM THE START of the range (п.4.12: the beginning of a
#: missing range is never skipped).
MAX_KLINE_LIMIT = 200

#: Retained 1m tape length (minutes).  Must outlive the longest holding
#: period (``MAX_HOLD_MINUTES = 7200``) plus a recovery margin, so a walk
#: never loses rows to tape trimming while a position is open.
MAX_RETAIN_MINUTES = 8100


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _ms(value: dt.datetime) -> int:
    return int(value.timestamp() * 1000)


@dataclass(frozen=True)
class QuotePoint:
    """One observed quote with its REAL arrival times."""

    price: float
    #: when the quote was fetched from the exchange (wall clock, receipt).
    received_at: dt.datetime
    #: when the exchange observation itself is timestamped, when known
    #: (tickers carry no per-row source timestamp -> equals ``received_at``
    #: bound; never the DECISION time).
    observed_at: dt.datetime


@dataclass
class FeedCounters:
    api_errors: int = 0
    pit_rejections: int = 0
    stale_quotes: int = 0
    missing_quotes: int = 0
    rejected_kline_rows: int = 0
    kline_fetches: int = 0
    ticker_fetches: int = 0
    begin_cycle_calls: int = 0
    missing_funding: int = 0

    def to_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


class PqoMdv1MarketFeed:
    """Production market feed: Bybit via the shared client, PIT-honest.

    One instance per service process.  ``begin_cycle`` performs the shared
    fetch (one tickers request + one 1m-kline request per needed symbol);
    the accessors then answer every variant from the SAME observations.
    """

    provider_name = PROVIDER_NAME
    cache_identity = TURNOVER_CACHE_IDENTITY

    def __init__(
        self,
        client: Any,
        *,
        clock: Any = None,
        config: MarketDataConfig | None = None,
        max_quote_age_s: float = 120.0,
        window_minutes: int = VWAP120_WINDOW_MINUTES,
    ) -> None:
        self._client = client
        self._clock = clock or _utc_now
        self.max_quote_age_s = float(max_quote_age_s)
        self.window_minutes = int(window_minutes)
        # Reused period-aware provider (prices + Issue #341 funding).
        self._md = MarketDataProvider(client, clock=self._clock, config=config)
        # -- isolated turnover-preserving candle cache (own identity) ----
        self._candles: dict[str, dict[int, Kline1m]] = {}
        self._candle_received: dict[str, dict[int, dt.datetime]] = {}
        self._parse_report: dict[str, KlineParseReport] = {}
        # -- PIT tapes ----------------------------------------------------
        self._quotes: dict[str, list[QuotePoint]] = {}
        self._funding: dict[str, dict[int, tuple[float, dt.datetime]]] = {}
        self._last_observation: dict[str, dict[str, Any]] = {}
        self._last_funding_observation: dict[str, dict[str, Any]] = {}
        self._cycle_now_ms: int | None = None
        # -- health state (п.6): current-cycle facts, DERIVED status ------
        # The cumulative ``counters`` never decide the health status (one
        # historical API error must not stick the feed in DEGRADED).
        self._required_symbols: set[str] = set()
        self._cycle_api_errors = 0
        self._cycle_symbol_errors: dict[str, int] = {}
        self._cycle_fetched_ok: set[str] = set()
        self._consecutive_ok_cycles = 0
        self._last_ok_cycle_at: dt.datetime | None = None
        self._window_gaps: dict[str, list[int]] = {}
        self.counters = FeedCounters()
        self._max_tape_rows = max(self.window_minutes * 3, MAX_RETAIN_MINUTES)

    # ------------------------------------------------------------------
    # cycle fetch (shared across A/C/J/K)
    # ------------------------------------------------------------------
    def begin_cycle(self, symbols: Sequence[str], *,
                    now: dt.datetime | None = None) -> dict[str, Any]:
        """Fetch ONE shared market observation per symbol for this cycle.

        Must run BEFORE the runtime computes its decision cutoff, so every
        observation is physically available when the decisions are made
        (the PIT-rejection loop fix).  All four variants read this same
        sample — no per-variant requests.
        """
        now = now or self._clock()
        symbols = sorted({s for s in symbols if s})
        self._cycle_now_ms = _ms(now)
        self.counters.begin_cycle_calls += 1
        # current-cycle health facts (п.6) — cumulative counters stay as-is
        self._required_symbols = set(symbols)
        self._cycle_api_errors = 0
        self._cycle_symbol_errors = {}
        self._cycle_fetched_ok = set()
        out: dict[str, Any] = {"symbols": symbols, "api_errors": 0}

        # ---- prices + confirmed funding: ONE snapshot (one tickers call) --
        fetch_started = self._clock()
        try:
            snap = self._md.snapshot(
                price_symbols=symbols, funding_symbols=symbols)
        except Exception:
            self.counters.api_errors += 1
            self._cycle_api_errors += 1
            out["api_errors"] += 1
            logger.warning("pqo market feed: shared snapshot fetch failed",
                           exc_info=True)
            snap = None
        received = self._clock()
        if snap is not None:
            self.counters.ticker_fetches += 1
            if snap.api_errors:
                self.counters.api_errors += snap.api_errors
                self._cycle_api_errors += snap.api_errors
                out["api_errors"] += snap.api_errors
            for symbol in symbols:
                price = snap.prices.get(symbol)
                if price is None:
                    continue
                age_ms = snap.price_age_ms.get(symbol, 0)
                observed_at = snap.observed_at - dt.timedelta(milliseconds=age_ms)
                fresh = observed_at >= fetch_started
                point = QuotePoint(
                    price=float(price),
                    received_at=(received if fresh else observed_at),
                    observed_at=observed_at,
                )
                tape = self._quotes.setdefault(symbol, [])
                tape.append(point)
                del tape[:-256]  # bounded tape
                self._last_observation[symbol] = {
                    "provider": self.provider_name,
                    "source_quality": SOURCE_QUALITY_TICKER,
                    "observed_at": observed_at,
                    "received_at": point.received_at,
                    "source_ts": None,  # tickers carry no per-row source ts
                    "cache_identity": self.cache_identity,
                }
            # ---- funding tape: confirmed periods (Issue #341 history) ----
            for symbol in symbols:
                for funding_ts_ms, rate_percent, observed_at in \
                        self._md.funding_history(symbol):
                    store = self._funding.setdefault(symbol, {})
                    store[funding_ts_ms] = (float(rate_percent), observed_at)

        # ---- 1m candles with EXACT turnover (isolated cache identity) ----
        now_ms = _ms(now)
        for symbol in symbols:
            self._fetch_candles(symbol, now_ms, out)
        # current-cycle success bookkeeping (п.6): derived status only —
        # cumulative counters are never reset and never decide the status.
        if self._cycle_api_errors == 0:
            self._consecutive_ok_cycles += 1
            self._last_ok_cycle_at = now
        else:
            self._consecutive_ok_cycles = 0
        out["current_cycle_errors"] = self._cycle_api_errors
        out["consecutive_successful_cycles"] = self._consecutive_ok_cycles
        return out

    def _fetch_candles(self, symbol: str, now_ms: int,
                       out: dict[str, Any]) -> None:
        want = self.window_minutes + 3
        try:
            raw = self._client.get_klines_raw(symbol, "1", limit=want)
        except Exception:
            self.counters.api_errors += 1
            self._cycle_api_errors += 1
            self._cycle_symbol_errors[symbol] = \
                self._cycle_symbol_errors.get(symbol, 0) + 1
            out["api_errors"] += 1
            logger.warning("pqo market feed: 1m kline fetch failed for %s "
                           "(previous tape retained; gap stays visible)",
                           symbol, exc_info=True)
            return
        self.counters.kline_fetches += 1
        self._cycle_fetched_ok.add(symbol)
        received = self._clock()
        rows, report = parse_kline_rows(raw or [], now_ms=now_ms)
        self._parse_report[symbol] = report
        self.counters.rejected_kline_rows += report.rejected
        self._window_gaps[symbol] = list(report.gap_opens)
        store = self._candles.setdefault(symbol, {})
        rec = self._candle_received.setdefault(symbol, {})
        for row in rows:
            if row.open_ms not in store:  # first receipt wins (no rewrite)
                store[row.open_ms] = row
                rec[row.open_ms] = received
        self._trim_tape(symbol)

    def _trim_tape(self, symbol: str) -> None:
        """Bound the retained history — never below ``MAX_RETAIN_MINUTES``.

        The tape must outlive the longest holding period so an exit walk
        never loses rows to trimming while a position is open.
        """
        store = self._candles.get(symbol) or {}
        rec = self._candle_received.get(symbol) or {}
        if len(store) > self._max_tape_rows:
            for open_ms in sorted(store)[: -self._max_tape_rows]:
                store.pop(open_ms, None)
                rec.pop(open_ms, None)

    def fetch_closed_1m_range(self, symbol: str, from_open_ms: int,
                              to_open_ms: int, *,
                              now: dt.datetime | None = None) -> dict[str, Any]:
        """Retry a MISSING historical closed-1m range (п.4.6).

        Used by the exit candle walk when a mandatory bar is absent from the
        tape: sequential chunks of at most ``MAX_KLINE_LIMIT`` bars are
        fetched FROM THE START of the missing range (п.4.12 — the beginning
        of a range is never skipped), validated with the same
        turnover-preserving parser and merged first-receipt-wins (an
        already-received row is never rewritten).  Every request goes
        through ``BybitClient`` and therefore the SHARED global rate limiter.
        On failure the range stays missing and is retried in a later cycle.
        """
        now = now or self._clock()
        now_ms = _ms(now)
        from_open_ms = (int(from_open_ms) // MINUTE_MS) * MINUTE_MS
        to_open_ms = (int(to_open_ms) // MINUTE_MS) * MINUTE_MS
        out: dict[str, Any] = {
            "symbol": symbol, "from_open_ms": from_open_ms,
            "to_open_ms": to_open_ms, "rows_added": 0, "api_errors": 0,
            "chunks": 0,
        }
        cursor = from_open_ms
        while cursor <= to_open_ms:
            chunk_end = min(cursor + (MAX_KLINE_LIMIT - 1) * MINUTE_MS,
                            to_open_ms)
            try:
                raw = self._client.get_klines_raw(
                    symbol, "1", limit=MAX_KLINE_LIMIT,
                    start_ms=cursor, end_ms=chunk_end + MINUTE_MS - 1)
            except Exception:
                self.counters.api_errors += 1
                self._cycle_api_errors += 1
                self._cycle_symbol_errors[symbol] = \
                    self._cycle_symbol_errors.get(symbol, 0) + 1
                out["api_errors"] += 1
                logger.warning("pqo market feed: historical 1m fetch failed "
                               "for %s [%s, %s]; the gap stays visible and is "
                               "retried next cycle", symbol, cursor, chunk_end,
                               exc_info=True)
                break
            self.counters.kline_fetches += 1
            out["chunks"] += 1
            received = self._clock()
            rows, report = parse_kline_rows(raw or [], now_ms=now_ms)
            self.counters.rejected_kline_rows += report.rejected
            store = self._candles.setdefault(symbol, {})
            rec = self._candle_received.setdefault(symbol, {})
            for row in rows:
                if (cursor <= row.open_ms <= chunk_end
                        and row.open_ms not in store):
                    store[row.open_ms] = row
                    rec[row.open_ms] = received
                    out["rows_added"] += 1
            cursor = chunk_end + MINUTE_MS
        self._trim_tape(symbol)
        return out

    # ------------------------------------------------------------------
    # MarketFeed surface (PIT)
    # ------------------------------------------------------------------
    def observed_price(self, symbol: str, at_ms: int) -> FeatureValue:
        tape = self._quotes.get(symbol) or []
        usable = [p for p in tape
                  if _ms(p.received_at) <= at_ms and _ms(p.observed_at) <= at_ms]
        if len(usable) < len(tape):
            # Values that had not yet arrived at the queried instant are
            # PIT-rejected and counted — never served retroactively.
            self.counters.pit_rejections += len(tape) - len(usable)
        if not usable:
            self.counters.missing_quotes += 1
            return FeatureValue(None, "SOURCE_MISSING")
        newest = max(usable, key=_ms_of_quote)
        age_s = (at_ms - _ms(newest.received_at)) / 1000.0
        if age_s > self.max_quote_age_s:
            self.counters.stale_quotes += 1
            return FeatureValue(None, "SOURCE_STALE")
        return FeatureValue(newest.price, SOURCE_OK)

    def funding_rate_at(self, symbol: str, at_ms: int) -> FeatureValue:
        """Last CONFIRMED funding rate observable at or before ``at_ms``.

        Period-aware (Issue #341): a rate is served only as the confirmed
        history row of a funding instant at or before ``at_ms`` whose
        observation also precedes ``at_ms`` — never a future rate, never
        another period's rate, never a synthetic ``0.01``.  Percent units
        (signed; the runtime books shorts as ``-entry * qty * rate / 100``).
        """
        store = self._funding.get(symbol) or {}
        usable = [(ts, rate, obs) for ts, (rate, obs) in store.items()
                  if ts <= at_ms and _ms(obs) <= at_ms]
        if not usable:
            self.counters.missing_funding += 1
            return FeatureValue(None, "SOURCE_MISSING")
        ts, rate, obs = max(usable, key=lambda r: (_ms(r[2]), r[0]))
        self._last_funding_observation[symbol] = {
            "provider": self.provider_name,
            "source_quality": SOURCE_QUALITY_FUNDING,
            "rate_percent": rate,
            "funding_ts_ms": ts,
            "observed_at": obs,
        }
        return FeatureValue(rate, SOURCE_OK)

    def last_funding_observation(self, symbol: str) -> dict[str, Any] | None:
        return dict(self._last_funding_observation[symbol]) \
            if symbol in self._last_funding_observation else None

    def last_closed_1m(self, symbol: str, at_ms: int) -> FeatureValue:
        rows = self._closed_rows(symbol, at_ms, 1)
        if not rows:
            return FeatureValue(None, "SOURCE_MISSING")
        return FeatureValue(rows[-1], SOURCE_OK)

    def candle_1m_at(self, symbol: str, open_ms: int,
                     at_ms: int | None = None) -> FeatureValue:
        """The closed 1m candle at ``open_ms`` (PIT).

        With ``at_ms`` the candle is served only when it AND its receipt had
        already happened at that instant (п.4.2/4.7: a candle is never served
        into a decision made before it was received).
        """
        row = (self._candles.get(symbol) or {}).get(open_ms)
        if row is None:
            return FeatureValue(None, "SOURCE_MISSING")
        cycle = at_ms if at_ms is not None else \
            (self._cycle_now_ms or _ms(self._clock()))
        if row.close_ms > cycle:
            return FeatureValue(None, "SOURCE_MISSING")
        received = (self._candle_received.get(symbol) or {}).get(open_ms)
        if received is not None and _ms(received) > cycle:
            return FeatureValue(None, "SOURCE_MISSING")
        return FeatureValue(row, SOURCE_OK)

    def bar_1m_at(self, symbol: str, open_ms: int,
                  at_ms: int | None = None) -> Candle | None:
        res = self.candle_1m_at(symbol, open_ms, at_ms)
        return res.value if res.usable else None

    def quote_at_or_before(self, symbol: str, at_ms: int) -> FeatureValue:
        """Newest quote OBSERVED and RECEIVED at-or-before ``at_ms`` (PIT).

        Used to price the TIMEOUT decision after a long service lag: a quote
        from after the deadline is never applied to the deadline instant
        (п.4.7).
        """
        tape = self._quotes.get(symbol) or []
        usable = [p for p in tape
                  if _ms(p.received_at) <= at_ms and _ms(p.observed_at) <= at_ms]
        if not usable:
            self.counters.missing_quotes += 1
            return FeatureValue(None, "SOURCE_MISSING")
        newest = max(usable, key=_ms_of_quote)
        return FeatureValue(newest.price, SOURCE_OK)

    def closed_1m(self, symbol: str, end_ms: int, count: int) -> Sequence[Candle]:
        rows = self._closed_rows(symbol, end_ms, count)
        return [_to_candle(r) for r in rows]

    # -- internals ------------------------------------------------------
    def _closed_rows(self, symbol: str, end_ms: int,
                     count: int) -> list[Kline1m]:
        """Trailing CONTIGUOUS run of closed candles ending at ``end_ms``.

        A gap cuts the run (a shorter run is returned as short — an older
        candle from before the gap is never substituted).  Candles not yet
        received at ``end_ms`` are not served (PIT).
        """
        store = self._candles.get(symbol) or {}
        rec = self._candle_received.get(symbol) or {}
        rows = []
        for r in store.values():
            if r.close_ms > end_ms:
                continue
            received = rec.get(r.open_ms)
            if received is not None and _ms(received) > end_ms:
                continue  # not yet available at the queried instant (PIT)
            rows.append(r)
        rows.sort(key=lambda r: r.open_ms)
        if not rows:
            return []
        run: list[Kline1m] = [rows[-1]]
        for prev, cur in zip(reversed(rows[:-1]), reversed(rows[1:])):
            if prev.open_ms == run[-1].open_ms - MINUTE_MS:
                run.append(prev)
            else:
                break  # gap: never reach back before it
        run.reverse()
        return run[-count:]

    def coverage(self, symbol: str) -> dict[str, Any]:
        store = self._candles.get(symbol) or {}
        report = self._parse_report.get(symbol)
        rows = sorted(store.values(), key=lambda r: r.open_ms)
        # anchor the diagnostic ages at the LATEST known instant so a fetch
        # that completed after the cycle instant cannot report a negative age
        cycle = max(self._cycle_now_ms or 0, _ms(self._clock()))
        complete = len(rows) >= self.window_minutes
        last_quote = (self._quotes.get(symbol) or [])[-1] if self._quotes.get(symbol) else None
        return {
            "provider": self.provider_name,
            "cache_identity": self.cache_identity,
            "rows": len(rows),
            "window_minutes": self.window_minutes,
            "complete_windows": 1 if complete else 0,
            "expected_rows": self.window_minutes,
            "turnover_rows": sum(1 for r in rows if r.turnover >= 0.0),
            "rejected_rows": report.rejected if report else 0,
            "gap_opens": (report.gap_opens if report else []),
            "last_close_ms": rows[-1].close_ms if rows else None,
            "last_received_ms": _ms(self._candle_received.get(
                symbol, {}).get(rows[-1].open_ms)) if rows else None,
            "quote_price": last_quote.price if last_quote else None,
            "quote_age_s": ((cycle - _ms(last_quote.received_at)) / 1000.0
                            if last_quote else None),
            "funding_periods": len(self._funding.get(symbol) or {}),
            "source_quality": SOURCE_QUALITY_KLINE,
        }

    def last_observation(self, symbol: str) -> dict[str, Any] | None:
        return dict(self._last_observation[symbol]) \
            if symbol in self._last_observation else None

    def diagnostics(self) -> dict[str, Any]:
        """Health/Grafana snapshot of the feed (read-only).

        Splits CURRENT-cycle facts from CUMULATIVE diagnostics (п.6): the
        cumulative counters are never reset and never decide the status.
        """
        now_ms = _ms(self._clock())
        last_ok = None
        quote_age: dict[str, float | None] = {}
        for symbol, tape in self._quotes.items():
            if not tape:
                continue
            newest = max(tape, key=_ms_of_quote)
            quote_age[symbol] = (now_ms - _ms(newest.received_at)) / 1000.0
            if last_ok is None or newest.received_at > last_ok:
                last_ok = newest.received_at
        funding_avail = {
            symbol: (max(ts for ts in store) if store else None)
            for symbol, store in self._funding.items()
        }
        required = sorted(self._required_symbols or self._quotes)
        freshness = {
            symbol: {
                "age_s": self.quote_age_s(symbol, now_ms),
                "fresh": (self.quote_age_s(symbol, now_ms) is not None
                          and self.quote_age_s(symbol, now_ms)
                          <= self.max_quote_age_s),
            }
            for symbol in required
        }
        return {
            "provider": self.provider_name,
            "cache_identity": self.cache_identity,
            "last_successful_observation": last_ok.isoformat() if last_ok else None,
            "quote_age_s": quote_age,
            "funding_available": funding_avail,
            "counters": self.counters.to_dict(),          # cumulative
            "current_cycle_errors": self._cycle_api_errors,
            "current_cycle_symbol_errors": dict(self._cycle_symbol_errors),
            "consecutive_successful_cycles": self._consecutive_ok_cycles,
            "last_successful_cycle_at": (
                self._last_ok_cycle_at.isoformat()
                if self._last_ok_cycle_at else None),
            "required_symbols": required,
            "required_symbol_freshness": freshness,
            "unresolved_gaps": {s: list(g) for s, g in self._window_gaps.items()
                               if g},
        }

    def quote_age_s(self, symbol: str, now_ms: int | None = None
                    ) -> float | None:
        """Age (seconds) of the newest quote for ``symbol`` — per symbol.

        Never a minimum across symbols (п.6): required-symbol freshness is
        decided symbol by symbol.
        """
        tape = self._quotes.get(symbol) or []
        if not tape:
            return None
        newest = max(tape, key=_ms_of_quote)
        now_ms = now_ms if now_ms is not None else _ms(self._clock())
        return (now_ms - _ms(newest.received_at)) / 1000.0

    def health_status(self, now: dt.datetime | None = None) -> str:
        """MARKET_FEED_HEALTHY / _DEGRADED / _OFFLINE — DERIVED every call.

        * the CUMULATIVE API-error counter never decides the status — one old
          error cannot stick the feed in DEGRADED, and the recovery
          DEGRADED -> HEALTHY is automatic as soon as the data is fresh again
          (п.6);
        * freshness is checked PER REQUIRED symbol — ``min(quote_age)`` over
          all symbols never hides a stale required symbol (п.6);
        * unresolved data gaps degrade the status but never fabricate data.
        """
        now = now or self._clock()
        now_ms = _ms(now)
        required = sorted(self._required_symbols or self._quotes)
        if not required:
            return "MARKET_FEED_OFFLINE"
        fresh = 0
        for symbol in required:
            age = self.quote_age_s(symbol, now_ms)
            if age is not None and age <= self.max_quote_age_s:
                fresh += 1
        if fresh == 0:
            return "MARKET_FEED_OFFLINE"
        if (self._cycle_api_errors > 0
                or fresh < len(required)
                or any(self._window_gaps.values())):
            return "MARKET_FEED_DEGRADED"
        return "MARKET_FEED_HEALTHY"


def _ms_of_quote(point: QuotePoint) -> int:
    return _ms(point.received_at)


def _to_candle(row: Kline1m) -> Candle:
    """PQO feature candle keeping the EXACT exchange turnover."""
    return Candle(open_ms=row.open_ms, open=row.open, high=row.high,
                  low=row.low, close=row.close, volume=row.volume,
                  turnover=row.turnover)
