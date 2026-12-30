"""Issue #373 — shared market-data provider layer (REUSE_WITH_ADAPTER, 08 §3).

Research / paper / prospective only.  **There is NO network code in this
module and none may be added**: exchange access lives behind the abstract
:class:`MarketDataProvider` interface (``fetch_candles`` /
``fetch_funding_rate`` / ``fetch_instrument_meta``) and is deliberately left
unimplemented — tests inject fakes, production wiring is out of scope for the
research contour.

Normative sources
-----------------
* ``08_market_data_and_api_budget.md`` §3 (shared MDV1 provider, cache-key
  format, request dedup / single-flight, TTLs), §3.1 (shared token-bucket rate
  limiter G=8 rps / burst 12, retry budget ``HARD_MAX_ATTEMPTS = 3``), §4 (one
  shared request stream for A/B/C/D — never 4 independent streams), §5
  (backpressure: fail-closed, bounded queues, never unbounded memory).
* ``07_runtime_state_machine.md`` §8 (cycle deadlines).
* ``18_testing_and_acceptance_plan.md`` §4 F-03/F-04/F-08 (stale price, future
  observation, retry budget) and §4a G-13/G-15.

Properties implemented here
---------------------------
* one :class:`SharedMarketDataProvider` instance shared across variants A/B/C/D;
* request deduplication (single-flight per cache key);
* bounded LRU cache with eviction accounting;
* bounded request queue — full queue ⇒ :class:`MarketDataBackpressureError`,
  mapped downstream to ``REJECTED_INCOMPLETE_MARKET_DATA`` (fail-closed);
* retry budget with exponential backoff + seeded jitter (deterministic tests);
* cycle deadlines (a drain past its deadline fails closed);
* freshness validation — a stale observation is MARKED stale and never
  presented as fresh; observations strictly in the future are rejected;
* shared immutable observations (frozen dataclasses);
* one global token-bucket rate limiter with an injectable clock (H2-style
  process-wide reuse).
"""
from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Mapping, Optional, Sequence, Tuple

from .execution import Candle
from .protocol import FUNDING_INTERVAL_MINUTES, require_approved

# ---------------------------------------------------------------------------
# Module-local constants (listed in the delivery report)
# ---------------------------------------------------------------------------

#: Shared cache-key namespace (08 §3.2 ``contract.py:111`` convention).
CACHE_KEY_NAMESPACE = "MDV1"

#: Retry budget — 08 §3.1 ``HARD_MAX_ATTEMPTS = 3``.
HARD_MAX_ATTEMPTS = 3

#: Exponential backoff base/cap and jitter seed band (module-local; the
#: production retry-governance module is a sibling concern, this is the
#: research-contour policy).
DEFAULT_BACKOFF_BASE_S = 0.5
DEFAULT_BACKOFF_CAP_S = 8.0
DEFAULT_JITTER_S = 0.25

#: Bounded structures (module-local defaults, 08 §5 backpressure).
DEFAULT_CACHE_MAX_ENTRIES = 4096  # mdv1 retention 4096 entries
DEFAULT_QUEUE_MAX_PENDING = 256

#: Shared rate limiter parameters — ``limiter_contract.v1.json`` (08 §3.1).
DEFAULT_RATE_RPS = 8.0
DEFAULT_RATE_BURST = 12.0

#: Observation freshness budgets (module-local; mdv1 TTLs — tickers 8 s,
#: funding 3600 s).  The protocol-level runtime freshness threshold
#: ``TBD_FRESHNESS_S`` is an UNAPPROVED parameter: use
#: :func:`require_runtime_freshness` which raises instead of substituting a
#: default.
DEFAULT_FRESHNESS_S: Mapping[str, float] = {
    "CANDLES": 60.0,
    "TICKER": 8.0,
    "FUNDING": 3600.0,
    "META": 86_400.0,
}


def require_runtime_freshness() -> float:
    """Return the owner-ratified runtime freshness threshold.

    ``TBD_FRESHNESS_S`` is unapproved (Q-14): this raises
    :class:`protocol.UnapprovedParameterError` instead of inventing a default.
    """
    return float(require_approved("TBD_FRESHNESS_S"))


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class NetworkAccessForbiddenError(RuntimeError):
    """Any real network call in this contour is forbidden."""


class RetryableMarketDataError(RuntimeError):
    """Provider-level error eligible for the bounded retry budget."""


class RetryBudgetExhausted(RuntimeError):
    """``HARD_MAX_ATTEMPTS`` reached without a successful fetch."""


class MarketDataBackpressureError(RuntimeError):
    """Bounded request queue is full — fail-closed downstream."""


class FutureObservationError(RuntimeError):
    """Observation claimed to be observed after ``as_of`` (F-04)."""


class CycleDeadlineExceeded(RuntimeError):
    """The cycle deadline expired before the market-data work completed."""


class UnverifiedIntervalError(RuntimeError):
    """Data for an unverified interval would be fabricated — never allowed."""


# ---------------------------------------------------------------------------
# Immutable observations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstrumentMeta:
    """Immutable instrument metadata snapshot (08 §3.3)."""

    symbol: str
    instrument_class: str
    funding_interval_minutes: int
    status: str = "Trading"
    launch_time_ms: int = 0

    def __post_init__(self) -> None:
        if self.instrument_class in FUNDING_INTERVAL_MINUTES:
            expected = FUNDING_INTERVAL_MINUTES[self.instrument_class]
            if self.funding_interval_minutes != expected:
                raise ValueError(
                    f"funding_interval_minutes {self.funding_interval_minutes} "
                    f"!= protocol {expected} for {self.instrument_class}"
                )


@dataclass(frozen=True)
class MarketObservation:
    """Shared immutable observation delivered to all variants."""

    key: str
    kind: str
    candles: Tuple[Candle, ...] = ()
    funding_rate: Optional[float] = None
    meta: Optional[InstrumentMeta] = None
    observed_at_ms: int = 0
    stale: bool = False

    @property
    def is_fresh(self) -> bool:
        """A stale observation is never presented as fresh (F-03)."""
        return not self.stale


@dataclass(frozen=True)
class MarketDataRequest:
    """One unit of market-data work (cache key = 08 §3.2 format)."""

    kind: str  # CANDLES | FUNDING | TICKER | META
    symbol: str
    requester: str  # variant id or component name
    start_ms: int = 0
    end_ms: int = 0
    timestamp_ms: int = 0
    exchange: str = "bybit"
    category: str = "linear"
    interval: str = "1"

    @property
    def key(self) -> str:
        window_kind = "range" if self.kind == "CANDLES" else self.kind.lower()
        window_spec = (
            f"{self.start_ms}-{self.end_ms}"
            if self.kind == "CANDLES"
            else f"{self.timestamp_ms}"
        )
        return "|".join(
            [
                CACHE_KEY_NAMESPACE,
                self.exchange,
                self.category,
                self.symbol,
                self.interval,
                window_kind,
                window_spec,
            ]
        )


# ---------------------------------------------------------------------------
# Bounded structures
# ---------------------------------------------------------------------------


class BoundedLRUCache:
    """LRU cache with a hard maximum size (bounded memory, 08 §5)."""

    def __init__(self, max_entries: int = DEFAULT_CACHE_MAX_ENTRIES) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive")
        self.max_entries = max_entries
        self._data: "OrderedDict[str, MarketObservation]" = OrderedDict()
        self.evictions = 0
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Optional[MarketObservation]:
        if key in self._data:
            self._data.move_to_end(key)
            self.hits += 1
            return self._data[key]
        self.misses += 1
        return None

    def put(self, key: str, observation: MarketObservation) -> None:
        self._data[key] = observation
        self._data.move_to_end(key)
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)
            self.evictions += 1

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: str) -> bool:
        return key in self._data


class BoundedRequestQueue:
    """Bounded FIFO of pending requests; full ⇒ fail-closed error."""

    def __init__(self, max_pending: int = DEFAULT_QUEUE_MAX_PENDING) -> None:
        if max_pending <= 0:
            raise ValueError("max_pending must be positive")
        self.max_pending = max_pending
        self._items: Deque["PendingRequest"] = deque()
        self.rejected_full = 0

    def push(self, item: "PendingRequest") -> None:
        if len(self._items) >= self.max_pending:
            self.rejected_full += 1
            raise MarketDataBackpressureError(
                "market-data request queue is full — REJECTED_INCOMPLETE_MARKET_DATA "
                "(bounded queue; never unbounded memory)"
            )
        self._items.append(item)

    def pop_all(self) -> List["PendingRequest"]:
        items = list(self._items)
        self._items.clear()
        return items

    def __len__(self) -> int:
        return len(self._items)


# ---------------------------------------------------------------------------
# Global rate limiter (token bucket; 08 §3.1 / limiter_contract.v1.json)
# ---------------------------------------------------------------------------


class TokenBucketRateLimiter:
    """Token bucket with injectable clock/sleep (deterministic tests)."""

    def __init__(
        self,
        rate_rps: float = DEFAULT_RATE_RPS,
        burst: float = DEFAULT_RATE_BURST,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_rps <= 0 or burst <= 0:
            raise ValueError("rate_rps and burst must be positive")
        self.rate_rps = rate_rps
        self.burst = burst
        self._clock = clock
        self._sleep = sleep
        self._tokens = burst
        self._last_refill = clock()
        self.total_wait_s = 0.0
        self.acquisitions = 0

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._last_refill)
        self._tokens = min(self.burst, self._tokens + elapsed * self.rate_rps)
        self._last_refill = now

    def acquire(self, tokens: float = 1.0) -> float:
        """Block (via injected sleep) until ``tokens`` are available.

        Returns the total seconds waited.
        """
        self.acquisitions += 1
        waited = 0.0
        self._refill()
        if self._tokens < tokens:
            deficit = tokens - self._tokens
            wait_s = deficit / self.rate_rps
            self._sleep(wait_s)
            waited += wait_s
            self._refill()
        self._tokens -= tokens
        self.total_wait_s += waited
        return waited


_GLOBAL_RATE_LIMITER: Optional[TokenBucketRateLimiter] = None


def global_rate_limiter(
    *, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep
) -> TokenBucketRateLimiter:
    """One process-wide token bucket shared by every consumer (H2 reuse)."""
    global _GLOBAL_RATE_LIMITER
    if _GLOBAL_RATE_LIMITER is None:
        _GLOBAL_RATE_LIMITER = TokenBucketRateLimiter(clock=clock, sleep=sleep)
    return _GLOBAL_RATE_LIMITER


# ---------------------------------------------------------------------------
# Provider interface — NETWORK ACCESS IS DELIBERATELY UNIMPLEMENTED
# ---------------------------------------------------------------------------


class MarketDataProvider(ABC):
    """Exchange-facing provider interface.  Implementations live OUTSIDE the
    research contour; this module never performs network I/O."""

    @abstractmethod
    def fetch_candles(
        self, symbol: str, start_ms: int, end_ms: int
    ) -> Sequence[Candle]:
        """Fetch closed 1-minute candles for [start_ms, end_ms)."""

    @abstractmethod
    def fetch_funding_rate(self, symbol: str, funding_timestamp_ms: int) -> Optional[float]:
        """Fetch the historical funding rate of ONE funding period.

        ``None`` means UNKNOWN — never substitute 0 or a previous rate
        (08 §3.3 / R3).
        """

    @abstractmethod
    def fetch_instrument_meta(self, symbol: str) -> InstrumentMeta:
        """Fetch instrument metadata (class, fundingInterval, status)."""


class NoNetworkProvider(MarketDataProvider):
    """Fail-closed provider proving no network path exists in this contour."""

    def fetch_candles(self, symbol: str, start_ms: int, end_ms: int):
        raise NetworkAccessForbiddenError("no network access in the research contour")

    def fetch_funding_rate(self, symbol: str, funding_timestamp_ms: int):
        raise NetworkAccessForbiddenError("no network access in the research contour")

    def fetch_instrument_meta(self, symbol: str):
        raise NetworkAccessForbiddenError("no network access in the research contour")


# ---------------------------------------------------------------------------
# Retry policy + cycle deadline
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = HARD_MAX_ATTEMPTS
    backoff_base_s: float = DEFAULT_BACKOFF_BASE_S
    backoff_cap_s: float = DEFAULT_BACKOFF_CAP_S
    jitter_s: float = DEFAULT_JITTER_S

    def __post_init__(self) -> None:
        if not 1 <= self.max_attempts <= HARD_MAX_ATTEMPTS:
            raise ValueError(f"max_attempts must be in [1, {HARD_MAX_ATTEMPTS}]")

    def backoff_s(self, attempt: int, rng: random.Random) -> float:
        """Exponential backoff with seeded jitter (deterministic tests)."""
        raw = self.backoff_base_s * (2 ** max(0, attempt - 1))
        return min(self.backoff_cap_s, raw) + self.jitter_s * rng.random()


@dataclass
class CycleDeadline:
    """Cycle deadline of one runtime cycle (07 §8, 08 §5 cycle latency)."""

    clock: Callable[[], float]
    budget_s: float
    started_at: float = field(default_factory=float)

    def __post_init__(self) -> None:
        if self.started_at == 0.0:
            self.started_at = self.clock()

    @property
    def elapsed_s(self) -> float:
        return self.clock() - self.started_at

    @property
    def expired(self) -> bool:
        return self.elapsed_s > self.budget_s

    def check(self) -> None:
        if self.expired:
            raise CycleDeadlineExceeded(
                f"cycle deadline exceeded after {self.elapsed_s:.3f}s "
                f"(budget {self.budget_s}s)"
            )


# ---------------------------------------------------------------------------
# Shared provider (single instance across A/B/C/D)
# ---------------------------------------------------------------------------


class PendingRequest:
    """One in-flight request with its (deduplicated) waiters."""

    def __init__(self, request: MarketDataRequest) -> None:
        self.request = request
        self.waiters: List[str] = [request.requester]
        self.observation: Optional[MarketObservation] = None
        self.error: Optional[BaseException] = None

    @property
    def key(self) -> str:
        return self.request.key

    def result(self) -> MarketObservation:
        if self.error is not None:
            raise self.error
        if self.observation is None:
            raise RuntimeError("request not fulfilled")
        return self.observation


@dataclass
class ProviderStats:
    submitted: int = 0
    dedup_joins: int = 0
    backend_calls: int = 0
    retries: int = 0
    cache_hits: int = 0
    evictions: int = 0
    stale_marked: int = 0
    future_rejected: int = 0
    backpressure_rejected: int = 0
    rate_limit_waits: int = 0


class SharedMarketDataProvider:
    """Shared, deduplicated, bounded, retry-budgeted market-data facade.

    One instance serves variants A/B/C/D: identical windows produce exactly
    ONE backend fetch (request dedup), observations are immutable and shared,
    memory is bounded (LRU + bounded queue) and every fetch goes through the
    single global rate limiter.
    """

    def __init__(
        self,
        backend: MarketDataProvider,
        *,
        clock_ms: Callable[[], int],
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        rate_limiter: Optional[TokenBucketRateLimiter] = None,
        retry_policy: RetryPolicy = RetryPolicy(),
        max_cache_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        max_pending: int = DEFAULT_QUEUE_MAX_PENDING,
        freshness_s: Optional[Mapping[str, float]] = None,
        rng_seed: int = 0,
    ) -> None:
        self.backend = backend
        self._clock_ms = clock_ms
        self._monotonic = monotonic
        self._sleep = sleep
        self.rate_limiter = rate_limiter or global_rate_limiter(
            clock=monotonic, sleep=sleep
        )
        self.retry_policy = retry_policy
        self.cache = BoundedLRUCache(max_cache_entries)
        self.queue = BoundedRequestQueue(max_pending)
        self.freshness_s = dict(DEFAULT_FRESHNESS_S if freshness_s is None else freshness_s)
        self._rng = random.Random(rng_seed)
        self._inflight: Dict[str, PendingRequest] = {}
        self.stats = ProviderStats()

    # -- submission (bounded queue + dedup) --------------------------------

    def submit(self, request: MarketDataRequest) -> PendingRequest:
        """Queue one request; identical keys join the in-flight request."""
        self.stats.submitted += 1
        existing = self._inflight.get(request.key)
        if existing is not None:
            existing.waiters.append(request.requester)
            self.stats.dedup_joins += 1
            return existing
        cached = self.cache.get(request.key)
        if cached is not None:
            self.stats.cache_hits += 1
            pending = PendingRequest(request)
            pending.observation = cached
            return pending
        pending = PendingRequest(request)
        try:
            self.queue.push(pending)
        except MarketDataBackpressureError:
            self.stats.backpressure_rejected += 1
            raise
        self._inflight[request.key] = pending
        return pending

    # -- drain (retry budget, rate limit, freshness, deadlines) ------------

    def drain(self, *, deadline: Optional[CycleDeadline] = None) -> List[PendingRequest]:
        """Execute all queued requests once (unique keys only)."""
        completed: List[PendingRequest] = []
        for pending in self.queue.pop_all():
            if pending.key not in self._inflight:
                continue  # already fulfilled via dedup
            if deadline is not None:
                deadline.check()
            try:
                observation = self._fetch_with_budget(pending.request)
            except BaseException as exc:  # noqa: BLE001 - delivered to waiters
                pending.error = exc
            else:
                pending.observation = observation
            finally:
                self._inflight.pop(pending.key, None)
            completed.append(pending)
        return completed

    def _fetch_with_budget(self, request: MarketDataRequest) -> MarketObservation:
        attempts = 0
        while True:
            attempts += 1
            self.rate_limiter.acquire()
            if self.rate_limiter.total_wait_s > 0:
                self.stats.rate_limit_waits += 1
            try:
                payload = self._backend_call(request)
            except RetryableMarketDataError:
                if attempts >= self.retry_policy.max_attempts:
                    raise RetryBudgetExhausted(
                        f"retry budget exhausted for {request.key} "
                        f"after {attempts} attempts (HARD_MAX_ATTEMPTS="
                        f"{HARD_MAX_ATTEMPTS})"
                    )
                self.stats.retries += 1
                backoff = self.retry_policy.backoff_s(attempts, self._rng)
                self._sleep(backoff)
                continue
            observation = self._build_observation(request, payload)
            self.cache.put(request.key, observation)
            return observation

    def _backend_call(self, request: MarketDataRequest):
        self.stats.backend_calls += 1
        if request.kind == "CANDLES":
            return tuple(self.backend.fetch_candles(request.symbol, request.start_ms, request.end_ms))
        if request.kind == "FUNDING":
            return self.backend.fetch_funding_rate(request.symbol, request.timestamp_ms)
        if request.kind == "META":
            return self.backend.fetch_instrument_meta(request.symbol)
        raise ValueError(f"unknown request kind {request.kind!r}")

    def _build_observation(self, request: MarketDataRequest, payload) -> MarketObservation:
        now_ms = self._clock_ms()
        observed_at_ms = now_ms
        kind = request.kind
        candles: Tuple[Candle, ...] = ()
        funding_rate: Optional[float] = None
        meta: Optional[InstrumentMeta] = None
        if kind == "CANDLES":
            candles = tuple(payload)
            for candle in candles:
                if candle.close_ms > now_ms:
                    self.stats.future_rejected += 1
                    raise FutureObservationError(
                        f"candle close_ms={candle.close_ms} is after as_of={now_ms} "
                        "(F-04: future price rejected)"
                    )
        elif kind == "FUNDING":
            funding_rate = payload
        elif kind == "META":
            meta = payload

        stale = False
        max_age = self.freshness_s.get(kind)
        ref_ms = request.end_ms if kind == "CANDLES" else request.timestamp_ms
        if max_age is not None and ref_ms > 0 and observed_at_ms - ref_ms > max_age * 1000:
            stale = True
            self.stats.stale_marked += 1
        return MarketObservation(
            key=request.key,
            kind=kind,
            candles=candles,
            funding_rate=funding_rate,
            meta=meta,
            observed_at_ms=observed_at_ms,
            stale=stale,
        )

    # -- convenience synchronous accessors ---------------------------------

    def get_candles(
        self,
        symbol: str,
        start_ms: int,
        end_ms: int,
        *,
        requester: str,
        deadline: Optional[CycleDeadline] = None,
    ) -> MarketObservation:
        pending = self.submit(
            MarketDataRequest(
                kind="CANDLES",
                symbol=symbol,
                requester=requester,
                start_ms=start_ms,
                end_ms=end_ms,
            )
        )
        if pending.observation is not None:
            return pending.result()
        self.drain(deadline=deadline)
        return pending.result()

    def get_funding_rate(
        self,
        symbol: str,
        funding_timestamp_ms: int,
        *,
        requester: str,
        deadline: Optional[CycleDeadline] = None,
    ) -> MarketObservation:
        pending = self.submit(
            MarketDataRequest(
                kind="FUNDING",
                symbol=symbol,
                requester=requester,
                timestamp_ms=funding_timestamp_ms,
            )
        )
        if pending.observation is not None:
            return pending.result()
        self.drain(deadline=deadline)
        return pending.result()

    def get_instrument_meta(
        self,
        symbol: str,
        *,
        requester: str,
        deadline: Optional[CycleDeadline] = None,
    ) -> MarketObservation:
        pending = self.submit(
            MarketDataRequest(kind="META", symbol=symbol, requester=requester)
        )
        if pending.observation is not None:
            return pending.result()
        self.drain(deadline=deadline)
        return pending.result()
