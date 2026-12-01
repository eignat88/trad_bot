"""Shared scripted funding-history source + frozen LEGACY funding feed.

Used by the Issue #341 suites:

* ``tests/test_me_runtime_funding_request_optimization_v1.py``
* ``tests/test_me_runtime_funding_replay_equivalence_v1.py``

The scripted source is a faithful double of the observed Bybit v5 public
contract (see ``docs/issue341_runtime_funding_request_optimization_v1.md``
§2): ``/v5/market/funding/history`` rows carry ``fundingRate`` (fraction)
and ``fundingRateTimestamp`` (ms); ``startTime``/``endTime`` filter that
timestamp inclusively; rows come newest-first; ``limit`` truncates the
oldest end.  Publication delay is modelled explicitly: a row becomes
queryable only at ``funding timestamp + publish_lag_s``.

``LegacyFundingFeed`` is the FROZEN pre-#341 funding fetch policy (the old
``market_data.py`` funding block, verbatim semantics: one ``limit=1`` poll
per cycle, tri-state parse, the ``funding_max_age_s`` cache fallback), kept
here as the deterministic replay reference arm.
"""
from __future__ import annotations

from typing import Any

FUNDING_HISTORY_PATH = "/v5/market/funding/history"
FUNDING_INSTRUMENTS_PATH = "/v5/market/instruments-info"


class ScriptedFundingSource:
    """Raw-layer client double (``_public_get``) for the funding endpoints."""

    def __init__(
        self,
        clock: Any,
        *,
        intervals: dict[str, int | None],
        rows: dict[str, dict[int, float]],
        publish_lag_s: float = 0.0,
    ) -> None:
        self._clock = clock
        #: symbol -> ``fundingInterval`` minutes (``None`` -> empty list).
        self.intervals = dict(intervals)
        #: symbol -> {funding timestamp ms: rate FRACTION}.
        self.rows = {symbol: dict(values) for symbol, values in rows.items()}
        self.publish_lag_s = publish_lag_s
        self.history_calls = 0
        self.instrument_calls = 0
        self.calls: list[tuple[str, tuple]] = []
        self.fail_history = False
        self.fail_instruments = False
        #: When set, a history request raises this once (then clears).
        self.raise_once: Exception | None = None
        #: When set, history responses return these raw rows verbatim
        #: (malformed-row tests bypass the row builder on purpose).
        self.raw_rows: list[dict[str, str]] | None = None
        #: Optional ticker rows returned by ``get_tickers`` (may carry
        #: ``nextFundingTime`` — the provider's zero-cost grid check).
        self.tickers: list[dict[str, Any]] = []

    def get_tickers(self, category: str = "linear") -> list[dict[str, Any]]:
        return list(self.tickers)

    # -- raw layer (what BybitClient._public_get exposes) ----------------
    def _public_get(self, endpoint: str, **params: Any) -> dict[str, Any]:
        self.calls.append((endpoint, tuple(sorted(params.items()))))
        if endpoint.endswith("/v5/market/instruments-info"):
            self.instrument_calls += 1
            if self.fail_instruments:
                raise ConnectionError("instruments-info down")
            minutes = self.intervals.get(params.get("symbol"))
            if minutes is None:
                return {"result": {"list": []}}
            return {"result": {"list": [{
                "symbol": params.get("symbol"),
                "fundingInterval": minutes,
            }]}}
        if endpoint.endswith("/v5/market/funding/history"):
            self.history_calls += 1
            if self.raise_once is not None:
                exc = self.raise_once
                self.raise_once = None
                raise exc
            if self.fail_history:
                raise ConnectionError("funding history down")
            return {"result": {"list": self._history_rows(params)}}
        raise AssertionError(f"unexpected endpoint: {endpoint}")

    def _history_rows(self, params: dict[str, Any]) -> list[dict[str, str]]:
        symbol = params["symbol"]
        limit = int(params.get("limit", 200))
        if self.raw_rows is not None:
            return list(self.raw_rows[:limit])
        now_ms = int(self._clock().timestamp() * 1000)
        visible_at = now_ms - int(self.publish_lag_s * 1000)
        start = params.get("startTime")
        end = params.get("endTime")
        picked: list[int] = []
        for ts in self.rows.get(symbol, {}):
            if ts > visible_at:
                continue  # not published yet
            if start is not None and ts < int(start):
                continue
            if end is not None and ts > int(end):
                continue
            picked.append(ts)
        picked.sort(reverse=True)          # newest first
        picked = picked[:limit]            # limit truncates the oldest end
        return [
            {
                "symbol": symbol,
                "fundingRate": repr(float(self.rows[symbol][ts])),
                "fundingRateTimestamp": str(ts),
            }
            for ts in picked
        ]


class LegacyFundingFeed:
    """Frozen pre-#341 funding fetch policy (the replay reference arm).

    Verbatim semantics of the old ``market_data.py`` funding block:

    * one ``/v5/market/funding/history?limit=1`` poll per cycle per symbol;
    * tri-state parse: genuine ``0.0`` is OK, empty history is MISSING
      (never a zero), malformed rows INVALID, transport failures
      API_ERROR;
    * the ``funding_max_age_s`` cache fallback: a fresh cached value is
      served as DELAYED when the fetch fails or returns nothing new, an
      aged one is excluded as STALE (this is precisely where the legacy
      provider applied the PREVIOUS period's rate to a new period).
    """

    def __init__(
        self,
        client: ScriptedFundingSource,
        clock: Any,
        *,
        funding_max_age_s: float = 3600.0,
    ) -> None:
        self.client = client
        self._clock = clock
        self.funding_max_age_s = funding_max_age_s
        self.cache: dict[str, tuple[float, Any]] = {}
        self.history_calls = 0

    def rates(self, symbols: Any) -> dict[str, float]:
        now = self._clock()
        out: dict[str, float] = {}
        for symbol in sorted(symbols):
            fetched, value = self._fetch(symbol)
            if fetched == "OK":
                self.cache[symbol] = (value, now)
            cached = self.cache.get(symbol)
            if cached is not None:
                age = (now - cached[1]).total_seconds()
                if 0 <= age <= self.funding_max_age_s:
                    out[symbol] = cached[0]
                    continue
            # no usable cache
            if fetched == "OK":
                out[symbol] = value
        return out

    def _fetch(self, symbol: str) -> tuple[str, float | None]:
        self.history_calls += 1
        try:
            payload = self.client._public_get(
                FUNDING_HISTORY_PATH,
                category="linear", symbol=symbol, limit=1,
            )
            rows = payload["result"]["list"]
        except Exception:
            return "API_ERROR", None
        if not rows:
            return "MISSING", None
        row = rows[0]
        try:
            fraction = float(row.get("fundingRate"))
        except (TypeError, ValueError):
            return "INVALID", None
        if fraction != fraction or fraction in (float("inf"), float("-inf")):
            return "INVALID", None
        return "OK", fraction * 100.0
