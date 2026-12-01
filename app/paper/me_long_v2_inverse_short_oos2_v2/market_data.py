"""Market data provider for the ME_LONG_V2_INVERSE_SHORT_OOS2_V2 runtime (Issue #268).

One provider serves exactly what the frozen contour engine consumes:

* **prices**   — the last traded price per requested symbol (the documented
  execution policy of this contour: ``ENTRY_MODEL =
  NEXT_OBSERVED_MARKET_PRICE`` — the same ``lastPrice`` source the existing
  Paper runner and ``me_inverse_short_runner`` use);
* **bars**     — the LAST **CLOSED** OHLC bar of the configured interval,
  used only for the intrabar STOP/TP touch check of open positions;
* **funding**  — the confirmed funding rate in PERCENT of the funding period
  actually DUE for symbols with open positions (the engine owns period
  confirmation on the position row; this provider never fabricates a rate
  or a period).  Since Issue #341 the funding stream is PERIOD-AWARE: one
  confirmed rate per (exchange, category, symbol, funding timestamp),
  reused across cycles without HTTP while it is the current period and
  fresh; the previous period's rate is NEVER served for a new period.

Safety contract (all enforced here, all unit-tested):

* **No lookahead** — a bar qualifies only when
  ``open_ms + interval_ms <= now_ms`` (closed at or before the observation
  time).  A still-forming candle is never returned, so no future OHLC value
  can ever reach the engine.
* **UTC everywhere** — one injected UTC clock timestamps observations,
  closes and ages; a negative age (clock moved backwards) is never treated
  as fresh.
* **Freshness per data type** — every stream has an explicit maximum age
  (``MarketDataConfig``).  A value older than its limit is EXCLUDED, never
  silently reused.
* **Explicit triage** — every (symbol, stream) gets an honest status:
  ``OK`` (fresh observation), ``DELAYED`` (usable cached observation, the
  fetch failed or returned nothing new this cycle), ``STALE`` (exists but
  past its max age — excluded), ``MISSING`` (never observed — excluded),
  ``API_ERROR`` (fetch failed and no usable cache — excluded) or
  ``INVALID`` (malformed / non-positive / non-finite / off-grid — excluded).
  Missing or stale data is NEVER substituted with a fabricated value.
* **Global limiter untouched** — every request goes through the project's
  ``BybitClient`` (retry budget + API telemetry + shared global rate
  limiter).  This module performs no HTTP of its own and adds no bypass.
* **Period-aware funding (Issue #341)** — a funding rate is served only as
  the CONFIRMED history row of the funding instant actually due
  (``fundingRateTimestamp``): cached under
  ``(exchange, category, symbol, funding timestamp)`` with both the source
  timestamp and ``observed_at`` (a cache hit never refreshes the age),
  fetched per specific period when needed (``startTime=endTime=T``, or a
  bounded window when several periods were missed), retried within a
  bounded budget while publication is late, and NEVER substituted with the
  previous period's rate.  The per-instrument funding period comes from
  ``/v5/market/instruments-info`` (``fundingInterval``, minutes — 60/240/480
  are all in the wild) or from proven-adjacent history rows — never assumed
  to be 8 hours.  With no provable period the provider degrades honestly to
  the legacy polling cadence and says so in telemetry.
"""
from __future__ import annotations

import logging
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Exchange symbol shape accepted for API requests and responses
#: (Bybit linear perps: upper-case alphanumerics, e.g. ``BTCUSDT``).
SYMBOL_RE = re.compile(r"[A-Z0-9]{1,30}\Z")


def valid_symbol(symbol: Any) -> bool:
    """True only for a well-formed exchange symbol (never raises)."""
    return isinstance(symbol, str) and bool(SYMBOL_RE.match(symbol))

# Honest per-(symbol, stream) statuses.
STATUS_OK = "OK"
STATUS_DELAYED = "DELAYED"
STATUS_STALE = "STALE"
STATUS_MISSING = "MISSING"
STATUS_API_ERROR = "API_ERROR"
STATUS_INVALID = "INVALID"

# Statuses whose value is EXCLUDED from the snapshot handed to the engine.
EXCLUDED_STATUSES = frozenset({
    STATUS_STALE, STATUS_MISSING, STATUS_API_ERROR, STATUS_INVALID,
})

PRICE_STREAM = "price"
BAR_STREAM = "bar"
FUNDING_STREAM = "funding"

# -----------------------------------------------------------------------
# Period-aware funding provenance (Issue #341)
# -----------------------------------------------------------------------
#: Cache-key exchange component (one provider serves exactly one exchange).
FUNDING_EXCHANGE = "bybit"
#: Cache-key category component (this runtime trades linear USDT perps).
FUNDING_CATEGORY = "linear"
#: Confirmed funding rates endpoint (rows carry ``fundingRateTimestamp``).
FUNDING_HISTORY_PATH = "/v5/market/funding/history"
#: Instrument metadata endpoint carrying the PER-INSTRUMENT funding period
#: (``fundingInterval``, MINUTES) — the only authoritative source for it.
FUNDING_INSTRUMENTS_PATH = "/v5/market/instruments-info"

# Fetch reasons (telemetry; a MISS records exactly one).
FETCH_COLD_START = "COLD_START"                 # learn the grid (no anchor yet)
FETCH_NEW_PERIOD = "NEW_PERIOD"                 # a single funding instant is due
FETCH_PUBLICATION_RETRY = "PUBLICATION_RETRY"   # due instant not yet published
FETCH_CATCH_UP = "CATCH_UP"                     # several missed instants at once
FETCH_TTL_REFRESH = "TTL_REFRESH"               # same instant, observation aged
FETCH_OBLIGATION_PROBE = "OBLIGATION_PROBE"     # exact row still missing later
FETCH_DEGRADED_POLL = "DEGRADED_POLL"           # no provable period: legacy cadence
FETCH_LEGACY_HELPER = "LEGACY_HELPER"           # scripted double (no raw layer)

#: Max rows the history endpoint returns per request (API contract).
FUNDING_HISTORY_MAX_LIMIT = 200

# -----------------------------------------------------------------------
# Defaults (documented execution policy — see the deployment runbook)
# -----------------------------------------------------------------------
#: Prices: a last-traded price older than this is stale and excluded.
#: The runtime cycles at ~10s, so 30s tolerates two failed refreshes.
DEFAULT_PRICE_MAX_AGE_S = 30.0
#: Bars: only the last CLOSED bar is used; it must have closed within this
#: many seconds (two 5m intervals + slack by default).
DEFAULT_BAR_MAX_AGE_S = 600.0
#: Funding: the observed rate must have been refreshed within this window;
#: beyond it the rate is UNKNOWN (the engine leaves the obligation open).
DEFAULT_FUNDING_MAX_AGE_S = 3600.0
#: Funding publication allowance: after a funding instant, the due period's
#: history row may appear late.  Within this many seconds the provider keeps
#: retrying at ``funding_retry_interval_s`` (bounded by
#: ``funding_retry_max``); afterwards only the slow freshness cadence probes
#: it — the obligation itself stays preserved on the engine row either way.
DEFAULT_FUNDING_PUBLICATION_GRACE_S = 300.0
#: Minimum spacing between two fetch attempts for the same funding need.
DEFAULT_FUNDING_RETRY_INTERVAL_S = 30.0
#: Bounded fast-retry attempts per funding period (then slow cadence).
DEFAULT_FUNDING_RETRY_MAX = 8
#: How long the per-instrument funding period (instruments-info) is trusted
#: before re-checking it (interval changes are also detected from history).
DEFAULT_FUNDING_INSTRUMENT_TTL_S = 86400.0
#: OHLC interval used for the intrabar stop/target check (minutes).
DEFAULT_BAR_INTERVAL = "5"

ENV_PRICE_MAX_AGE = "ME_INVERSE_SHORT_MD_PRICE_MAX_AGE_S"
ENV_BAR_MAX_AGE = "ME_INVERSE_SHORT_MD_BAR_MAX_AGE_S"
ENV_FUNDING_MAX_AGE = "ME_INVERSE_SHORT_MD_FUNDING_MAX_AGE_S"
ENV_BAR_INTERVAL = "ME_INVERSE_SHORT_MD_BAR_INTERVAL"
ENV_FUNDING_PUBLICATION_GRACE = "ME_INVERSE_SHORT_MD_FUNDING_PUBLICATION_GRACE_S"
ENV_FUNDING_RETRY_INTERVAL = "ME_INVERSE_SHORT_MD_FUNDING_RETRY_INTERVAL_S"
ENV_FUNDING_RETRY_MAX = "ME_INVERSE_SHORT_MD_FUNDING_RETRY_MAX"
ENV_FUNDING_INSTRUMENT_TTL = "ME_INVERSE_SHORT_MD_FUNDING_INSTRUMENT_TTL_S"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


def _positive_float(raw: Any, name: str) -> float:
    try:
        number = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name}_INVALID:{raw!r}") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name}_INVALID:{raw!r}")
    return number


def _positive_int(raw: Any, name: str) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"{name}_INVALID:{raw!r}")
    try:
        number = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{name}_INVALID:{raw!r}") from None
    if isinstance(raw, float) and raw != int(raw):
        raise ValueError(f"{name}_INVALID:{raw!r}")
    if number <= 0:
        raise ValueError(f"{name}_INVALID:{raw!r}")
    return number


@dataclass(frozen=True)
class MarketDataConfig:
    """Per-stream freshness limits + bar interval (all values validated).

    The ``funding_*`` extras (Issue #341) bound the PERIOD-AWARE funding
    fetcher: publication allowance, bounded retry cadence/budget and the
    instruments-info trust window.  The freshness window itself
    (``funding_max_age_s``) is unchanged and still gates every served rate.
    """

    price_max_age_s: float = DEFAULT_PRICE_MAX_AGE_S
    bar_max_age_s: float = DEFAULT_BAR_MAX_AGE_S
    funding_max_age_s: float = DEFAULT_FUNDING_MAX_AGE_S
    funding_publication_grace_s: float = DEFAULT_FUNDING_PUBLICATION_GRACE_S
    funding_retry_interval_s: float = DEFAULT_FUNDING_RETRY_INTERVAL_S
    funding_retry_max: int = DEFAULT_FUNDING_RETRY_MAX
    funding_instrument_ttl_s: float = DEFAULT_FUNDING_INSTRUMENT_TTL_S
    bar_interval: str = DEFAULT_BAR_INTERVAL

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "price_max_age_s",
            _positive_float(self.price_max_age_s, "PRICE_MAX_AGE"),
        )
        object.__setattr__(
            self, "bar_max_age_s",
            _positive_float(self.bar_max_age_s, "BAR_MAX_AGE"),
        )
        object.__setattr__(
            self, "funding_max_age_s",
            _positive_float(self.funding_max_age_s, "FUNDING_MAX_AGE"),
        )
        object.__setattr__(
            self, "funding_publication_grace_s",
            _positive_float(
                self.funding_publication_grace_s, "FUNDING_PUBLICATION_GRACE",
            ),
        )
        object.__setattr__(
            self, "funding_retry_interval_s",
            _positive_float(
                self.funding_retry_interval_s, "FUNDING_RETRY_INTERVAL",
            ),
        )
        object.__setattr__(
            self, "funding_retry_max",
            _positive_int(self.funding_retry_max, "FUNDING_RETRY_MAX"),
        )
        object.__setattr__(
            self, "funding_instrument_ttl_s",
            _positive_float(
                self.funding_instrument_ttl_s, "FUNDING_INSTRUMENT_TTL",
            ),
        )
        interval = str(self.bar_interval).strip()
        try:
            minutes = int(interval)
        except (TypeError, ValueError):
            raise ValueError(f"BAR_INTERVAL_INVALID:{self.bar_interval!r}") from None
        if minutes <= 0 or minutes > 1440:
            raise ValueError(f"BAR_INTERVAL_INVALID:{self.bar_interval!r}")
        object.__setattr__(self, "bar_interval", str(minutes))

    @property
    def interval_ms(self) -> int:
        return int(self.bar_interval) * 60_000

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "MarketDataConfig":
        """Build the config from the documented environment overrides.

        Any malformed value raises ``ValueError`` — the runtime fails fast
        at startup instead of trading on an unexpected freshness window.
        """
        source = os.environ if env is None else env
        overrides: dict[str, Any] = {}
        for key, attr in (
            (ENV_PRICE_MAX_AGE, "price_max_age_s"),
            (ENV_BAR_MAX_AGE, "bar_max_age_s"),
            (ENV_FUNDING_MAX_AGE, "funding_max_age_s"),
            (ENV_FUNDING_PUBLICATION_GRACE, "funding_publication_grace_s"),
            (ENV_FUNDING_RETRY_INTERVAL, "funding_retry_interval_s"),
            (ENV_FUNDING_RETRY_MAX, "funding_retry_max"),
            (ENV_FUNDING_INSTRUMENT_TTL, "funding_instrument_ttl_s"),
        ):
            raw = source.get(key)
            if raw is not None and str(raw).strip():
                overrides[attr] = raw
        raw_interval = source.get(ENV_BAR_INTERVAL)
        if raw_interval is not None and str(raw_interval).strip():
            overrides["bar_interval"] = raw_interval
        return cls(**overrides)


@dataclass(frozen=True)
class MarketDataSnapshot:
    """One cycle's market data: usable values + honest per-symbol triage."""

    observed_at: datetime
    prices: dict[str, float] = field(default_factory=dict)
    bars: dict[str, dict[str, float]] = field(default_factory=dict)
    funding_rates_percent: dict[str, float] = field(default_factory=dict)
    price_age_ms: dict[str, int] = field(default_factory=dict)
    statuses: dict[str, dict[str, str]] = field(default_factory=dict)
    api_errors: int = 0
    #: Issue #341 funding telemetry for this cycle (JSON-safe; see
    #: ``MarketDataProvider.funding_telemetry``).
    funding_stats: dict[str, Any] = field(default_factory=dict)
    #: ME_RUNTIME_TELEMETRY_EXTENSION_V1: per-kind time provenance measured
    #: at DECISION time (price / bar / funding) — fetch age, source-event
    #: age, cache residency and the structural-zero marker.  A ``None``
    #: measure is UNMEASURABLE (never a fabricated zero).
    freshness: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def max_price_age_ms(self) -> int | None:
        """Age of the OLDEST price actually handed to the engine.

        ``None`` when no usable price exists (excluded/stale symbols do
        not inflate the age of the data the engine trades on).
        """
        ages = [
            self.price_age_ms[symbol] for symbol in self.prices
            if symbol in self.price_age_ms
        ]
        return max(ages) if ages else None

    def status(self, symbol: str, stream: str) -> str:
        return self.statuses.get(symbol, {}).get(stream, STATUS_MISSING)

    def price_status(self, symbol: str) -> str:
        return self.status(symbol, PRICE_STREAM)

    def entry_refusals(self, symbols: Any) -> list[str]:
        """Per-symbol price blockers for prospective entries (sorted)."""
        refusals: list[str] = []
        for symbol in sorted(set(symbols or ())):
            status = self.price_status(symbol)
            if status != STATUS_OK:
                refusals.append(f"PRICE_{status}:{symbol}")
        return refusals

    def summary(self) -> dict[str, int]:
        """Counts per price status (telemetry-friendly, no symbol spam)."""
        counts: dict[str, int] = {}
        for streams in self.statuses.values():
            status = streams.get(PRICE_STREAM, STATUS_MISSING)
            counts[status] = counts.get(status, 0) + 1
        return counts


# -----------------------------------------------------------------------
# Period-aware funding observations (Issue #341)
# -----------------------------------------------------------------------
@dataclass(frozen=True)
class FundingRateObservation:
    """One CONFIRMED funding-history row with full provenance.

    The cache key is ``(exchange, category, symbol, funding timestamp)``.
    BOTH timestamps are kept: ``funding_ts_ms`` is the SOURCE event instant
    published by the exchange (``fundingRateTimestamp``) and ``observed_at``
    is when THIS process confirmed the row.  A cache hit never refreshes
    ``observed_at`` — the observation age keeps running from the real
    confirmation and is gated by ``funding_max_age_s`` unchanged.  Units:
    ``rate_percent`` is PERCENT (the API fraction is converted exactly once
    at parse time) and a genuine ``0.0`` is a confirmed value.
    """

    rate_percent: float
    funding_ts_ms: int
    observed_at: datetime


@dataclass
class _FundingSymbolState:
    """Per-symbol funding-event bookkeeping (in-memory only)."""

    #: Newest CONFIRMED funding instant — the event-grid anchor.
    anchor_ms: int | None = None
    #: Per-instrument funding period in SECONDS, discovered from
    #: instruments-info (``fundingInterval`` minutes) or from proven-adjacent
    #: history rows.  NEVER assumed to be 8 hours.
    interval_s: float | None = None
    #: ``"instruments-info"`` | ``"history"`` | ``None``.
    interval_source: str | None = None
    interval_checked_at: datetime | None = None
    #: Bounded-retry bookkeeping for the funding instant being resolved.
    pending_event_ms: int | None = None
    pending_attempts: int = 0
    pending_last_attempt_at: datetime | None = None
    #: Slow probe cadence for older unresolved instants.
    probe_last_at: datetime | None = None
    #: Set when the exchange's own ``nextFundingTime`` disagrees with the
    #: known grid: the next resolve must RE-VERIFY the grid from a proven
    #: adjacent history pair instead of blindly reusing the cached rate.
    force_pair_fetch: bool = False
    #: Due-but-unconfirmed funding instants -> first seen (UTC).  Each entry
    #: is an OBLIGATION of exact history correspondence: it may only leave
    #: this ledger through its OWN confirmed ``fundingRateTimestamp`` row —
    #: never through a neighbouring period's rate.
    unresolved_ms: dict[int, datetime] = field(default_factory=dict)


class FundingFeedTelemetry:
    """Cumulative funding fetch telemetry (Issue #341).  Plain counters."""

    def __init__(self) -> None:
        self.hits = 0
        self.misses = 0
        self.fetch_reasons: dict[str, int] = {}
        self.history_calls = 0
        self.instrument_calls = 0
        self.instrument_errors = 0
        self.cold_start_failures = 0
        self.retry_gated = 0
        self.confirmed_rows = 0
        self.invalid_rows = 0
        self.interval_changes = 0
        self.publication_lag_ms_last: int | None = None
        self.publication_lag_ms_max: int | None = None
        self.served_age_ms_last: int | None = None
        self.source_age_ms_last: int | None = None
        # ME_RUNTIME_TELEMETRY_EXTENSION_V1: per-symbol provenance of the
        # served observations (fetch age, source-event age), refreshed on
        # every serve and folded into the cycle's freshness block.
        self._served_by_symbol: dict[str, tuple[int | None, int | None]] = {}
        self._call_times: list[float] = []   # epoch seconds of history calls

    def note_served(
        self,
        symbol: str,
        age_ms: int | None,
        source_age_ms: int | None,
    ) -> None:
        """Record one served rate: observation age + source-event age."""
        self.served_age_ms_last = age_ms
        self.source_age_ms_last = source_age_ms
        self._served_by_symbol[symbol] = (age_ms, source_age_ms)

    def served_by_symbol(self) -> dict[str, tuple[int | None, int | None]]:
        """``symbol -> (observation age ms, source-event age ms)``."""
        return dict(self._served_by_symbol)

    def record_history_call(self, now: datetime) -> None:
        self.history_calls += 1
        self._call_times.append(now.timestamp())
        self._prune(now)

    def _prune(self, now: datetime) -> None:
        cutoff = now.timestamp() - 3600.0
        while self._call_times and self._call_times[0] < cutoff:
            self._call_times.pop(0)

    def record_confirmation(self, lag_ms: int) -> None:
        self.confirmed_rows += 1
        self.publication_lag_ms_last = lag_ms
        if (
            self.publication_lag_ms_max is None
            or lag_ms > self.publication_lag_ms_max
        ):
            self.publication_lag_ms_max = lag_ms

    def as_dict(
        self,
        now: datetime,
        *,
        unresolved_by_symbol: dict[str, list[int]],
        interval_unknown_symbols: list[str],
    ) -> dict[str, Any]:
        """JSON-safe telemetry block (also embedded in the cycle record)."""
        self._prune(now)
        return {
            "hits": self.hits,
            "misses": self.misses,
            "fetch_reasons": dict(sorted(self.fetch_reasons.items())),
            "history_calls": self.history_calls,
            "instrument_calls": self.instrument_calls,
            "instrument_errors": self.instrument_errors,
            "cold_start_failures": self.cold_start_failures,
            "retry_gated": self.retry_gated,
            "calls_last_hour": len(self._call_times),
            "confirmed_rows": self.confirmed_rows,
            "invalid_rows": self.invalid_rows,
            "interval_changes": self.interval_changes,
            "publication_lag_ms_last": self.publication_lag_ms_last,
            "publication_lag_ms_max": self.publication_lag_ms_max,
            "served_age_ms_last": self.served_age_ms_last,
            "source_age_ms_last": self.source_age_ms_last,
            "unresolved_obligations": sum(
                len(values) for values in unresolved_by_symbol.values()
            ),
            "unresolved_by_symbol": {
                symbol: sorted(values)
                for symbol, values in sorted(unresolved_by_symbol.items())
            },
            "interval_unknown_symbols": sorted(interval_unknown_symbols),
        }


class MarketDataProvider:
    """Freshness-checked, no-lookahead market data over the shared client.

    The provider keeps only observation caches (value + observed-at); every
    value handed out has passed its stream's freshness window and validity
    checks for THIS cycle.  All HTTP goes through the injected client
    (``BybitClient``), which owns retry policy, API telemetry and the
    global rate limiter.
    """

    def __init__(
        self,
        client: Any,
        *,
        clock: Callable[[], datetime] | None = None,
        config: MarketDataConfig | None = None,
    ) -> None:
        self.client = client
        self._clock = clock or _utc_now
        self.config = config or MarketDataConfig()
        # value -> observation time (UTC), per stream, per symbol.
        self._price_cache: dict[str, tuple[float, datetime]] = {}
        self._funding_cache: dict[str, tuple[float, datetime]] = {}
        # Issue #341 period-aware funding state.
        # (exchange, category, symbol, funding timestamp) -> observation.
        self._funding_by_event: dict[
            tuple[str, str, str, int], FundingRateObservation
        ] = {}
        self._funding_state: dict[str, _FundingSymbolState] = {}
        self._funding_telemetry = FundingFeedTelemetry()
        # Newest ``nextFundingTime`` per symbol, captured from the ticker
        # rows this provider already fetches for prices (zero extra calls).
        self._funding_next_ms: dict[str, int] = {}
        # Scripted-double dispatch guard (warn-once; see ``_funding_rate_for``).
        self._legacy_fallback_warned = False

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _age_ms(observed_at: datetime, now: datetime) -> int | None:
        """Observation age in ms; ``None`` when the clock moved backwards
        (a negative age is NEVER treated as fresh)."""
        delta = (now - observed_at).total_seconds() * 1000.0
        if delta < 0:
            return None
        return int(round(delta))

    def _cache_status(
        self,
        cache: tuple[float, datetime] | None,
        now: datetime,
        max_age_s: float,
        *,
        fetch_failed: bool,
        refreshed: bool,
        invalid_response: bool = False,
    ) -> tuple[str, float | None, int | None]:
        """Triage one (symbol, stream) observation (price / funding).

        ``fetch_failed``    the whole request raised this cycle;
        ``refreshed``       THIS symbol got a valid new value this cycle;
        ``invalid_response`` the response carried a value for this symbol
                            but it was malformed / non-finite / non-positive.

        Returns ``(status, usable_value, age_ms)``.  A stale cached value
        is reported ``STALE`` even when the fetch also failed (the age is
        the reason it cannot be used; the failure itself is still counted
        in the snapshot's ``api_errors``).
        """
        if cache is None:
            if fetch_failed:
                return STATUS_API_ERROR, None, None
            if invalid_response:
                return STATUS_INVALID, None, None
            return STATUS_MISSING, None, None
        value, observed_at = cache
        age_ms = self._age_ms(observed_at, now)
        if age_ms is None:
            # Clock went backwards: never usable, honestly reported.
            return STATUS_INVALID, None, None
        if age_ms > max_age_s * 1000.0:
            return STATUS_STALE, None, age_ms
        if refreshed:
            return STATUS_OK, value, age_ms
        # Usable cached observation: fresh, but not refreshed this cycle.
        return STATUS_DELAYED, value, age_ms

    @staticmethod
    def _valid_price(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number) or number <= 0:
            return None
        return number

    def _expire_on_return(
        self,
        final_now: datetime,
        statuses: dict[str, dict[str, str]],
        prices: dict[str, float],
        price_age_ms: dict[str, int],
        bars: dict[str, dict[str, float]],
        funding: dict[str, float],
    ) -> None:
        """Drop observations that aged out BEFORE the snapshot returned.

        The per-stream triage inside ``snapshot()`` runs against the time
        the cycle STARTED, but the bar and funding requests in between
        (retries included) can consume seconds — a quote that was fresh
        when fetched may be older than ``price_max_age_s`` by the time
        the snapshot reaches the engine (Codex R2 P1).  This gate runs
        immediately before the return: every USABLE observation is
        re-checked against the CURRENT UTC clock and anything no longer
        provably fresh is removed and honestly re-triaged ``STALE`` —
        never passed on as ``OK`` with an age that was true only at cycle
        start, and never substituted with a last-known value.
        """
        final_ms = int(final_now.timestamp() * 1000)
        for symbol in list(prices):
            cached = self._price_cache.get(symbol)
            age_ms = self._age_ms(cached[1], final_now) if cached else None
            if age_ms is None or age_ms > self.config.price_max_age_s * 1000.0:
                prices.pop(symbol)
                if age_ms is not None:
                    # Diagnostic age of the newest observation (updated
                    # to the RETURN time — that is what excluded it).
                    price_age_ms[symbol] = age_ms
                statuses[symbol][PRICE_STREAM] = STATUS_STALE
        for symbol, bar in list(bars.items()):
            age_ms = final_ms - int(bar["close_ms"])
            if age_ms < 0 or age_ms > self.config.bar_max_age_s * 1000.0:
                # ``age_ms < 0`` = the clock moved backwards mid-cycle:
                # never fresh, honestly reported.
                bars.pop(symbol)
                statuses[symbol][BAR_STREAM] = STATUS_STALE
        for symbol in list(funding):
            cached = self._funding_cache.get(symbol)
            age_ms = self._age_ms(cached[1], final_now) if cached else None
            if age_ms is None or age_ms > self.config.funding_max_age_s * 1000.0:
                funding.pop(symbol)
                statuses[symbol][FUNDING_STREAM] = STATUS_STALE

    # ------------------------------------------------------------------
    # snapshot
    # ------------------------------------------------------------------
    def snapshot(
        self,
        *,
        price_symbols: Any = (),
        bar_symbols: Any = (),
        funding_symbols: Any = (),
    ) -> MarketDataSnapshot:
        """Fetch one cycle's data.  Never raises on data problems.

        ``price_symbols``   — symbols that need a last price (open
                              positions + prospective entry events);
        ``bar_symbols``     — symbols that need the last CLOSED bar (open
                              positions only — entries use the price);
        ``funding_symbols`` — symbols that need a funding rate (open
                              positions only).
        """
        price_symbols = set(price_symbols or ())
        bar_symbols = set(bar_symbols or ())
        funding_symbols = set(funding_symbols or ())
        # Symbol integrity: a malformed symbol (corrupt row / bad caller)
        # is rejected BEFORE any request is made — never sent to the API.
        requested = price_symbols | bar_symbols | funding_symbols
        malformed = sorted(s for s in requested if not valid_symbol(s))
        if malformed:
            logger.warning(
                "me inverse short oos2 v2 market data: malformed symbol(s) refused "
                "(no request is made for them): %s", malformed[:5],
            )
            price_symbols = {s for s in price_symbols if valid_symbol(s)}
            bar_symbols = {s for s in bar_symbols if valid_symbol(s)}
            funding_symbols = {s for s in funding_symbols if valid_symbol(s)}
        now = _as_utc(self._clock())
        if now is None:
            raise ValueError("MUST_USE_UTC_CLOCK")

        statuses: dict[str, dict[str, str]] = {
            symbol: {
                PRICE_STREAM: STATUS_MISSING,
                BAR_STREAM: STATUS_MISSING,
                FUNDING_STREAM: STATUS_MISSING,
            }
            for symbol in (price_symbols | bar_symbols | funding_symbols)
        }
        prices: dict[str, float] = {}
        price_age_ms: dict[str, int] = {}
        bars: dict[str, dict[str, float]] = {}
        funding: dict[str, float] = {}
        api_errors = 0

        # ---- prices: ONE tickers request for every requested symbol ----
        # ME_RUNTIME_TELEMETRY_EXTENSION_V1 (review 3.4): provenance capture
        # rides the SAME request (no extra REST call).  The response's
        # ``time`` is the EXCHANGE RESPONSE instant (server clock) — it is
        # NEVER presented as the quote's source-event time; a per-quote
        # source event stays unmeasured (None) while the V5 tickers payload
        # carries no such field.
        price_provenance: dict[str, tuple[datetime, bool]] = {}
        exchange_response_ms: int | None = None
        quote_source_event_ms: int | None = None
        if price_symbols:
            rows: list[dict[str, Any]] | None = None
            try:
                timed_getter = getattr(self.client, "get_tickers_timed", None)
                if timed_getter is not None:
                    raw_rows, exchange_response_ms, quote_source_event_ms = (
                        timed_getter("linear"))
                    rows = list(raw_rows or [])
                else:
                    rows = list(self.client.get_tickers("linear") or [])
            except Exception:
                api_errors += 1
                logger.warning(
                    "me inverse short oos2 v2 market data: ticker fetch failed "
                    "(%d symbol(s) fall back to their cache; stale/absent "
                    "prices are excluded — entries fail closed, exits hold)",
                    len(price_symbols), exc_info=True,
                )
            fetched_ok = rows is not None
            fresh: dict[str, float] = {}
            invalid_seen: set[str] = set()
            if rows is not None:
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    symbol = row.get("symbol")
                    if symbol not in price_symbols:
                        continue
                    self._track_next_funding(symbol, row)
                    value = self._valid_price(row.get("lastPrice"))
                    if value is None:
                        # Malformed quote: never cached, never used.
                        invalid_seen.add(symbol)
                        continue
                    fresh[symbol] = value
                    self._price_cache[symbol] = (value, now)
            for symbol in sorted(price_symbols):
                status, value, age = self._cache_status(
                    self._price_cache.get(symbol), now,
                    self.config.price_max_age_s,
                    fetch_failed=not fetched_ok,
                    refreshed=symbol in fresh,
                    invalid_response=symbol in invalid_seen,
                )
                statuses[symbol][PRICE_STREAM] = status
                if value is not None:
                    prices[symbol] = value
                    cache_entry = self._price_cache.get(symbol)
                    updated_at = cache_entry[1] if cache_entry else now
                    price_provenance[symbol] = (
                        updated_at, symbol not in fresh,
                    )
                if age is not None:
                    # Diagnostic age of the newest OBSERVATION of this
                    # symbol (stale ones included); usable prices only
                    # feed ``max_price_age_ms`` below.
                    price_age_ms[symbol] = age

        # ---- bars: LAST CLOSED OHLC only (no lookahead) ---------------
        bars_provenance: dict[str, tuple[datetime, int]] = {}
        for symbol in sorted(bar_symbols):
            try:
                candles = self.client.get_klines(
                    symbol, self.config.bar_interval, 3,
                )
            except Exception:
                api_errors += 1
                logger.warning(
                    "me inverse short oos2 v2 market data: kline fetch failed for %s "
                    "(no bar handed to the engine this cycle; the intrabar "
                    "check falls back to the observed price)",
                    symbol, exc_info=True,
                )
                statuses[symbol][BAR_STREAM] = STATUS_API_ERROR
                continue
            # ME_RUNTIME_TELEMETRY_EXTENSION_V1: the fetch completion
            # instant is captured here — decision-time fetch ages below
            # never reuse the cycle-start ``now`` (no structural zero).
            bars_fetched_at = _as_utc(self._clock()) or now
            now_ms = int(now.timestamp() * 1000)
            interval_ms = self.config.interval_ms
            closed = [
                candle for candle in (candles or [])
                if int(candle.timestamp) + interval_ms <= now_ms
            ]
            if not closed:
                # Only still-forming candles were returned (or none at all).
                statuses[symbol][BAR_STREAM] = STATUS_MISSING
                continue
            last = closed[-1]
            open_ms = int(last.timestamp)
            close_ms = open_ms + interval_ms
            if open_ms % interval_ms != 0:
                # Off-grid bar: reject rather than guess the range.
                logger.warning(
                    "me inverse short oos2 v2 market data: off-grid bar rejected: "
                    "symbol=%s open_ms=%s interval=%s",
                    symbol, open_ms, self.config.bar_interval,
                )
                statuses[symbol][BAR_STREAM] = STATUS_INVALID
                continue
            high = self._valid_price(last.high)
            low = self._valid_price(last.low)
            if high is None or low is None or high < low:
                statuses[symbol][BAR_STREAM] = STATUS_INVALID
                continue
            age_ms = now_ms - close_ms  # >= 0 by the closed filter above
            if age_ms > self.config.bar_max_age_s * 1000.0:
                statuses[symbol][BAR_STREAM] = STATUS_STALE
                continue
            statuses[symbol][BAR_STREAM] = STATUS_OK
            # ``close_ms`` is the bar's provenance: the runtime clips every
            # bar to the position entry time (review P1) and treats a bar
            # WITHOUT a known close time as inadmissible for exits.
            bars[symbol] = {
                "high": high, "low": low,
                "open_ms": open_ms, "close_ms": close_ms,
            }
            bars_provenance[symbol] = (bars_fetched_at, close_ms)

        # ---- funding: PERIOD-AWARE confirmed rate in PERCENT (Issue #341;
        # tri-state preserved — genuine 0.0 is a value, MISSING/INVALID/
        # API_ERROR stay UNKNOWN and an empty/late history is NEVER a zero) --
        for symbol in sorted(funding_symbols):
            status, value, fetch_exc = self._funding_rate_for(symbol, now)
            statuses[symbol][FUNDING_STREAM] = status
            if value is not None:
                funding[symbol] = value
            if fetch_exc is not None:
                # Counted on the FETCH failure itself (even when a usable
                # cached observation of the same period is served), exactly
                # like the pre-#341 provider.
                api_errors += 1
                logger.warning(
                    "me inverse short oos2 v2 market data: funding fetch failed for "
                    "%s (rate stays UNKNOWN — the obligation is preserved, "
                    "nothing is booked, no zero is fabricated)",
                    symbol, exc_info=fetch_exc,
                )
            elif status == STATUS_MISSING:
                # The DUE funding period has no confirmed row yet (empty or
                # not-yet-published history): no observation was made — the
                # rate stays UNKNOWN and the previous period's rate is NEVER
                # substituted for the new one.
                logger.debug(
                    "me inverse short oos2 v2 market data: due funding period "
                    "unconfirmed for %s — rate remains UNKNOWN (no zero "
                    "fabricated, no previous-period substitution)",
                    symbol,
                )

        # ---- RETURN-TIME freshness gate (Codex R2 P1) ------------------
        # The triage above ran at cycle START; the bar/funding requests
        # may have consumed seconds since.  Re-check every usable
        # observation against the CURRENT clock before returning.
        final_now = _as_utc(self._clock())
        self._expire_on_return(
            final_now if final_now is not None else now,
            statuses, prices, price_age_ms, bars, funding,
        )

        # ME_RUNTIME_TELEMETRY_EXTENSION_V1: the freshness split (4.2) is
        # computed at DECISION time (return gate), per kind and per source
        # event — a same-``now`` structural zero can never stand alone as
        # proof of freshness.
        decision = final_now if final_now is not None else now
        funding_stats = self.funding_telemetry(symbols=funding_symbols, now=decision)
        freshness = self._freshness_block(
            decision=decision,
            prices=prices,
            price_provenance=price_provenance,
            quote_event_ms=quote_source_event_ms,
            exchange_response_ms=exchange_response_ms,
            bars=bars,
            bars_provenance=bars_provenance,
            funding=funding,
            served_by_symbol=self._funding_telemetry.served_by_symbol(),
        )

        return MarketDataSnapshot(
            observed_at=now,
            prices=prices,
            bars=bars,
            funding_rates_percent=funding,
            price_age_ms=price_age_ms,
            statuses=statuses,
            api_errors=api_errors,
            funding_stats=funding_stats,
            freshness=freshness,
        )

    @staticmethod
    def _freshness_block(
        *,
        decision: datetime,
        prices: dict[str, float],
        price_provenance: dict[str, tuple[datetime, bool]],
        quote_event_ms: int | None,
        exchange_response_ms: int | None = None,
        bars: dict[str, dict[str, float]],
        bars_provenance: dict[str, tuple[datetime, int]],
        funding: dict[str, float],
        served_by_symbol: dict[str, tuple[int | None, int | None]],
    ) -> dict[str, dict[str, Any]]:
        """Per-kind time provenance of the data handed to the engine.

        Five separated dimensions per kind (price / closed candles /
        funding), all measured at the DECISION instant (review 3.4):

        * ``fetch_age_ms``         — since the data was received;
        * ``event_age_ms``         — since the SOURCE market event (a real
          per-quote/bar/rate event time; ``None`` when unmeasurable —
          never fabricated);
        * ``exchange_response_age_ms`` — since the EXCHANGE's response
          clock (``time`` of the response).  It is a server clock, NOT a
          source-event time, and is labelled as such — the two are never
          conflated;
        * ``cache_residency_ms``   — time spent in cache;
        * ``evidence``             — the strongest clock this kind carries:
          ``source_event_time`` > ``exchange_response_time`` > ``fetch_only``
          > ``structural_zero_only`` > ``absent``.  ``structural_zero_only``
          (all-zero fetch ages without ANY independent clock) is never
          standalone proof of freshness.
        ``None`` means unmeasurable, never zero.
        """
        decision_ms = int(decision.timestamp() * 1000.0)

        def _age_ms(since: datetime) -> int:
            return max(0, int((decision - since).total_seconds() * 1000.0))

        def _kind(
            fetch_ages: list[int],
            event_ages: list[int],
            residency_ages: list[int],
            total: int,
            cache_served: int,
            exchange_ages: list[int] | None = None,
        ) -> dict[str, Any]:
            exchange_ages = exchange_ages or []
            if event_ages:
                evidence = "source_event_time"
            elif exchange_ages:
                evidence = "exchange_response_time"
            elif fetch_ages and any(age > 0 for age in fetch_ages):
                evidence = "fetch_only"
            elif fetch_ages:
                evidence = "structural_zero_only"
            else:
                evidence = "absent"
            return {
                "symbols": total,
                "symbols_measured": len(fetch_ages),
                "event_measured": len(event_ages),
                "exchange_response_measured": len(exchange_ages),
                "cache_served": cache_served,
                "fetch_age_ms_max": max(fetch_ages) if fetch_ages else None,
                "event_age_ms_max": max(event_ages) if event_ages else None,
                "exchange_response_age_ms_max": (
                    max(exchange_ages) if exchange_ages else None
                ),
                "cache_residency_ms_max": (
                    max(residency_ages) if residency_ages else None
                ),
                "structural_zero_only": bool(fetch_ages)
                and not event_ages
                and not exchange_ages
                and all(age == 0 for age in fetch_ages),
                "evidence": evidence,
            }

        price_fetch: list[int] = []
        price_event: list[int] = []
        price_exchange: list[int] = []
        price_residency: list[int] = []
        price_cache_served = 0
        for symbol, (updated_at, from_cache) in price_provenance.items():
            if symbol not in prices:
                continue  # expired at the return gate: not decision data
            age = _age_ms(updated_at)
            price_fetch.append(age)
            if from_cache:
                price_cache_served += 1
                price_residency.append(age)  # a cache hit ages since fetch
            else:
                price_residency.append(0)  # handed over straight from fetch
            if quote_event_ms is not None:
                price_event.append(max(0, decision_ms - quote_event_ms))
            if exchange_response_ms is not None:
                price_exchange.append(
                    max(0, decision_ms - exchange_response_ms))

        bar_fetch: list[int] = []
        bar_event: list[int] = []
        for symbol, (fetched_at, close_ms) in bars_provenance.items():
            if symbol not in bars:
                continue
            bar_fetch.append(_age_ms(fetched_at))
            bar_event.append(max(0, decision_ms - int(close_ms)))

        fund_fetch: list[int] = []
        fund_event: list[int] = []
        for symbol in funding:
            served = served_by_symbol.get(symbol)
            if served is None:
                continue
            fetch_age, event_age = served
            if fetch_age is not None:
                fund_fetch.append(int(fetch_age))
            if event_age is not None:
                fund_event.append(int(event_age))

        return {
            "price": _kind(
                price_fetch, price_event, price_residency,
                len(prices), price_cache_served,
                exchange_ages=price_exchange,
            ),
            "bar": _kind(bar_fetch, bar_event, [], len(bars), 0),
            "funding": _kind(fund_fetch, fund_event, [], len(funding), 0),
        }

    @staticmethod
    def _valid_price_or_zero(value: Any) -> float | None:
        """Funding may legitimately be exactly 0.0 — but never NaN/inf."""
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number):
            return None
        return number

    def _fetch_funding_rate(
        self, symbol: str,
    ) -> tuple[str, float | None, BaseException | None]:
        """Fetch one funding rate WITHOUT collapsing "no history" into 0.0.

        ``BybitClient.get_funding_rate`` returns a literal ``0.0`` when
        the funding-history response is an EMPTY list — a value
        indistinguishable from a CONFIRMED zero rate.  Adopting it would
        permanently advance ``funding_periods_charged`` with a fabricated
        zero (Codex R2 P2).  This adapter goes through the SAME Bybit API
        layer that helper uses (``_public_get`` — budgeted, retried,
        limiter- and telemetry-aware) but keeps the tri-state:

          * ``("OK", rate_percent, None)``   — a history row was present
            (a genuine 0.0 included);
          * ``("MISSING", None, None)``      — the history list is empty
            (not yet published): UNKNOWN, never a zero;
          * ``("INVALID", None, None)``      — the row exists but is
            malformed / non-finite;
          * ``("API_ERROR", None, exc)``     — the request failed.

        Scripted doubles without the raw layer keep their existing
        behaviour through the public helper.  ``BybitClient`` itself is
        NOT modified — its historical contract serves other callers
        unchanged (regression: tests/test_bybit_*).
        """
        raw_get = getattr(self.client, "_public_get", None)
        if not callable(raw_get):
            # Scripted test double: only the public helper exists.
            try:
                raw = self.client.get_funding_rate(symbol)
            except Exception as exc:
                return STATUS_API_ERROR, None, exc
            value = self._valid_price_or_zero(raw)
            if value is None:
                return STATUS_INVALID, None, None
            return STATUS_OK, value, None
        try:
            payload = raw_get(
                "/v5/market/funding/history",
                category="linear", symbol=symbol, limit=1,
            )
            rows = payload["result"]["list"]
        except Exception as exc:
            return STATUS_API_ERROR, None, exc
        if not rows:
            # Empty history: no observation was made.  NEVER 0.0.
            return STATUS_MISSING, None, None
        row = rows[0] if isinstance(rows[0], dict) else None
        value = self._valid_price_or_zero(
            row.get("fundingRate") if row is not None else None,
        )
        if value is None:
            return STATUS_INVALID, None, None
        return STATUS_OK, value * 100.0, None   # fraction -> percent

    # ------------------------------------------------------------------
    # Period-aware funding fetch/reuse (Issue #341)
    # ------------------------------------------------------------------
    def funding_telemetry(
        self,
        *,
        symbols: Any = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """JSON-safe funding fetch telemetry (hit/miss, fetch reason, age,
        publication lag, unresolved obligations, calls/hour)."""
        stamp = _as_utc(now) if now is not None else _as_utc(self._clock())
        if stamp is None:
            raise ValueError("MUST_USE_UTC_CLOCK")
        scope = set(symbols) if symbols is not None else set(self._funding_state)
        unresolved: dict[str, list[int]] = {}
        interval_unknown: list[str] = []
        for symbol in sorted(scope):
            state = self._funding_state.get(symbol)
            if state is None:
                continue
            if state.unresolved_ms:
                unresolved[symbol] = sorted(state.unresolved_ms)
            if state.interval_s is None:
                interval_unknown.append(symbol)
        return self._funding_telemetry.as_dict(
            stamp,
            unresolved_by_symbol=unresolved,
            interval_unknown_symbols=interval_unknown,
        )

    def _funding_rate_for(
        self, symbol: str, now: datetime,
    ) -> tuple[str, float | None, BaseException | None]:
        """Resolve ONE symbol's funding rate for the period actually due.

        Dispatches to the PERIOD-AWARE fetcher when the injected client
        exposes the raw request layer (the real ``BybitClient``) and to the
        unchanged legacy helper for scripted doubles (whose
        ``get_funding_rate`` carries NO funding timestamp — a value without
        provenance has no provable period and is never claimed reusable).

        Returns ``(status, rate_percent | None, fetch_exc)`` where
        ``fetch_exc`` is not ``None`` exactly when a HISTORY request raised
        (the snapshot counts ``api_errors`` on it, even when a usable cached
        observation is served as ``DELAYED``/``STALE``).

        The tri-state contract is unchanged: a real row (genuine ``0.0``
        and negative rates included) is a value; absent/late history is
        UNKNOWN; malformed values are INVALID.  The one NEW rule (Issue
        #341): a confirmed rate is served ONLY for the funding instant
        actually due — the previous period's rate is NEVER substituted for
        a new one.
        """
        raw_get = getattr(self.client, "_public_get", None)
        if not callable(raw_get):
            # Scripted-double-only path: the production client is ALWAYS a
            # ``BybitClient`` (``production_runtime`` constructs it directly),
            # which exposes ``_public_get`` — so this dispatch is unreachable
            # in production by construction.  Loud if it ever is not.
            if not self._legacy_fallback_warned:
                self._legacy_fallback_warned = True
                logger.warning(
                    "me inverse short oos2 v2 market data: client has no "
                    "_public_get — legacy funding helper path (scripted "
                    "doubles only; production BybitClient always exposes the "
                    "raw request layer)",
                )
            return self._funding_rate_legacy(symbol, now)
        state = self._funding_state.setdefault(symbol, _FundingSymbolState())
        now_ms = int(now.timestamp() * 1000)
        if state.anchor_ms is not None and now_ms < state.anchor_ms:
            # The clock moved backwards relative to confirmed provenance:
            # never fresh, honestly reported (mirror of ``_age_ms``).
            return STATUS_INVALID, None, None

        self._reconcile_next_event(symbol, state, now)
        interval_s = self._funding_interval(symbol, state, now)
        made_call = False
        cold_exc: BaseException | None = None
        if state.anchor_ms is None:
            # COLD START: one probe learns the grid anchor (and the period
            # itself when instruments-info is unavailable).
            made_call, cold_exc = self._funding_cold_start(
                symbol, state, now, now_ms,
            )
            interval_s = (
                state.interval_s if state.interval_s is not None else interval_s
            )
        if interval_s is None or state.anchor_ms is None:
            # No PROVABLE funding period (or no history at all yet): fail
            # safe to the legacy polling cadence — coverage at the old call
            # cost, honestly flagged in telemetry, never a fabricated period.
            return self._funding_rate_degraded(
                symbol, state, now, now_ms,
                already_fetched=made_call, pending_exc=cold_exc,
            )

        # Bounded re-derivation: a fetch can advance the grid (publication,
        # catch-up, interval change), in which case the DUE instant is
        # re-derived before anything is served — never the old period's
        # rate for the new one.
        fetch_exc: BaseException | None = None
        outcome = "UNPUBLISHED"
        for _attempt in range(3):
            interval_ms = int(interval_s * 1000.0)
            expected_ms = (
                state.anchor_ms
                + ((now_ms - state.anchor_ms) // interval_ms) * interval_ms
            )
            key = (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, expected_ms)
            obs = self._funding_by_event.get(key)
            if obs is not None and not state.force_pair_fetch:
                age_ms = self._age_ms(obs.observed_at, now)
                if (
                    age_ms is not None
                    and age_ms <= self.config.funding_max_age_s * 1000.0
                ):
                    # PERIOD-AWARE REUSE of the confirmed rate: same
                    # exchange, category, symbol AND funding timestamp.  The
                    # age keeps running from ``observed_at`` — a cache hit
                    # never refreshes it — so the freshness gate stays
                    # honest.
                    if made_call:
                        self._funding_telemetry.misses += 1
                    else:
                        self._funding_telemetry.hits += 1
                    self._funding_telemetry.note_served(
                        symbol, age_ms, now_ms - expected_ms,
                    )
                    self._funding_cache[symbol] = (
                        obs.rate_percent, obs.observed_at,
                    )
                    self._probe_obligations(
                        symbol, state, now, now_ms, expected_ms,
                    )
                    status = (
                        STATUS_OK if obs.observed_at == now else STATUS_DELAYED
                    )
                    return status, obs.rate_percent, None
                reason = FETCH_TTL_REFRESH  # same period, observation aged
            elif obs is not None:
                # Forced grid re-verification: a proven adjacent pair is
                # fetched even though the cached value is fresh.
                reason = FETCH_TTL_REFRESH
            elif expected_ms > state.anchor_ms:
                missed = (expected_ms - state.anchor_ms) // interval_ms
                reason = FETCH_NEW_PERIOD if missed == 1 else FETCH_CATCH_UP
            else:
                # Defensive (entries are never evicted): anchor row missing.
                reason = FETCH_NEW_PERIOD

            # Every due-but-unconfirmed funding instant is an outstanding
            # obligation of EXACT history correspondence: it may only leave
            # the ledger through its own confirmed ``fundingRateTimestamp``
            # row.
            self._mark_due_obligations(state, expected_ms, interval_ms, now)
            self._funding_telemetry.misses += 1

            if not self._funding_retry_allowed(state, expected_ms, now):
                # Bounded retry gate closed: NO request this cycle (and the
                # previous period's rate is still never substituted).
                self._funding_telemetry.retry_gated += 1
                return self._funding_unconfirmed_status(
                    symbol, expected_ms, "RETRY_GATED", None,
                )

            outcome, fetch_exc = self._funding_fetch_period(
                symbol, state, now, now_ms, expected_ms, interval_ms, reason,
            )
            new_interval_s = (
                state.interval_s if state.interval_s is not None else interval_s
            )
            new_interval_ms = int(new_interval_s * 1000.0)
            new_expected_ms = (
                state.anchor_ms
                + ((now_ms - state.anchor_ms) // new_interval_ms) * new_interval_ms
            )
            if new_expected_ms != expected_ms or new_interval_ms != interval_ms:
                # The fetch moved the grid: re-derive the DUE instant once.
                interval_s = new_interval_s
                continue
            if outcome == "CONFIRMED":
                obs = self._funding_by_event.get(key)
                if obs is not None:
                    age_ms = self._age_ms(obs.observed_at, now)
                    self._funding_telemetry.note_served(
                        symbol, age_ms, now_ms - expected_ms,
                    )
                    self._funding_cache[symbol] = (
                        obs.rate_percent, obs.observed_at,
                    )
                    self._probe_obligations(
                        symbol, state, now, now_ms, expected_ms,
                    )
                    return STATUS_OK, obs.rate_percent, fetch_exc
            break
        # The DUE period has no confirmed row: honestly UNKNOWN (or the
        # frozen STALE verdict for an aged same-period observation).
        status, value, fetch_exc = self._funding_unconfirmed_status(
            symbol, expected_ms, outcome, fetch_exc,
        )
        self._probe_obligations(symbol, state, now, now_ms, expected_ms)
        return status, value, fetch_exc

    def _funding_unconfirmed_status(
        self,
        symbol: str,
        expected_ms: int,
        outcome: str,
        fetch_exc: BaseException | None,
    ) -> tuple[str, float | None, BaseException | None]:
        """Status mapping when the DUE period has no confirmed row.

        Frozen triage precedence preserved: a cached observation of THIS
        period that merely aged out is ``STALE`` (the age is the reason),
        a raised request is ``API_ERROR``, a malformed row is ``INVALID``
        and an unpublished period is ``MISSING``.  Nothing is ever served.
        """
        stale = self._funding_by_event.get(
            (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, expected_ms),
        )
        if stale is not None:
            return STATUS_STALE, None, fetch_exc
        if fetch_exc is not None or outcome == "API_ERROR":
            return STATUS_API_ERROR, None, fetch_exc
        if outcome == "INVALID_ROW":
            return STATUS_INVALID, None, None
        return STATUS_MISSING, None, None

    def _funding_retry_allowed(
        self, state: _FundingSymbolState, expected_ms: int, now: datetime,
    ) -> bool:
        """Bounded retry gate for ONE funding need (Issue #341).

        Attempts for the same funding instant are spaced at least
        ``funding_retry_interval_s`` apart and the FAST budget is
        ``funding_retry_max`` per round (a round resets when the instant is
        confirmed or a newer instant becomes due).  Fast attempts at an
        UNCONFIRMED instant additionally require the publication grace
        window (``funding_publication_grace_s``) to still be open — that is
        the bounded retry for a late publication.  Once the budget is spent
        or the grace closed, only the slow freshness cadence
        (``funding_max_age_s``) probes again: bounded calls, obligation
        never lost.
        """
        if state.pending_event_ms != expected_ms:
            state.pending_event_ms = expected_ms
            state.pending_attempts = 0
            state.pending_last_attempt_at = None
        if state.pending_last_attempt_at is not None:
            elapsed = (now - state.pending_last_attempt_at).total_seconds()
            if elapsed < 0:
                return False  # clock moved backwards: never hammer
            fast = state.pending_attempts < self.config.funding_retry_max
            if fast and expected_ms not in self._funding_by_event:
                fast = (
                    (now.timestamp() * 1000.0 - expected_ms)
                    <= self.config.funding_publication_grace_s * 1000.0
                )
            spacing = (
                self.config.funding_retry_interval_s
                if fast
                else self.config.funding_max_age_s
            )
            if elapsed < spacing:
                return False
        state.pending_last_attempt_at = now
        state.pending_attempts += 1
        return True

    def _funding_fetch_period(
        self,
        symbol: str,
        state: _FundingSymbolState,
        now: datetime,
        now_ms: int,
        expected_ms: int,
        interval_ms: int,
        reason: str,
    ) -> tuple[str, BaseException | None]:
        """Fetch the confirmed row(s) for the due funding instant(s).

        Query shape (the analyzed ``limit=1`` substitution, Issue #341):

        * a SINGLE due instant -> the exact-period query
          ``startTime=endTime=T`` — a targeted request for a specific
          period (``limit=1`` inside a one-row window), never the old
          "newest published row" probe;
        * SEVERAL missed instants -> one window request ``[anchor,
          expected]`` with ``limit=min(missed + 2, 200)`` whose returned
          rows are each matched to their own ``fundingRateTimestamp``;
        * a TTL refresh / forced grid re-verification -> the two NEWEST
          rows (``limit=2``): the current and the previous event, a
          PROVEN-ADJACENT pair — the grid is re-validated and the aged
          observation re-confirmed in the same request.

        Returns ``(outcome, fetch_exc)`` with outcome ``CONFIRMED`` /
        ``UNPUBLISHED`` / ``INVALID_ROW`` / ``API_ERROR``.
        """
        anchor = state.anchor_ms
        if reason == FETCH_TTL_REFRESH:
            start_ms = end_ms = None
            limit = 2
        elif anchor is None or expected_ms <= anchor:
            start_ms = end_ms = expected_ms
            limit = 1
        else:
            missed = (expected_ms - anchor) // interval_ms
            if missed <= 1:
                start_ms = end_ms = expected_ms
                limit = 1
            else:
                start_ms = anchor
                end_ms = expected_ms
                limit = min(missed + 2, FUNDING_HISTORY_MAX_LIMIT)
        self._funding_telemetry.fetch_reasons[reason] = (
            self._funding_telemetry.fetch_reasons.get(reason, 0) + 1
        )
        self._funding_telemetry.record_history_call(now)
        try:
            rows = self._fetch_funding_rows(
                symbol, start_ms=start_ms, end_ms=end_ms, limit=limit,
            )
        except Exception as exc:
            return "API_ERROR", exc
        if not isinstance(rows, list):
            return "INVALID_ROW", None
        confirmed, invalid = self._confirm_funding_rows(
            symbol, state, rows, now, now_ms,
        )
        if confirmed:
            state.pending_attempts = 0
        obs = self._funding_by_event.get(
            (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, expected_ms),
        )
        if obs is not None:
            return "CONFIRMED", None
        if confirmed == 0 and invalid > 0:
            return "INVALID_ROW", None
        return "UNPUBLISHED", None

    def _funding_cold_start(
        self,
        symbol: str,
        state: _FundingSymbolState,
        now: datetime,
        now_ms: int,
    ) -> tuple[bool, BaseException | None]:
        """ONE probe learns the funding grid anchor (Issue #341 cold start).

        Always the two NEWEST history rows (``limit=2``): the current and
        the previous event are a PROVEN-ADJACENT pair by API ordering, so
        their spacing PROVES the per-instrument period and validates the
        grid without assuming anything (this is the analyzed ``limit=1``
        substitution for grid discovery; every row is still matched by its
        exact timestamp).  The probe never serves a rate by itself: the
        caller re-derives the DUE instant from the anchor and continues, so
        a restart can never smuggle the previous period's rate into a new
        one either.  Returns ``(request attempted, exception or None)``.
        """
        self._funding_telemetry.fetch_reasons[FETCH_COLD_START] = (
            self._funding_telemetry.fetch_reasons.get(FETCH_COLD_START, 0) + 1
        )
        self._funding_telemetry.record_history_call(now)
        try:
            rows = self._fetch_funding_rows(symbol, limit=2)
        except Exception as exc:
            # Honest degradation below (the caller falls back to the legacy
            # cadence); the obligation is preserved either way.
            self._funding_telemetry.cold_start_failures += 1
            return True, exc
        if isinstance(rows, list) and rows:
            confirmed, _invalid = self._confirm_funding_rows(
                symbol, state, rows, now, now_ms,
            )
            if confirmed and state.anchor_ms is not None:
                obs = self._funding_by_event.get(
                    (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, state.anchor_ms),
                )
                if obs is not None:
                    self._funding_cache[symbol] = (obs.rate_percent, now)
        return True, None

    def _funding_rate_degraded(
        self,
        symbol: str,
        state: _FundingSymbolState,
        now: datetime,
        now_ms: int,
        *,
        already_fetched: bool = False,
        pending_exc: BaseException | None = None,
    ) -> tuple[str, float | None, BaseException | None]:
        """Legacy-cadence fallback: NO provable funding period for a symbol.

        Without a provable period the anti-substitution rule cannot even be
        evaluated (there is no period to attribute a rate to), so the
        provider keeps the LEGACY behaviour exactly — one ``limit=1`` poll
        per cycle with the legacy freshness/cache semantics — while still
        recording the provenance of every confirmed row.  Coverage is never
        traded away for call reduction; the condition is visible in
        telemetry (``interval_unknown_symbols``).

        ``already_fetched`` (a cold-start probe already ran THIS cycle) is
        fail-closed against double-fetching: its outcome feeds the cache
        triage instead of a second request.
        """
        fetch_failed = False
        invalid_response = False
        refreshed = False
        fetch_exc: BaseException | None = None
        self._funding_telemetry.misses += 1
        if already_fetched:
            fetch_exc = pending_exc
            fetch_failed = pending_exc is not None
            cached = self._funding_cache.get(symbol)
            refreshed = bool(cached) and cached[1] == now
        else:
            self._funding_telemetry.fetch_reasons[FETCH_DEGRADED_POLL] = (
                self._funding_telemetry.fetch_reasons.get(FETCH_DEGRADED_POLL, 0)
                + 1
            )
            self._funding_telemetry.record_history_call(now)
            try:
                rows = self._fetch_funding_rows(symbol, limit=1)
            except Exception as exc:
                fetch_failed = True
                fetch_exc = exc
                rows = []
            if rows:
                confirmed, invalid = self._confirm_funding_rows(
                    symbol, state, rows, now, now_ms,
                )
                if confirmed:
                    refreshed = True
                    obs = self._funding_by_event.get(
                        (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, state.anchor_ms),
                    )
                    if obs is not None:
                        self._funding_cache[symbol] = (obs.rate_percent, now)
                elif invalid:
                    invalid_response = True
        status, value, _age = self._cache_status(
            self._funding_cache.get(symbol), now,
            self.config.funding_max_age_s,
            fetch_failed=fetch_failed,
            refreshed=refreshed,
            invalid_response=invalid_response,
        )
        return status, value, fetch_exc

    def _funding_rate_legacy(
        self, symbol: str, now: datetime,
    ) -> tuple[str, float | None, BaseException | None]:
        """Scripted-double path (no raw request layer): unchanged legacy
        behaviour.  ``get_funding_rate`` carries no funding timestamp, so
        there is no provable period and no period-aware claim is made —
        exactly the pre-#341 semantics (regression suites unchanged)."""
        fetch_failed = False
        invalid_response = False
        refreshed = False
        self._funding_telemetry.misses += 1
        self._funding_telemetry.fetch_reasons[FETCH_LEGACY_HELPER] = (
            self._funding_telemetry.fetch_reasons.get(FETCH_LEGACY_HELPER, 0) + 1
        )
        self._funding_telemetry.history_calls += 1
        fetched, fetched_value, fetch_exc = self._fetch_funding_rate(symbol)
        if fetched == STATUS_API_ERROR:
            fetch_failed = True
        elif fetched == STATUS_INVALID:
            invalid_response = True
        elif fetched == STATUS_MISSING:
            pass  # empty history: no observation — the cache may serve
        else:  # STATUS_OK — a real row, 0.0 included
            refreshed = True
            self._funding_cache[symbol] = (fetched_value, now)
        status, value, _age = self._cache_status(
            self._funding_cache.get(symbol), now,
            self.config.funding_max_age_s,
            fetch_failed=fetch_failed,
            refreshed=refreshed,
            invalid_response=invalid_response,
        )
        return status, value, fetch_exc

    def _funding_interval(
        self,
        symbol: str,
        state: _FundingSymbolState,
        now: datetime,
        *,
        force: bool = False,
    ) -> float | None:
        """Resolve the PER-INSTRUMENT funding period in SECONDS (never assumed).

        Order: a still-trusted value; then instruments-info
        (``fundingInterval`` in MINUTES — the authoritative per-instrument
        period, re-checked at ``funding_instrument_ttl_s``, or after
        ``funding_max_age_s`` while still unknown); then the value previously
        inferred from proven-adjacent history rows.  ``None`` means "no
        provable period" and degrades the symbol honestly.
        """
        if state.interval_checked_at is not None:
            # The trust window doubles as the retry budget for failures:
            # ``funding_instrument_ttl_s`` while a value is known,
            # ``funding_max_age_s`` while it is not (bounded probes, never
            # one instruments-info call per cycle).
            age = (now - state.interval_checked_at).total_seconds()
            ttl = (
                self.config.funding_instrument_ttl_s
                if state.interval_s is not None
                else self.config.funding_max_age_s
            )
            if not force and 0 <= age < ttl:
                return state.interval_s
        raw_get = getattr(self.client, "_public_get", None)
        if not callable(raw_get):
            return state.interval_s
        self._funding_telemetry.instrument_calls += 1
        interval_s: float | None = None
        try:
            payload = raw_get(
                FUNDING_INSTRUMENTS_PATH,
                category=FUNDING_CATEGORY, symbol=symbol,
            )
            rows = (
                payload.get("result", {}).get("list")
                if isinstance(payload, dict) else None
            )
            row = (
                rows[0]
                if isinstance(rows, list) and rows and isinstance(rows[0], dict)
                else None
            )
            minutes = row.get("fundingInterval") if row is not None else None
            if isinstance(minutes, bool):
                raise ValueError("fundingInterval invalid")
            minutes = int(minutes)     # bool-free int/str accepted
            if minutes <= 0:
                raise ValueError("fundingInterval not positive")
            interval_s = float(minutes * 60)
        except Exception:
            # Unavailable/unparseable: NEVER guess the period.  Remember the
            # attempt (slow retry while still unknown) and fall through to
            # the history-inferred value.
            self._funding_telemetry.instrument_errors += 1
            state.interval_checked_at = now
            logger.debug(
                "me inverse short oos2 v2 market data: funding period for %s "
                "not discoverable from instruments-info (per-instrument "
                "period stays %s; legacy cadence if unprovable)",
                symbol, state.interval_source,
            )
            return state.interval_s
        if state.interval_s is not None and state.interval_s != interval_s:
            self._funding_telemetry.interval_changes += 1
            logger.warning(
                "me inverse short oos2 v2 market data: funding interval CHANGED "
                "for %s: %.0fs -> %.0fs (instruments-info; grid re-anchored)",
                symbol, state.interval_s, interval_s,
            )
        state.interval_s = interval_s
        state.interval_source = "instruments-info"
        state.interval_checked_at = now
        return interval_s

    def _track_next_funding(self, symbol: str, row: Any) -> None:
        """Capture ``nextFundingTime`` from an ALREADY-fetched ticker row.

        Zero extra requests: the per-cycle ticker payload carries the
        exchange's own next funding instant, which lets the provider
        RECONCILE its event grid every cycle — an interval change is
        detected within one cycle wherever the field is present, instead of
        at the next freshness refresh.
        """
        if not isinstance(row, dict):
            return
        raw = row.get("nextFundingTime")
        try:
            if isinstance(raw, bool) or str(raw).strip() != str(int(raw)):
                return
            ts = int(raw)
        except (TypeError, ValueError, OverflowError):
            return
        if ts > 0:
            self._funding_next_ms[symbol] = ts

    def _reconcile_next_event(
        self, symbol: str, state: _FundingSymbolState, now: datetime,
    ) -> None:
        """Fail-closed grid check against the exchange's ``nextFundingTime``.

        A next funding instant OFF the known grid proves the per-instrument
        period changed (a genuine multiple of it proves only elapsed
        periods and is never "explained away").  The authoritative value is
        re-resolved immediately and, while the authority is unavailable, the
        next resolve is forced to RE-VERIFY the grid from a proven adjacent
        history pair instead of blindly reusing the cached rate.
        """
        next_ms = self._funding_next_ms.get(symbol)
        if (
            next_ms is None
            or state.anchor_ms is None
            or state.interval_s is None
        ):
            return
        interval_ms = int(state.interval_s * 1000.0)
        delta = next_ms - state.anchor_ms
        if delta <= 0 or delta % interval_ms == 0:
            return  # consistent grid (a pending event shows as +k periods)
        resolved = self._funding_interval(symbol, state, now, force=True)
        if resolved is None or (next_ms - state.anchor_ms) % int(resolved * 1000.0):
            state.force_pair_fetch = True

    def _fetch_funding_rows(
        self,
        symbol: str,
        *,
        start_ms: int | None = None,
        end_ms: int | None = None,
        limit: int = 1,
    ) -> list[Any]:
        """One budgeted/limited funding-history request (raw client layer)."""
        raw_get = self.client._public_get   # AttributeError-free by dispatch
        params: dict[str, Any] = {
            "category": FUNDING_CATEGORY, "symbol": symbol, "limit": limit,
        }
        if start_ms is not None:
            params["startTime"] = start_ms
        if end_ms is not None:
            params["endTime"] = end_ms
        payload = raw_get(FUNDING_HISTORY_PATH, **params)
        rows = payload["result"]["list"]
        return list(rows) if isinstance(rows, list) else []

    @staticmethod
    def _parse_funding_row(
        row: Any, now_ms: int,
    ) -> tuple[int, float] | None:
        """Validate one history row -> ``(funding_ts_ms, rate_percent)``.

        Rejects (``None`` — never a guess): non-dict rows, boolean or
        non-numeric rates, non-finite rates, boolean / non-integral /
        negative timestamps and FUTURE timestamps (fail-closed on future
        observations).  A genuine ``0.0`` and negative rates are valid
        observed values.  The API fraction is converted to PERCENT exactly
        once, here.
        """
        if not isinstance(row, dict):
            return None
        raw_rate = row.get("fundingRate")
        if isinstance(raw_rate, bool):
            return None
        try:
            fraction = float(raw_rate)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(fraction):
            return None
        raw_ts = row.get("fundingRateTimestamp")
        try:
            if isinstance(raw_ts, bool) or str(raw_ts).strip() != str(int(raw_ts)):
                raise ValueError("nonintegral timestamp")
            ts = int(raw_ts)
            if ts < 0:
                raise ValueError("negative timestamp")
        except (TypeError, ValueError, OverflowError):
            return None
        if ts > now_ms + 60_000:
            # Future-dated provenance: no provable period identity.
            return None
        return ts, fraction * 100.0

    def _confirm_funding_rows(
        self,
        symbol: str,
        state: _FundingSymbolState,
        rows: list[Any],
        now: datetime,
        now_ms: int,
    ) -> tuple[int, int]:
        """Validate + cache every returned row under its exact provenance.

        Each row keeps its own ``(exchange, category, symbol,
        funding timestamp)`` key; ``observed_at`` is stamped at THIS
        confirmation (re-observations of the same instant refresh the
        observation age — a real fetch, unlike a cache hit).  Confirmed
        instants leave the unresolved ledger through their OWN timestamp
        only, and consecutive rows of one response — adjacent events by API
        ordering — drive the grid bookkeeping (period inference / interval
        change).  Returns ``(confirmed, invalid)`` counts.
        """
        parsed: list[tuple[int, float]] = []
        invalid = 0
        for row in rows:
            item = self._parse_funding_row(row, now_ms)
            if item is None:
                invalid += 1
                self._funding_telemetry.invalid_rows += 1
                continue
            parsed.append(item)
        parsed.sort(key=lambda item: item[0])
        confirmed = 0
        for index, (ts, rate_percent) in enumerate(parsed):
            key = (FUNDING_EXCHANGE, FUNDING_CATEGORY, symbol, ts)
            first_observation = key not in self._funding_by_event
            self._funding_by_event[key] = FundingRateObservation(
                rate_percent=rate_percent,
                funding_ts_ms=ts,
                observed_at=now,
            )
            state.unresolved_ms.pop(ts, None)
            confirmed += 1
            if first_observation:
                self._funding_telemetry.record_confirmation(
                    max(0, now_ms - ts),
                )
            if index > 0:
                self._advance_grid(symbol, state, now, parsed[index - 1][0], ts)
            if state.anchor_ms is None or ts > state.anchor_ms:
                state.anchor_ms = ts
        if len(parsed) >= 2:
            # A proven adjacent pair was actually analyzed: the grid is
            # re-verified (or re-adopted) — drop the forced-verification
            # flag.  A failed request never reaches this point, so the flag
            # stays armed until verification actually happens.
            state.force_pair_fetch = False
        return confirmed, invalid

    def _advance_grid(
        self,
        symbol: str,
        state: _FundingSymbolState,
        now: datetime,
        ts1: int,
        ts2: int,
    ) -> None:
        """Grid bookkeeping for two PROVEN-ADJACENT history rows.

        Adjacent history events are exactly one funding period apart, so a
        pair whose spacing is not a multiple of the known period PROVES a
        period change; a multiple stays ambiguous with missed events and is
        never "explained away" (the authoritative instruments-info value is
        re-checked first in both cases).
        """
        delta = ts2 - ts1
        if delta <= 0:
            return
        interval_ms = (
            int(state.interval_s * 1000.0) if state.interval_s else None
        )
        if interval_ms is None:
            # Proven-adjacent spacing == the per-instrument period.
            state.interval_s = delta / 1000.0
            state.interval_source = "history"
            state.interval_checked_at = now
            return
        if delta % interval_ms == 0:
            if delta > interval_ms:
                # Looks like missed events between two adjacent rows — only
                # possible if the period itself changed to a multiple of the
                # old one.  Re-validate the authoritative value (bounded).
                self._funding_interval(symbol, state, now, force=True)
            return
        # Off-grid spacing between provably adjacent events.
        resolved = self._funding_interval(symbol, state, now, force=True)
        resolved_ms = int(resolved * 1000.0) if resolved else None
        if resolved_ms is not None and delta % resolved_ms == 0:
            return  # the authority already re-anchored the grid
        # The authority is unavailable and the spacing is not a multiple of
        # the old period: the observed spacing IS the new period.
        state.interval_s = delta / 1000.0
        state.interval_source = "history"
        state.interval_checked_at = now
        self._funding_telemetry.interval_changes += 1
        logger.warning(
            "me inverse short oos2 v2 market data: funding interval change "
            "adopted from proven-adjacent history rows for %s: spacing=%.0fs "
            "(instruments-info unavailable)",
            symbol, delta / 1000.0,
        )

    def _mark_due_obligations(
        self,
        state: _FundingSymbolState,
        expected_ms: int,
        interval_ms: int,
        now: datetime,
    ) -> None:
        """Ledger of due-but-unconfirmed funding instants (exact history
        correspondence per obligation).  Entries leave ONLY through their
        own confirmed row; until then every snapshot reports them."""
        if state.anchor_ms is None or interval_ms <= 0:
            return
        ts = state.anchor_ms + interval_ms
        while ts <= expected_ms:
            if ts not in self._funding_by_event:
                state.unresolved_ms.setdefault(ts, now)
            ts += interval_ms

    def _probe_obligations(
        self,
        symbol: str,
        state: _FundingSymbolState,
        now: datetime,
        now_ms: int,
        expected_ms: int,
    ) -> None:
        """Slow targeted probes for still-unmatched older instants.

        Bounded: at most one probe per ``funding_max_age_s`` per symbol,
        each a window request over the unresolved range (rows matched to
        their exact timestamps).  This completes the exact history
        correspondence after a catch-up gap without ever spamming the API
        and without ever substituting a neighbouring period's rate.
        """
        older = sorted(ts for ts in state.unresolved_ms if ts < expected_ms)
        if not older:
            return
        if state.probe_last_at is not None:
            elapsed = (now - state.probe_last_at).total_seconds()
            if 0 <= elapsed < self.config.funding_max_age_s:
                return
            if elapsed < 0:
                return
        state.probe_last_at = now
        self._funding_telemetry.fetch_reasons[FETCH_OBLIGATION_PROBE] = (
            self._funding_telemetry.fetch_reasons.get(FETCH_OBLIGATION_PROBE, 0)
            + 1
        )
        self._funding_telemetry.record_history_call(now)
        try:
            rows = self._fetch_funding_rows(
                symbol,
                start_ms=older[0],
                end_ms=expected_ms,
                limit=min(len(older) + 2, FUNDING_HISTORY_MAX_LIMIT),
            )
        except Exception:
            return  # the ledger keeps the obligation; probes stay slow
        if isinstance(rows, list) and rows:
            self._confirm_funding_rows(symbol, state, rows, now, now_ms)
