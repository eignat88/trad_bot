"""MDV1 consumer adapters — default-OFF, independently activatable.

Issue #343 scope items 7 + 10, acceptance hardening ARCH-05 / ARCH-06.
Four adapters (Scanner, ME V3, ME OOS2 V2, Research) wrap
:class:`~app.market_data.mdv1.provider.MarketDataCacheV1` and expose each
consumer's existing call shape.

Activation rules (the Issue #253/#340 model):

* **default-off** — an adapter with ``active=False`` forwards EVERY call to
  the underlying ``BybitClient`` UNCHANGED (verbatim pass-through: the same
  objects, order, count and forming-bar semantics the consumer sees today);
* activation is a STRICT config-file boolean per consumer (Issue 231 R1:
  ``True``/``False`` literals only — strings/numbers/null are rejected);
  environment variables are never consulted (a stray env can neither flip
  nor unflip a consumer);
* each consumer activates independently; one consumer's adapter never
  affects another's data path.

ARCH-06 default-OFF equivalence — the observable legacy contract, kept
byte-identical in passive mode and reproduced exactly in active mode:

==================  =====================================================
Consumer            Legacy observable contract (verified against the
                    production call sites)
==================  =====================================================
Scanner             ``client.get_klines(symbol, interval, limit)`` —
                    ``list[app.models.Candle]``, ascending, the raw
                    window AS RETURNED BY THE CLIENT (the newest row may
                    be the still-forming bar; that is the shape every
                    ``candles_5m[-1]`` strategy consumes today).
ME V3 / OOS2 V2     ``get_klines(symbol, interval, 3)`` filtered to
                    CLOSED bars (``timestamp + interval_ms <= now``) and
                    the LAST of them — ``app.models.Candle`` or ``None``.
                    A missing bar is NEVER a successful protective-exit
                    check (see ``bars_status`` below).
Research            ``client.get_klines_range(...)`` —
                    ``list[app.models.Candle]``, ascending, no gaps
                    invented (``gaps == []`` on the passive path).
==================  =====================================================

Because the real client returns ``app.models.Candle`` FROZEN DATACLASS
objects (not plain lists), the adapters never reshape passive results:
a list/row conversion here would silently change the consumers' object
types and therefore their behavior.  Active mode reconstructs the SAME
observable shape (``Candle`` objects, same order/count/forming rules) from
the cache's canonical rows.

ARCH-05 data-quality propagation — every adapter exposes a ``*_detailed``
call returning :class:`ConsumerResult` (:class:`DataQuality` carries
provenance, freshness, coverage/gaps, cutoff rejection and the PIT
eligibility flag), so a consumer can distinguish:

``ok`` | ``incomplete`` | ``stale`` | ``late`` | ``api_error`` | ``missing``
| ``pit_unavailable`` | ``busy``.

Trading rules are NOT touched by any of this: entry/exit/SL/TP/risk/PnL
logic stays exactly where it is — the adapters only report data state.

#341 coordination (no double caching): the ME adapters NEVER cache funding
through MDV1 — the runtimes already own a period-aware funding provider
(Issue #341).  Funding passes through that provider verbatim, so there is
exactly ONE funding cache in the system per runtime and the two TTLs can
never conflict.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from app.models import Candle
from app.market_data.mdv1.contract import (
    PIT_HISTORICAL_REPLAY,
    PIT_PROSPECTIVE,
    PitContractError,
)
from app.market_data.mdv1.provider import (
    MarketDataCacheV1,
    ServedMeta,
    STATUS_BUSY,
    STATUS_LATE,
    STATUS_PIT_UNAVAILABLE,
)

CONSUMER_SCANNER = "scanner"
CONSUMER_ME_V3 = "me_v3"
CONSUMER_ME_OOS2_V2 = "me_oos2_v2"
CONSUMER_RESEARCH = "research"

ALL_CONSUMERS = (
    CONSUMER_SCANNER, CONSUMER_ME_V3, CONSUMER_ME_OOS2_V2, CONSUMER_RESEARCH,
)

# DataQuality.status vocabulary (ARCH-05).
Q_OK = "ok"
Q_INCOMPLETE = "incomplete"
Q_STALE = "stale"
Q_LATE = "late"
Q_API_ERROR = "api_error"
Q_MISSING = "missing"
Q_PIT_UNAVAILABLE = "pit_unavailable"
Q_BUSY = "busy"

QUALITY_STATES = (Q_OK, Q_INCOMPLETE, Q_STALE, Q_LATE, Q_API_ERROR,
                  Q_MISSING, Q_PIT_UNAVAILABLE, Q_BUSY)


class ActivationError(ValueError):
    """A consumer activation flag was not a strict boolean."""


def _strict_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ActivationError(
        f"activation flag {name!r} must be a strict boolean, "
        f"got {type(value).__name__}={value!r}")


@dataclass(frozen=True)
class ConsumerActivation:
    """Per-consumer activation block (config file only, default-off)."""
    scanner: bool = False
    me_v3: bool = False
    me_oos2_v2: bool = False
    research: bool = False

    @classmethod
    def from_config(cls, raw: Mapping[str, Any] | None) -> "ConsumerActivation":
        if raw is None:
            return cls()
        if not isinstance(raw, Mapping):
            raise ActivationError("activation block must be a mapping")
        values = {}
        for consumer in ALL_CONSUMERS:
            values[consumer] = _strict_bool(
                raw.get(consumer, False), consumer)
        unknown = set(raw) - set(ALL_CONSUMERS) - {"_comment"}
        if unknown:
            raise ActivationError(f"unknown activation keys: {sorted(unknown)}")
        return cls(**values)

    def is_active(self, consumer: str) -> bool:
        return bool(getattr(self, consumer))


# ------------------------------------------------------------------
# Data quality (ARCH-05)
# ------------------------------------------------------------------

@dataclass(frozen=True)
class DataQuality:
    """Everything a consumer needs to judge the data it just received."""
    status: str
    source: str = "client"          # "client" (passive) | "cache" | "rest"
    pit_mode: str = PIT_PROSPECTIVE
    pit_eligible: bool = False
    age_s: float = 0.0
    coverage_valid: bool | None = None
    expected_count: int | None = None
    actual_count: int | None = None
    gaps: tuple[int, ...] = ()
    reason: str = ""
    degraded: bool = False
    store_write_failed: bool = False
    ownership_lost: bool = False
    logical_request_id: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        """True only for data a decision may actually consume."""
        return self.status in (Q_OK, Q_INCOMPLETE)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "source": self.source,
            "pit_mode": self.pit_mode,
            "pit_eligible": self.pit_eligible,
            "age_s": self.age_s,
            "coverage_valid": self.coverage_valid,
            "expected_count": self.expected_count,
            "actual_count": self.actual_count,
            "gaps": list(self.gaps),
            "reason": self.reason,
            "degraded": self.degraded,
            "store_write_failed": self.store_write_failed,
            "ownership_lost": self.ownership_lost,
            "logical_request_id": self.logical_request_id,
        }


@dataclass(frozen=True)
class ConsumerResult:
    """One consumer payload plus the quality of the data behind it."""
    data: Any
    quality: DataQuality


def quality_from_meta(meta: ServedMeta, *, coverage_valid: bool | None = None,
                      expected_count: int | None = None,
                      actual_count: int | None = None,
                      gaps: tuple[int, ...] = (),
                      api_error: bool = False) -> DataQuality:
    """Map provider meta (+ coverage) onto the consumer vocabulary."""
    if api_error:
        status = Q_API_ERROR
    elif meta.status == STATUS_LATE:
        status = Q_LATE
    elif meta.status == STATUS_PIT_UNAVAILABLE:
        status = Q_PIT_UNAVAILABLE
    elif meta.status == STATUS_BUSY:
        status = Q_BUSY
    elif actual_count == 0:
        # NOTHING usable arrived at all — "no data", never a successful
        # check that found nothing (ARCH-05).
        status = Q_MISSING
    elif coverage_valid is False:
        status = Q_INCOMPLETE
    else:
        status = Q_OK
    return DataQuality(
        status=status,
        source=meta.source,
        pit_mode=meta.pit_mode,
        pit_eligible=meta.pit_eligible and status in (Q_OK, Q_INCOMPLETE),
        age_s=meta.age_s,
        coverage_valid=coverage_valid,
        expected_count=expected_count,
        actual_count=actual_count,
        gaps=gaps,
        reason=meta.reason,
        degraded=meta.degraded,
        store_write_failed=meta.store_write_failed,
        ownership_lost=meta.ownership_lost,
        logical_request_id=meta.logical_request_id,
    )


def to_candle(row: Any) -> Candle:
    """Rebuild the consumer-visible ``app.models.Candle`` from a row."""
    if isinstance(row, Candle):
        return row
    return Candle(int(row[0]), float(row[1]), float(row[2]), float(row[3]),
                  float(row[4]), float(row[5]))


class _AdapterBase:
    def __init__(
        self,
        client: Any,
        cache: MarketDataCacheV1 | None,
        *,
        consumer: str,
        activation: ConsumerActivation | None = None,
    ) -> None:
        self._client = client
        self._cache = cache
        self._consumer = consumer
        self._activation = activation or ConsumerActivation()

    @property
    def active(self) -> bool:
        """MDV1 is used only when BOTH a cache is provided AND activated."""
        return self._cache is not None and \
            self._activation.is_active(self._consumer)

    def describe(self) -> dict[str, Any]:
        return {
            "consumer": self._consumer,
            "active": self.active,
            "cache": self._cache is not None,
        }

    def _require_cutoff(self, decision_cutoff_ms: int | None) -> int:
        """L5/ARCH-03: an ACTIVE prospective call MUST carry a cutoff."""
        if decision_cutoff_ms is None:
            raise PitContractError(
                f"consumer {self._consumer!r} runs the prospective PIT "
                f"contract and requires an explicit decision_cutoff_ms "
                f"(fail-closed; never defaulted to 'now')")
        return int(decision_cutoff_ms)


# ------------------------------------------------------------------
# Scanner — strategy-context klines + market context (tickers)
# ------------------------------------------------------------------

class ScannerMarketDataAdapter(_AdapterBase):
    """Context klines (5/15/60/1D) + whole-market tickers."""

    def __init__(
        self,
        client: Any,
        cache: MarketDataCacheV1 | None = None,
        *,
        activation: ConsumerActivation | None = None,
    ) -> None:
        super().__init__(client, cache, consumer=CONSUMER_SCANNER,
                         activation=activation)

    def get_context_klines(
        self, symbol: str, interval: str, limit: int,
        *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> list:
        """The Scanner's candle window, unchanged in BOTH modes.

        Passive: the client result VERBATIM (same objects, order and
        count — never normalised, never re-shaped).  Active: the same
        observable shape rebuilt from the cache (closed bars + the forming
        bar exactly as the raw client would have returned it).
        """
        return self.get_context_klines_detailed(
            symbol, interval, limit,
            decision_cutoff_ms=decision_cutoff_ms, pit_mode=pit_mode,
        ).data

    def get_context_klines_detailed(
        self, symbol: str, interval: str, limit: int,
        *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> ConsumerResult:
        if not self.active:
            rows = self._client.get_klines(symbol, interval=interval,
                                           limit=limit)
            return ConsumerResult(
                data=rows,
                quality=DataQuality(
                    status=Q_OK, source="client", pit_mode=pit_mode,
                    pit_eligible=False,
                    actual_count=len(rows) if rows is not None else 0))
        cutoff = self._require_cutoff(decision_cutoff_ms)
        try:
            result = self._cache.get_closed_klines(
                symbol, interval, limit, decision_cutoff_ms=cutoff,
                include_forming=True, pit_mode=pit_mode)
        except Exception as exc:               # transport/API failure
            return ConsumerResult(
                data=[],
                quality=DataQuality(status=Q_API_ERROR, source="cache",
                                    pit_mode=pit_mode,
                                    reason=type(exc).__name__))
        rows = [to_candle(b) for b in result.bars]
        if result.forming is not None:
            rows.append(to_candle(result.forming))
        rows = rows[-limit:]
        cov = result.coverage
        quality = quality_from_meta(
            result.meta,
            coverage_valid=(cov.complete if cov is not None else None),
            expected_count=(cov.expected_count if cov is not None else None),
            actual_count=(cov.actual_count if cov is not None else None),
            gaps=(cov.missing if cov is not None else ()))
        return ConsumerResult(data=rows, quality=quality)

    def get_market_tickers(
        self, category: str = "linear",
        *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> list[dict[str, Any]]:
        return self.get_market_tickers_detailed(
            category, decision_cutoff_ms=decision_cutoff_ms,
            pit_mode=pit_mode).data

    def get_market_tickers_detailed(
        self, category: str = "linear",
        *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> ConsumerResult:
        if not self.active:
            rows = self._client.get_tickers(category=category)
            return ConsumerResult(
                data=rows,
                quality=DataQuality(status=Q_OK, source="client",
                                    pit_mode=pit_mode, pit_eligible=False))
        cutoff = self._require_cutoff(decision_cutoff_ms)
        try:
            rows, meta = self._cache.get_tickers(
                category, decision_cutoff_ms=cutoff, pit_mode=pit_mode)
        except Exception as exc:
            return ConsumerResult(
                data=[],
                quality=DataQuality(status=Q_API_ERROR, source="cache",
                                    pit_mode=pit_mode,
                                    reason=type(exc).__name__))
        return ConsumerResult(data=rows,
                              quality=quality_from_meta(meta))


# ------------------------------------------------------------------
# ME runtimes (V3 / OOS2 V2) — tickers + closed bars; funding = #341
# ------------------------------------------------------------------

class MeRuntimeMarketDataAdapter(_AdapterBase):
    """``snapshot()``-shaped provider for the ME production runtimes.

    Funding is **passed through** the runtime's own Issue #341 provider
    (``funding_provider`` callable, e.g. the runtime's period-aware
    ``_funding_rate_percent``) — MDV1 NEVER caches it, so the system keeps
    exactly one funding cache per runtime and the #341 anti-substitution
    semantics stay authoritative.

    ARCH-05: the snapshot additionally reports ``bars_status`` and
    ``data_quality`` so that "no bar data" can never be read as "the
    protective-exit check ran and found no touch" — the two are different
    states and the consumer must be able to tell them apart.
    """

    def __init__(
        self,
        client: Any,
        cache: MarketDataCacheV1 | None = None,
        *,
        runtime: str = CONSUMER_ME_V3,
        activation: ConsumerActivation | None = None,
        funding_provider: Callable[[str], float | None] | None = None,
    ) -> None:
        if runtime not in (CONSUMER_ME_V3, CONSUMER_ME_OOS2_V2):
            raise ValueError(f"unknown ME runtime {runtime!r}")
        super().__init__(client, cache, consumer=runtime,
                         activation=activation)
        self._funding_provider = funding_provider

    def snapshot(
        self,
        *,
        price_symbols: list[str],
        bar_symbols: list[str],
        funding_symbols: list[str],
        decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        """Return ``{prices, bars, funding_rates_percent, bars_status,
        data_quality}`` for one cycle.

        Shape matches the runtime contract: ``funding_rates_percent`` maps
        symbol -> PERCENT or is ABSENT for UNKNOWN (never 0-substituted).
        ``bars`` only contains symbols with an actual CLOSED bar; the
        per-symbol reason for an absent bar lives in ``bars_status``.
        """
        detailed = self.snapshot_detailed(
            price_symbols=price_symbols, bar_symbols=bar_symbols,
            funding_symbols=funding_symbols,
            decision_cutoff_ms=decision_cutoff_ms, pit_mode=pit_mode,
            now_ms=now_ms)
        return detailed.data

    def snapshot_detailed(
        self,
        *,
        price_symbols: list[str],
        bar_symbols: list[str],
        funding_symbols: list[str],
        decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
        now_ms: int | None = None,
    ) -> ConsumerResult:
        cutoff = decision_cutoff_ms
        if self.active:
            cutoff = self._require_cutoff(decision_cutoff_ms)

        prices: dict[str, float] = {}
        price_quality: dict[str, DataQuality] = {}
        tickers, price_q = self._tickers_for(
            price_symbols, decision_cutoff_ms=cutoff, pit_mode=pit_mode)
        prices.update(tickers)
        for symbol in price_symbols:
            price_quality[symbol.upper()] = price_q

        bars: dict[str, Any] = {}
        bars_status: dict[str, str] = {}
        bar_quality: dict[str, DataQuality] = {}
        for symbol in bar_symbols:
            bar, quality = self._last_closed_bar(
                symbol, decision_cutoff_ms=cutoff, pit_mode=pit_mode,
                now_ms=now_ms)
            bar_quality[symbol] = quality
            bars_status[symbol] = quality.status
            if bar is not None and quality.usable:
                bars[symbol] = bar

        funding_rates_percent: dict[str, float] = {}
        funding_status: dict[str, str] = {}
        if self._funding_provider is not None:
            # #341 provider: authoritative, period-aware.  UNKNOWN = absent.
            for symbol in funding_symbols:
                try:
                    rate = self._funding_provider(symbol)
                except Exception:
                    funding_status[symbol] = Q_API_ERROR
                    continue
                if rate is not None:
                    funding_rates_percent[symbol] = float(rate)
                    funding_status[symbol] = Q_OK
                else:
                    funding_status[symbol] = Q_MISSING

        data = {
            "prices": prices,
            "bars": bars,
            "funding_rates_percent": funding_rates_percent,
            # ARCH-05: explicit data-state propagation (additive keys —
            # no trading rule reads them, no legacy key changed).
            "bars_status": bars_status,
            "funding_status": funding_status,
            "data_quality": {
                "prices": {s: q.as_dict() for s, q in price_quality.items()},
                "bars": {s: q.as_dict() for s, q in bar_quality.items()},
            },
        }
        worst = Q_OK
        for q in (*bar_quality.values(), *price_quality.values()):
            if q.status != Q_OK:
                worst = q.status if worst == Q_OK else worst
        return ConsumerResult(
            data=data,
            quality=DataQuality(
                status=worst, source=("cache" if self.active else "client"),
                pit_mode=pit_mode, pit_eligible=self.active))

    def get_tickers_for(
        self, symbols: list[str], *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> dict[str, float]:
        return self._tickers_for(
            symbols, decision_cutoff_ms=decision_cutoff_ms,
            pit_mode=pit_mode)[0]

    def _tickers_for(
        self, symbols: list[str], *, decision_cutoff_ms: int | None,
        pit_mode: str,
    ) -> tuple[dict[str, float], DataQuality]:
        if not symbols:
            return {}, DataQuality(status=Q_OK, source="client",
                                   pit_mode=pit_mode)
        if self.active:
            cutoff = self._require_cutoff(decision_cutoff_ms)
            rows, meta = self._cache.get_tickers(
                "linear", decision_cutoff_ms=cutoff, pit_mode=pit_mode)
            quality = quality_from_meta(meta)
        else:
            try:
                rows = self._client.get_tickers(category="linear")
            except Exception:
                return {}, DataQuality(status=Q_API_ERROR, source="client",
                                       pit_mode=pit_mode)
            quality = DataQuality(status=Q_OK, source="client",
                                  pit_mode=pit_mode)
        out: dict[str, float] = {}
        wanted = {s.upper() for s in symbols}
        for row in rows or []:
            symbol = str(row.get("symbol", "")).upper()
            if symbol not in wanted:
                continue
            try:
                out[symbol] = float(row.get("lastPrice"))
            except (TypeError, ValueError):
                continue
        return out, quality

    def get_last_closed_bar(
        self, symbol: str, *, decision_cutoff_ms: int | None = None,
        interval: str = "5", pit_mode: str = PIT_PROSPECTIVE,
        now_ms: int | None = None,
    ) -> Any | None:
        """The LAST CLOSED bar — the intrabar STOP/TP touch check must never
        see the forming bar.  ``None`` means NO USABLE DATA (see
        ``get_last_closed_bar_detailed`` for the reason)."""
        return self.get_last_closed_bar_detailed(
            symbol, decision_cutoff_ms=decision_cutoff_ms, interval=interval,
            pit_mode=pit_mode, now_ms=now_ms).data

    def get_last_closed_bar_detailed(
        self, symbol: str, *, decision_cutoff_ms: int | None = None,
        interval: str = "5", pit_mode: str = PIT_PROSPECTIVE,
        now_ms: int | None = None,
    ) -> ConsumerResult:
        bar, quality = self._last_closed_bar(
            symbol, decision_cutoff_ms=decision_cutoff_ms,
            pit_mode=pit_mode, interval=interval, now_ms=now_ms)
        return ConsumerResult(data=bar, quality=quality)

    def _last_closed_bar(
        self, symbol: str, *, decision_cutoff_ms: int | None,
        pit_mode: str, interval: str = "5", now_ms: int | None = None,
    ) -> tuple[Any | None, DataQuality]:
        """Last CLOSED bar, replicating the runtime's own filter exactly.

        The ME runtime fetches ``get_klines(symbol, interval, 3)`` and keeps
        ``candle for candle in candles if timestamp + interval_ms <= now_ms``
        then ``closed[-1]``.  Both modes reproduce that; only the DATA
        SOURCE differs (client vs cache).
        """
        interval_ms = _interval_ms(interval)
        if self.active:
            cutoff = self._require_cutoff(decision_cutoff_ms)
            try:
                result = self._cache.get_closed_klines(
                    symbol, interval, 2, decision_cutoff_ms=cutoff,
                    pit_mode=pit_mode)
            except Exception as exc:
                return None, DataQuality(status=Q_API_ERROR, source="cache",
                                         pit_mode=pit_mode,
                                         reason=type(exc).__name__)
            if not result.bars:
                cov = result.coverage
                return None, quality_from_meta(
                    result.meta,
                    coverage_valid=(cov.complete if cov is not None else None),
                    expected_count=(cov.expected_count if cov is not None
                                    else None),
                    actual_count=0,
                    gaps=(cov.missing if cov is not None else ()))
            last = to_candle(result.bars[-1])
            cov = result.coverage
            return last, quality_from_meta(
                result.meta,
                coverage_valid=(cov.complete if cov is not None else None),
                expected_count=(cov.expected_count if cov is not None else None),
                actual_count=(cov.actual_count if cov is not None else None),
                gaps=(cov.missing if cov is not None else ()))
        try:
            rows = self._client.get_klines(symbol, interval=interval, limit=3)
        except Exception:
            return None, DataQuality(status=Q_API_ERROR, source="client",
                                     pit_mode=pit_mode)
        ref_ms = int(now_ms) if now_ms is not None else None
        closed = []
        for row in rows or []:
            ts = int(getattr(row, "timestamp", None)
                     if not isinstance(row, (list, tuple))
                     else row[0])
            if ref_ms is None or ts + interval_ms <= ref_ms:
                closed.append(row)
        if not closed:
            return None, DataQuality(
                status=Q_MISSING, source="client", pit_mode=pit_mode,
                actual_count=0, reason="no_closed_bar")
        return closed[-1], DataQuality(
            status=Q_OK, source="client", pit_mode=pit_mode,
            actual_count=len(closed))


def _interval_ms(interval: str) -> int:
    text = str(interval).strip()
    if text in ("D", "W", "M"):
        return {"D": 86_400_000, "W": 604_800_000, "M": 2_592_000_000}[text]
    return int(text) * 60_000


# ------------------------------------------------------------------
# Research — historical range windows + latest closed (PIT)
# ------------------------------------------------------------------

class ResearchMarketDataAdapter(_AdapterBase):
    """History windows with an explicit decision cutoff (no lookahead)."""

    def __init__(
        self,
        client: Any,
        cache: MarketDataCacheV1 | None = None,
        *,
        activation: ConsumerActivation | None = None,
    ) -> None:
        super().__init__(client, cache, consumer=CONSUMER_RESEARCH,
                         activation=activation)

    def get_history(
        self, symbol: str, interval: str, start_ms: int, end_ms: int,
        *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> tuple[list, list[int]]:
        """Returns ``(bars, gaps)``.  Bars are CLOSED and cutoff-filtered;

        ``bars`` are ``app.models.Candle`` objects in BOTH modes (the
        client's own object type — never re-shaped).  ``gaps`` is empty on
        the passive path (the raw client reports none) and carries the
        detected missing timestamps on the active path — never filled.
        """
        result = self.get_history_detailed(
            symbol, interval, start_ms, end_ms,
            decision_cutoff_ms=decision_cutoff_ms, pit_mode=pit_mode)
        return result.data

    def get_history_detailed(
        self, symbol: str, interval: str, start_ms: int, end_ms: int,
        *, decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> ConsumerResult:
        if not self.active:
            rows = self._client.get_klines_range(
                symbol, interval=interval, start_ms=start_ms, end_ms=end_ms)
            rows = list(rows or [])
            return ConsumerResult(
                data=(rows, []),
                quality=DataQuality(
                    status=Q_OK, source="client", pit_mode=pit_mode,
                    pit_eligible=False, actual_count=len(rows)))
        cutoff = self._require_cutoff(decision_cutoff_ms)
        try:
            result = self._cache.get_klines_range_closed(
                symbol, interval, start_ms, end_ms,
                decision_cutoff_ms=cutoff, pit_mode=pit_mode)
        except Exception as exc:
            return ConsumerResult(
                data=([], []),
                quality=DataQuality(status=Q_API_ERROR, source="cache",
                                    pit_mode=pit_mode,
                                    reason=type(exc).__name__))
        bars = [to_candle(b) for b in result.bars]
        cov = result.coverage
        quality = quality_from_meta(
            result.meta,
            coverage_valid=(cov.complete if cov is not None else None),
            expected_count=(cov.expected_count if cov is not None else None),
            actual_count=(cov.actual_count if cov is not None else None),
            gaps=(cov.missing if cov is not None else ()))
        return ConsumerResult(data=(bars, list(result.gaps)), quality=quality)


__all__ = [
    "ActivationError", "ConsumerActivation", "ConsumerResult", "DataQuality",
    "MeRuntimeMarketDataAdapter", "ResearchMarketDataAdapter",
    "ScannerMarketDataAdapter", "ALL_CONSUMERS", "QUALITY_STATES",
    "Q_OK", "Q_INCOMPLETE", "Q_STALE", "Q_LATE", "Q_API_ERROR", "Q_MISSING",
    "Q_PIT_UNAVAILABLE", "Q_BUSY", "quality_from_meta", "to_candle",
]
