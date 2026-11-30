"""MDV1 consumer adapters — default-OFF, independently activatable.

Issue #343 scope items 7 + 10.  Four adapters (Scanner, ME V3, ME OOS2 V2,
Research) wrap :class:`~app.market_data.mdv1.provider.MarketDataCacheV1`
and expose each consumer's existing call shape.  Activation rules (the
Issue #253/#340 model):

* **default-off** — an adapter with ``active=False`` forwards EVERY call to
  the underlying ``BybitClient`` unchanged (byte-identical behavior);
* activation is a STRICT config-file boolean per consumer (Issue 231 R1:
  ``True``/``False`` literals only — strings/numbers/null are rejected);
  environment variables are never consulted (a stray env can neither flip
  nor unflip a consumer);
* each consumer activates independently; one consumer's adapter never
  affects another's data path.

#341 coordination (no double caching): the ME adapters NEVER cache funding
through MDV1 — the runtimes already own a period-aware funding provider
(Issue #341).  Funding passes through that provider verbatim, so there is
exactly ONE funding cache in the system per runtime and the two TTLs can
never conflict.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from app.market_data.mdv1.provider import (
    MarketDataCacheV1,
    ServedMeta,
)

CONSUMER_SCANNER = "scanner"
CONSUMER_ME_V3 = "me_v3"
CONSUMER_ME_OOS2_V2 = "me_oos2_v2"
CONSUMER_RESEARCH = "research"

ALL_CONSUMERS = (
    CONSUMER_SCANNER, CONSUMER_ME_V3, CONSUMER_ME_OOS2_V2, CONSUMER_RESEARCH,
)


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


# ------------------------------------------------------------------
# Scanner — strategy-context klines + market context (tickers)
# ------------------------------------------------------------------

class ScannerMarketDataAdapter(_AdapterBase):
    """Context klines (5/15/60/1D, CLOSED bars) + whole-market tickers."""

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
    ) -> list:
        """Last ``limit`` CLOSED bars — scanner context never sees a forming
        bar in a closed slot (unchanged scanner semantics: it already drops
        the forming bar; here the cache enforces it)."""
        if self.active:
            result = self._cache.get_closed_klines(
                symbol, interval, limit,
                decision_cutoff_ms=decision_cutoff_ms)
            return [list(b) for b in result.bars]
        rows = self._client.get_klines(symbol, interval=interval, limit=limit)
        return [list(r) for r in rows]

    def get_market_tickers(
        self, category: str = "linear",
        *, decision_cutoff_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        if self.active:
            rows, _meta = self._cache.get_tickers(
                category, decision_cutoff_ms=decision_cutoff_ms)
            return rows
        return self._client.get_tickers(category=category)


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
    ) -> dict[str, Any]:
        """Return ``{prices, bars, funding_rates_percent}`` for one cycle.

        Shape matches the runtime contract: ``funding_rates_percent`` maps
        symbol -> PERCENT or is ABSENT for UNKNOWN (never 0-substituted).
        """
        prices: dict[str, float] = {}
        tickers = self.get_tickers_for(price_symbols,
                                       decision_cutoff_ms=decision_cutoff_ms)
        prices.update(tickers)

        bars: dict[str, Any] = {}
        for symbol in bar_symbols:
            bar = self.get_last_closed_bar(
                symbol, decision_cutoff_ms=decision_cutoff_ms)
            if bar is not None:
                bars[symbol] = bar

        funding_rates_percent: dict[str, float] = {}
        if self._funding_provider is not None:
            # #341 provider: authoritative, period-aware.  UNKNOWN = absent.
            for symbol in funding_symbols:
                rate = self._funding_provider(symbol)
                if rate is not None:
                    funding_rates_percent[symbol] = float(rate)
        return {
            "prices": prices,
            "bars": bars,
            "funding_rates_percent": funding_rates_percent,
        }

    def get_tickers_for(
        self, symbols: list[str], *, decision_cutoff_ms: int | None = None,
    ) -> dict[str, float]:
        if not symbols:
            return {}
        if self.active:
            rows, _meta = self._cache.get_tickers(
                "linear", decision_cutoff_ms=decision_cutoff_ms)
        else:
            rows = self._client.get_tickers(category="linear")
        out: dict[str, float] = {}
        wanted = {s.upper() for s in symbols}
        for row in rows:
            symbol = str(row.get("symbol", "")).upper()
            if symbol not in wanted:
                continue
            try:
                out[symbol] = float(row.get("lastPrice"))
            except (TypeError, ValueError):
                continue
        return out

    def get_last_closed_bar(
        self, symbol: str, *, decision_cutoff_ms: int | None = None,
        interval: str = "5",
    ) -> Any | None:
        """The LAST CLOSED bar — the intrabar STOP/TP touch check must never
        see the forming bar."""
        if self.active:
            result = self._cache.get_closed_klines(
                symbol, interval, 2, decision_cutoff_ms=decision_cutoff_ms)
            return list(result.bars[-1]) if result.bars else None
        rows = self._client.get_klines(symbol, interval=interval, limit=2)
        closed = [r for r in rows]
        # Passive mode keeps EXACT legacy behavior (the runtime's own
        # provider contract governs forming-bar handling there).
        return list(closed[-1]) if closed else None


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
    ) -> tuple[list, list[int]]:
        """Returns ``(bars, gaps)``.  Bars are CLOSED and cutoff-filtered;
        gaps are reported, never filled."""
        if self.active:
            result = self._cache.get_klines_range_closed(
                symbol, interval, start_ms, end_ms,
                decision_cutoff_ms=decision_cutoff_ms)
            return [list(b) for b in result.bars], list(result.gaps)
        rows = self._client.get_klines_range(
            symbol, interval=interval, start_ms=start_ms, end_ms=end_ms)
        return [list(r) for r in rows], []

    def get_latest_closed(
        self, symbol: str, interval: str, limit: int,
        *, decision_cutoff_ms: int | None = None,
    ) -> list:
        if self.active:
            result = self._cache.get_closed_klines(
                symbol, interval, limit, decision_cutoff_ms=decision_cutoff_ms)
            return [list(b) for b in result.bars]
        rows = self._client.get_klines(symbol, interval=interval, limit=limit)
        return [list(r) for r in rows]
