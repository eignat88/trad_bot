"""MDV1 provider — the shared market-data cache facade.

Issue #343, implementation of the approved ADR (option A) and Data Contract,
plus the acceptance hardening ARCH-01..ARCH-04 / ARCH-07.

Responsibilities (all enforced here):

* **One canonical key per data set** (``contract.make_cache_key``) — shared
  across processes and release trees through the ONE absolute state path.
* **Freshness gates** (Data Contract §3): tickers TTL (8 s), funding TTL
  (3600 s), closed bars immutable but "latest closed" expires when the NEXT
  bar closes.  A stale entry is a MISS — a cache is never a freshness bypass.
* **Closed-only / forming separation** (§5): the forming bar is extracted and
  reported separately (``forming``); it is never served as a closed bar and
  is never persisted into a closed-window entry.
* **Prospective PIT contract (ARCH-03)** — every call runs under an explicit
  PIT mode (``contract.PIT_MODES``):

  - ``prospective`` (default): ``decision_cutoff_ms`` is MANDATORY — a call
    without one is a fail-closed :class:`PitContractError`, never a silent
    "no PIT".  A served row must be CLOSED before the cutoff AND the entry
    must have been SOURCE-RECEIVED before it.  The SAME rule binds every
    path — cache hit, fresh fill, coalesced fill, lease-recovery fill,
    degraded fill and immutable historical ranges alike.
  - ``historical_replay``: replay of an already-fixed decision; the
    availability-time rule is explicitly NOT applied and every result is
    MARKED (``meta.pit_mode``) so replay data can never be mistaken for
    prospective evidence.

  The cutoff is never substituted with "now" and late data is never used to
  retro-fit an earlier decision.
* **No REST amplification for an expired cutoff (ARCH-01)** — before any
  fill the provider asks whether an admissible result is still possible at
  all.  If the decision cutoff has already passed and no admissible entry
  exists, no REST request is made (``status="pit_unavailable"``,
  ``mdc_suppressed_rest_total``); when a usable entry exists but arrived
  after the decision, it is reported ``status="late"`` and NEVER refetched.
  Later decisions (a fresh cutoff) fetch normally.
* **Coverage integrity (ARCH-04)** — completeness is measured against the
  EXPECTED window (requested/cutoff-clipped grid), never merely between the
  first and the last received candle: leading, trailing and internal
  missing positions are reported (never masked, never synthesised),
  duplicate and off-grid rows are rejected AND counted, a cutoff-filtered
  window is clipped explicitly, and an incomplete historical window is
  never cached as a finished immutable entry.
* **Provenance** (§2): every fill records source/endpoint/request fingerprint,
  ``fetched_at_ms`` (request send), ``source_received_at_ms`` (response
  receipt), ``ret_code`` and ``logical_request_id``.  A cache READ NEVER
  refreshes ``fetched_at`` — age is measured from the original fetch.
* **Single-flight coalescing** (§3, ARCH-02): exactly ONE authorised fill
  per key at a time via the cross-process lease.  A coalesced loser never
  fills without RE-OBTAINING the lease (an unauthorised fallback would be a
  REST fanout); when the lease cannot be re-obtained the caller gets an
  explicit ``status="busy"`` instead of a parallel request.  Ownership is
  re-validated before a result is persisted so a stale owner can never
  overwrite its successor's entry.  Every REST request goes through the
  injected ``BybitClient`` — i.e. through the GLOBAL RATE LIMITER.
* **Funding tri-state** (aligned with Issue #341): MISSING/INVALID/API_ERROR
  stay UNKNOWN; a genuine 0.0 is a value; UNKNOWN is never zero-substituted
  and a previous funding period is never served for a newer due period
  (``due_period_ms`` mismatch ⇒ UNKNOWN).

Review fixes retained from the final integration of Issue #343:

* **P1 candle normalization** — the real ``BybitClient`` returns
  ``app.models.Candle`` frozen dataclasses from ``get_klines`` /
  ``get_klines_range`` (not plain lists): every raw-bar payload is
  normalized to canonical rows (``rows`` module) before parsing;
* **P2 decision cutoff** — the decision cutoff binds EVERY data path;
* **P2 empty/incomplete historical response** — an empty payload forms the
  FULL expected missing-timestamp list and an incomplete range is NEVER
  cached as an immutable entry.

This module performs NO HTTP of its own: every network touch goes through
the injected ``BybitClient`` (retry budget + telemetry + shared limiter).
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from app.market_data.mdv1.contract import (
    MDV1_CONTRACT_VERSION,
    PIT_HISTORICAL_REPLAY,
    PIT_PROSPECTIVE,
    PIT_MODES,
    WINDOW_CLOSED_LATEST,
    WINDOW_LATEST,
    WINDOW_RANGE,
    WINDOW_SNAPSHOT,
    PitContractError,
    config_fingerprint,
    latest_spec,
    make_cache_key,
    normalize_interval,
    normalize_pit_mode,
    range_spec,
    entry_checksum,
)
from app.market_data.mdv1.lease import LeaseStateError, SingleFlightLease
from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.rows import BarRowError, bar_open_ts, normalize_bar_rows
from app.market_data.mdv1.store import MarketDataStore, StoreConfig, StoreError

# Funding tri-state statuses (Issue #304/#341 vocabulary).
FUNDING_OK = "OK"
FUNDING_MISSING = "MISSING"      # not yet published for the due period
FUNDING_INVALID = "INVALID"      # unusable payload
FUNDING_API_ERROR = "API_ERROR"  # transport/API failure

# ServedMeta.status vocabulary (ARCH-01/ARCH-05: explicit, never implicit).
STATUS_OK = "ok"
STATUS_UNKNOWN = "unknown"
STATUS_LATE = "late"                    # data exists but arrived after the decision
STATUS_PIT_UNAVAILABLE = "pit_unavailable"   # no admissible data possible
STATUS_BUSY = "busy"                    # fill not authorised (live owner kept the lease)
STATUS_DEGRADED = "degraded"            # lease/store state unavailable

#: maximum number of missing timestamps carried in one coverage report
MAX_MISSING_REPORTED = 4096

_MS = 1000.0


class ClientProtocol(Protocol):
    """The subset of ``BybitClient`` the cache needs (structural typing).

    The real client returns ``list[app.models.Candle]`` (frozen dataclass
    objects) from ``get_klines`` / ``get_klines_range`` — NOT plain lists
    (Codex review P1).  Every raw-bar payload is therefore normalized
    through :mod:`app.market_data.mdv1.rows` before the provider touches
    it; see ``_fill_klines`` / ``_fill_range``.
    """

    def get_klines(self, symbol: str, interval: str = "5", limit: int = 200) -> list: ...
    def get_klines_range(
        self, symbol: str, interval: str = "5", *, start_ms: int, end_ms: int,
    ) -> list: ...
    def get_tickers(self, category: str = "linear") -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class MdV1Config:
    state_path: str
    contract_version: str = MDV1_CONTRACT_VERSION
    tickers_ttl_s: float = 8.0
    funding_ttl_s: float = 3600.0
    lease_ttl_s: float = 30.0
    max_wait_s: float = 30.0
    retention_max_entries: int = 4096
    retention_max_age_s: float = 172800.0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def config_fingerprint(self) -> str:
        return config_fingerprint({
            "mdv1_state_path": self.state_path,
            "mdv1_tickers_ttl_s": self.tickers_ttl_s,
            "mdv1_funding_ttl_s": self.funding_ttl_s,
            "mdv1_lease_ttl_s": self.lease_ttl_s,
            "mdv1_max_wait_s": self.max_wait_s,
            "mdv1_retention_max_entries": self.retention_max_entries,
            "mdv1_retention_max_age_s": self.retention_max_age_s,
        })


@dataclass(frozen=True)
class ServedMeta:
    """Provenance of one served payload (contract §2) + PIT/quality state."""
    key: str
    source: str                  # "cache" | "rest" | "rest_degraded"
    entry_fetched_at_ms: int     # NEVER refreshed on a cache read
    entry_received_at_ms: int    # source_received_at_ms
    age_s: float
    status: str                  # STATUS_* vocabulary above
    logical_request_id: str | None = None
    coalesced: bool = False
    pit_mode: str = PIT_PROSPECTIVE
    reason: str = ""             # machine-readable detail for non-ok states
    store_write_failed: bool = False
    ownership_lost: bool = False
    degraded: bool = False       # lease/store state unavailable (L2)

    @property
    def pit_eligible(self) -> bool:
        """True when this payload is admissible for a prospective decision."""
        return self.status == STATUS_OK and \
            self.pit_mode == PIT_PROSPECTIVE

    @property
    def freshness_s(self) -> float:
        return self.age_s


@dataclass(frozen=True)
class CoverageReport:
    """Completeness of one served window (ARCH-04: expected-window based).

    ``complete`` is False whenever ANY expected closed grid position has no
    served row — regardless of whether the rows that DID arrive are
    contiguous (200 requested / 150 received is NOT complete).
    """
    window_kind: str
    expected_from_ms: int | None
    expected_to_ms: int | None
    expected_count: int
    actual_count: int
    missing: tuple[int, ...] = ()
    leading_missing: tuple[int, ...] = ()
    trailing_missing: tuple[int, ...] = ()
    internal_gaps: tuple[int, ...] = ()
    missing_truncated: bool = False
    complete: bool = False
    insufficient_history: bool = False
    rejected_off_grid: int = 0
    rejected_duplicates: int = 0
    cutoff_clipped: bool = False

    @property
    def coverage_valid(self) -> bool:
        return self.complete


@dataclass(frozen=True)
class KlineResult:
    bars: list[Any]              # CLOSED bars only (Candle-compatible tuples)
    forming: Any | None          # the forming bar, separated (or None)
    gaps: list[int]              # missing expected open timestamps
    meta: ServedMeta
    coverage: CoverageReport | None = None

    @property
    def coverage_valid(self) -> bool:
        if self.coverage is not None:
            return self.coverage.complete
        return not self.gaps

    @property
    def pit_eligible(self) -> bool:
        """Prospective admissibility of this exact payload (ARCH-03/05)."""
        return self.meta.pit_eligible


@dataclass(frozen=True)
class FundingResult:
    rate_percent: float | None   # None == UNKNOWN (never fabricated zero)
    status: str                  # FUNDING_OK / _MISSING / _INVALID / _API_ERROR
    period_ms: int | None        # confirmed funding instant, if known
    observed_at_ms: int          # observation time (never refreshed on read)
    meta: ServedMeta

    @property
    def pit_eligible(self) -> bool:
        return self.meta.pit_eligible


def _bar_open(bar: Any) -> int:
    """Open timestamp of a bar row — accepts canonical rows AND the real
    ``app.models.Candle`` objects (Codex review P1)."""
    return bar_open_ts(bar)


def _bar_close(bar: Any, grid_ms: int) -> int:
    return _bar_open(bar) + grid_ms


class MarketDataCacheV1:
    """Shared, bounded, fail-closed market-data cache (MDV1)."""

    def __init__(
        self,
        client: Any,
        config: MdV1Config,
        *,
        clock: Callable[[], float] = time.time,
        metrics: Metrics | None = None,
        store: MarketDataStore | None = None,
        lease: SingleFlightLease | None = None,
    ) -> None:
        self._client = client
        self._cfg = config
        self._clock = clock
        self.metrics = metrics if metrics is not None else Metrics()
        fp = config.config_fingerprint
        self._store = store if store is not None else MarketDataStore(
            StoreConfig(
                state_path=config.state_path,
                contract_version=config.contract_version,
                config_fingerprint=fp,
                max_entries=config.retention_max_entries,
                max_age_s=config.retention_max_age_s,
            ),
            clock=clock,
        )
        self._lease = lease if lease is not None else SingleFlightLease(
            config.state_path, ttl_s=config.lease_ttl_s, clock=clock,
        )
        self._local_locks: dict[str, threading.Lock] = {}
        self._local_locks_guard = threading.Lock()

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------
    def get_tickers(
        self,
        category: str = "linear",
        *,
        decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> tuple[list[dict[str, Any]], ServedMeta]:
        """Whole-market tickers, TTL ≤ 10 s (contract §3)."""
        mode = self._pit(pit_mode, decision_cutoff_ms)
        key = make_cache_key(
            symbol="ALL", interval="none",
            window_kind=WINDOW_SNAPSHOT, window_spec="tickers",
            category=category,
        )
        entry, meta = self._get_or_fill(
            key=key,
            ttl_s=self._cfg.tickers_ttl_s,
            endpoint="/v5/market/tickers",
            fill=lambda: self._fill_tickers(category),
            decision_cutoff_ms=decision_cutoff_ms,
            immutable_window=False,
            pit_mode=mode,
        )
        payload = (entry or {}).get("payload") or []
        return payload, meta

    def get_closed_klines(
        self,
        symbol: str,
        interval: str = "5",
        limit: int = 200,
        *,
        decision_cutoff_ms: int | None = None,
        include_forming: bool = False,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> KlineResult:
        """Last ``limit`` CLOSED bars (contract §5: closed-only).

        The forming bar is fetched as part of the response but extracted and
        returned separately (``forming``) — it is NEVER mixed into ``bars``
        and never persisted inside a closed-window entry.
        """
        mode = self._pit(pit_mode, decision_cutoff_ms)
        iv = normalize_interval(interval)
        grid_ms = self._grid_ms(iv)
        key = make_cache_key(
            symbol=symbol, interval=iv,
            window_kind=WINDOW_CLOSED_LATEST, window_spec=latest_spec(limit),
        )
        entry, meta = self._get_or_fill(
            key=key,
            ttl_s=None,  # closed bars: staleness = next close, see _is_fresh
            endpoint="/v5/market/kline",
            fill=lambda: self._fill_klines(symbol, iv, limit, grid_ms,
                                           window_kind=WINDOW_CLOSED_LATEST),
            decision_cutoff_ms=decision_cutoff_ms,
            immutable_window=False,
            grid_ms=grid_ms,
            pit_mode=mode,
        )
        cutoff = int(decision_cutoff_ms) if decision_cutoff_ms is not None else None
        payload = (entry or {}).get("payload") or []
        bars = [b for b in payload if self._row_visible(b, grid_ms, cutoff)]
        forming = (entry or {}).get("forming")
        if forming is not None and cutoff is not None and \
                _bar_open(forming) > cutoff:
            # The forming bar is visible for a decision iff its OPEN has
            # already happened at the cutoff (its close is by definition
            # still in the future).
            forming = None
        if not include_forming:
            forming = None
        coverage = self._serve_coverage(
            WINDOW_CLOSED_LATEST, grid_ms, bars, entry,
            limit=limit, cutoff_ms=cutoff, now_ms=self._now_ms())
        return KlineResult(
            bars=bars, forming=forming, gaps=list(coverage.missing),
            meta=meta, coverage=coverage)

    def get_klines_range_closed(
        self,
        symbol: str,
        interval: str,
        start_ms: int,
        end_ms: int,
        *,
        decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> KlineResult:
        """Immutable historical window of CLOSED bars (contract §5).

        Fail-closed: the underlying range fetch raises on transport errors
        and never fabricates gaps; gaps found in the payload are RECORDED
        (``coverage.missing``) and reported — never filled.
        """
        mode = self._pit(pit_mode, decision_cutoff_ms)
        iv = normalize_interval(interval)
        grid_ms = self._grid_ms(iv)
        key = make_cache_key(
            symbol=symbol, interval=iv,
            window_kind=WINDOW_RANGE,
            window_spec=range_spec(start_ms, end_ms),
        )
        entry, meta = self._get_or_fill(
            key=key,
            ttl_s=None,
            endpoint="/v5/market/kline",
            fill=lambda: self._fill_range(symbol, iv, start_ms, end_ms, grid_ms),
            decision_cutoff_ms=decision_cutoff_ms,
            immutable_window=True,
            grid_ms=grid_ms,
            pit_mode=mode,
        )
        cutoff = int(decision_cutoff_ms) if decision_cutoff_ms is not None else None
        # PIT rule for historical windows: a row is visible iff its CLOSE
        # TIME is <= the decision cutoff (and, in prospective mode, the
        # entry's own receipt time also passed the cutoff upstream).
        payload = (entry or {}).get("payload") or []
        bars = [b for b in payload if self._row_visible(b, grid_ms, cutoff)]
        coverage = self._serve_coverage(
            WINDOW_RANGE, grid_ms, bars, entry,
            start_ms=start_ms, end_ms=end_ms,
            cutoff_ms=cutoff, now_ms=self._now_ms())
        return KlineResult(
            bars=bars, forming=None, gaps=list(coverage.missing),
            meta=meta, coverage=coverage)

    def get_funding(
        self,
        symbol: str,
        *,
        due_period_ms: int | None = None,
        decision_cutoff_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> FundingResult:
        """Confirmed funding rate, tri-state (Issues #304/#341 semantics).

        * UNKNOWN is returned — never zero-substituted — when nothing
          confirmed is available;
        * when ``due_period_ms`` is given and the cached confirmation belongs
          to a DIFFERENT funding instant, UNKNOWN is returned (the previous
          period is never used for a newer period: #341 anti-substitution);
        * the entry's ``observed_at`` is fixed at fetch time; a cache hit
          NEVER refreshes the age.
        """
        mode = self._pit(pit_mode, decision_cutoff_ms)
        key = make_cache_key(
            symbol=symbol, interval="none",
            window_kind=WINDOW_SNAPSHOT, window_spec="funding",
        )
        entry, meta = self._get_or_fill(
            key=key,
            ttl_s=self._cfg.funding_ttl_s,
            endpoint="/v5/market/funding/history",
            fill=lambda: self._fill_funding(symbol),
            decision_cutoff_ms=decision_cutoff_ms,
            immutable_window=False,
            pit_mode=mode,
        )
        status = (entry or {}).get("funding_status") or FUNDING_MISSING
        rate = (entry or {}).get("rate_percent")
        period_ms = (entry or {}).get("funding_rate_timestamp")
        observed = int((entry or {}).get("observed_at_ms") or meta.entry_fetched_at_ms)

        if status != FUNDING_OK:
            rate = None
        if rate is not None and due_period_ms is not None and \
                int(period_ms or -1) != int(due_period_ms):
            # Anti-substitution: never the previous period for a new one.
            rate, status = None, FUNDING_MISSING
            self.metrics.incr("mdc_funding_unknown_total")
        elif rate is None:
            self.metrics.incr("mdc_funding_unknown_total")

        served_meta = ServedMeta(
            key=meta.key, source=meta.source,
            entry_fetched_at_ms=meta.entry_fetched_at_ms,
            entry_received_at_ms=meta.entry_received_at_ms,
            age_s=meta.age_s,
            status=(STATUS_OK if status == FUNDING_OK and rate is not None
                    else (meta.status if meta.status != STATUS_OK else STATUS_UNKNOWN)),
            logical_request_id=meta.logical_request_id,
            coalesced=meta.coalesced,
            pit_mode=meta.pit_mode,
            reason=meta.reason,
            store_write_failed=meta.store_write_failed,
            ownership_lost=meta.ownership_lost,
            degraded=meta.degraded,
        )
        return FundingResult(
            rate_percent=rate, status=status,
            period_ms=period_ms, observed_at_ms=observed, meta=served_meta,
        )

    # ------------------------------------------------------------------
    # PIT contract helpers (ARCH-03)
    # ------------------------------------------------------------------
    @staticmethod
    def _pit(pit_mode: str, decision_cutoff_ms: int | None) -> str:
        mode = normalize_pit_mode(pit_mode)
        if mode == PIT_PROSPECTIVE and decision_cutoff_ms is None:
            # FAIL-CLOSED: without an explicit decision cutoff there is no
            # prospective decision to serve.  The cutoff is never defaulted
            # to "now" (ARCH-01: no cutoff substitution).
            raise PitContractError(
                "prospective PIT mode requires an explicit "
                "decision_cutoff_ms (fail-closed; the cutoff is never "
                "defaulted to the current time)")
        return mode

    # ------------------------------------------------------------------
    # fetch-or-serve core
    # ------------------------------------------------------------------
    def _now_ms(self) -> int:
        return int(self._clock() * _MS)

    def _get_or_fill(
        self,
        *,
        key: str,
        ttl_s: float | None,
        endpoint: str,
        fill: Callable[[], dict[str, Any]],
        decision_cutoff_ms: int | None,
        immutable_window: bool,
        grid_ms: int | None = None,
        pit_mode: str = PIT_PROSPECTIVE,
    ) -> tuple[dict[str, Any] | None, ServedMeta]:
        now_ms = self._now_ms()
        cutoff = int(decision_cutoff_ms) if decision_cutoff_ms is not None else None
        replay = pit_mode == PIT_HISTORICAL_REPLAY

        entry, reason = self._store.read_with_reason(key)
        if reason == "corrupt" or reason == "foreign":
            self.metrics.incr("mdc_corrupt_total")
            entry = None
        if entry is not None:
            fresh, why = self._is_fresh(entry, ttl_s, immutable_window,
                                        grid_ms, now_ms)
            if not fresh:
                self.metrics.incr("mdc_stale_reject_total")
                self.metrics.journal("MDC_STALE_REJECT_V1", key=key, reason=why)
                entry = None
        if entry is not None and not replay and \
                not self._passes_cutoff(entry, cutoff):
            # Fresh data that arrived AFTER the decision cutoff can never be
            # used for THIS decision — and refetching cannot help either: a
            # new response would arrive even later (ARCH-01: no useless REST
            # amplification).  The entry stays in the store for LATER
            # decisions.
            self.metrics.incr("mdc_cutoff_reject_total")
            self.metrics.incr("mdc_suppressed_rest_total")
            self.metrics.journal(
                "MDC_CUTOFF_REJECT_V1", key=key,
                source_received_at_ms=int(entry.get("source_received_at_ms") or 0),
                decision_cutoff_ms=cutoff, action="no_refetch")
            age_s = max(0.0, (now_ms - int(entry["fetched_at_ms"])) / _MS)
            return None, self._meta(
                key, "cache", entry, age_s, status=STATUS_LATE,
                reason="entry_received_after_cutoff", pit_mode=pit_mode)
        if entry is not None:
            self.metrics.incr("mdc_hit_total")
            age_s = max(0.0, (now_ms - int(entry["fetched_at_ms"])) / _MS)
            self.metrics.observe_ms("mdc_freshness_age_ms", age_s * _MS)
            # READ NEVER REFRESHES fetched_at / observed_at (contract §2).
            return entry, self._meta(key, "cache", entry, age_s,
                                     pit_mode=pit_mode)

        # ---- miss -----------------------------------------------------
        self.metrics.incr("mdc_miss_total")

        # ARCH-01 feasibility gate: can ANY fill still produce admissible
        # data for this decision?  If the cutoff already passed, every new
        # response would be received after it — so the REST request is
        # suppressed and the unavailability is reported explicitly.  Later
        # decisions (a fresh cutoff) fetch normally.
        if not replay and cutoff is not None and cutoff < now_ms:
            self.metrics.incr("mdc_pit_unavailable_total")
            self.metrics.incr("mdc_suppressed_rest_total")
            self.metrics.journal(
                "MDC_CUTOFF_SUPPRESS_V1", key=key,
                decision_cutoff_ms=cutoff, now_ms=now_ms,
                reason="cutoff_expired_no_admissible_fill_possible")
            return None, self._meta_unavailable(
                key, STATUS_PIT_UNAVAILABLE, "cutoff_expired", pit_mode)

        # ONE monotonic deadline for the WHOLE lease wait cycle (F01):
        # the initial acquire, the coalesce wait and the re-acquire share
        # this single budget — every blocking step receives only the
        # REMAINING time.  The REST fill itself is NOT part of the lease
        # wait budget.  Once the budget is spent: no new lock wait and no
        # additional REST fill (LEASE_BUSY), and never a foreign lease
        # touch.
        wait_deadline = time.monotonic() + max(0.0, float(self._cfg.max_wait_s))
        wait_start = self._clock()
        try:
            acquired = self._acquire_within(key, wait_deadline)
        except LeaseStateError as exc:
            return self._degraded_fill(
                key, endpoint, fill, cutoff, immutable_window, pit_mode, exc)
        recovery = False
        if acquired is None:
            self.metrics.incr("mdc_coalesced_total")
            entry = self._wait_for_winner(key, ttl_s, immutable_window,
                                          grid_ms, cutoff, pit_mode,
                                          wait_deadline)
            if entry is not None:
                waited_ms = (self._clock() - wait_start) * _MS
                self.metrics.observe_ms("mdc_lease_wait_ms", waited_ms)
                age_s = max(0.0, (now_ms - int(entry["fetched_at_ms"])) / _MS)
                return entry, self._meta(key, "cache", entry, age_s,
                                         coalesced=True, pit_mode=pit_mode)
            if time.monotonic() >= wait_deadline:
                # The budget is exhausted: a second acquire would open a
                # NEW lock wait and a take-over would burn an extra REST
                # call after the deadline — both forbidden (F01-R4).
                self.metrics.incr("mdc_busy_total")
                self.metrics.journal(
                    "MDC_BUSY_V1", key=key,
                    reason="coalesce_budget_exhausted")
                return None, self._meta_unavailable(
                    key, STATUS_BUSY, "coalesce_timeout", pit_mode)
            # ARCH-02: NEVER fill without re-obtaining the right to fill —
            # a fallback fill in parallel with a live owner is exactly the
            # REST fanout this lease exists to prevent.
            try:
                acquired = self._acquire_within(key, wait_deadline)
            except LeaseStateError as exc:
                return self._degraded_fill(
                    key, endpoint, fill, cutoff, immutable_window, pit_mode, exc)
            if acquired is None:
                # A live owner still holds the lease past max_wait: report
                # the contention explicitly instead of fanning out.
                self.metrics.incr("mdc_busy_total")
                self.metrics.journal(
                    "MDC_BUSY_V1", key=key,
                    reason="coalesce_timeout_live_owner")
                return None, self._meta_unavailable(
                    key, STATUS_BUSY, "coalesce_timeout", pit_mode)
            recovery = True
            # Double-check after re-acquiring the lease: the previous owner
            # may have written the entry between our read and our claim —
            # never burn a REST call on data that just arrived.
            entry, reason = self._store.read_with_reason(key)
            if reason == "ok" and entry is not None:
                fresh, _ = self._is_fresh(entry, ttl_s, immutable_window,
                                          grid_ms, self._now_ms())
                if fresh and (pit_mode == PIT_HISTORICAL_REPLAY or
                              self._passes_cutoff(entry, cutoff)):
                    self._release_owned(key, self._own_token(acquired))
                    age_s = max(
                        0.0, (now_ms - int(entry["fetched_at_ms"])) / _MS)
                    return entry, self._meta(key, "cache", entry, age_s,
                                             coalesced=True,
                                             pit_mode=pit_mode)
        own_token = self._own_token(acquired)
        try:
            entry = self._do_fill(
                key, endpoint, fill, cutoff, immutable_window, pit_mode,
                fill_reason="lease_recovery" if recovery else "normal",
                owner_token=own_token)
        finally:
            self._release_owned(key, own_token)
        return self._post_fill(entry, key, cutoff, pit_mode, now_ms)

    @staticmethod
    def _own_token(acquired: Any) -> str | None:
        """Generation identity captured at ``acquire`` time (F02-B)."""
        return getattr(acquired, "owner_token", None)

    def _acquire_within(self, key: str, deadline: float) -> Any:
        """Acquire the lease spending ONLY the remaining budget (F01).

        Lease implementations without a budget-aware ``acquire_within``
        fall back to plain ``acquire`` (legacy doubles keep working).
        """
        fn = getattr(self._lease, "acquire_within", None)
        if callable(fn):
            return fn(key, max(0.0, deadline - time.monotonic()))
        return self._lease.acquire(key)

    def _release_owned(self, key: str, owner_token: str | None) -> None:
        """Release ONE ownership generation; never the successor's (F02-B).

        Falls back to plain ``release`` for lease doubles and for
        acquisitions without a generation identity.
        """
        fn = getattr(self._lease, "release_owned", None)
        if callable(fn) and owner_token is not None:
            fn(key, owner_token)
        else:
            self._lease.release(key)

    def _post_fill(
        self, entry: dict[str, Any], key: str, cutoff: int | None,
        pit_mode: str, now_ms: int,
    ) -> tuple[dict[str, Any] | None, ServedMeta]:
        age_s = max(0.0, (self._now_ms() - int(entry["fetched_at_ms"])) / _MS)
        if pit_mode != PIT_HISTORICAL_REPLAY and \
                not self._passes_cutoff(entry, cutoff):
            # The fill completed AFTER the decision cutoff: it is stored for
            # later decisions, but THIS decision must not see it.
            self.metrics.incr("mdc_cutoff_reject_total")
            return None, self._meta(
                key, "rest", entry, age_s, status=STATUS_LATE,
                reason="fill_completed_after_cutoff", pit_mode=pit_mode)
        return entry, self._meta(key, "rest", entry, age_s,
                                 pit_mode=pit_mode)

    def _wait_for_winner(
        self, key: str, ttl_s: float | None, immutable_window: bool,
        grid_ms: int | None, cutoff: int | None, pit_mode: str,
        deadline: float,
    ) -> dict[str, Any] | None:
        replay = pit_mode == PIT_HISTORICAL_REPLAY
        # The loop is bounded twice: by the SHARED monotonic deadline of
        # the whole wait cycle (F01 — a wall clock change can never extend
        # or shorten it) AND by a poll budget derived from the REMAINING
        # time, so a stalled monotonic source can never spin a wait
        # forever.
        polls = max(1, int(max(0.0, deadline - time.monotonic()) / 0.02) + 2)
        while polls > 0:
            polls -= 1
            entry, reason = self._store.read_with_reason(key)
            if reason == "ok" and entry is not None:
                fresh, _ = self._is_fresh(entry, ttl_s, immutable_window,
                                          grid_ms, self._now_ms())
                if fresh and (replay or self._passes_cutoff(entry, cutoff)):
                    return entry
            if self._lease.holder(key) is None:
                return None  # winner died / released without writing
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.02, remaining))
        return None

    def _do_fill(
        self,
        key: str,
        endpoint: str,
        fill: Callable[[], dict[str, Any]],
        cutoff: int | None,
        immutable_window: bool = False,
        pit_mode: str = PIT_PROSPECTIVE,
        *,
        fill_reason: str = "normal",
        owner_token: str | None = None,
    ) -> dict[str, Any]:
        """Run the fill through BybitClient and persist the entry (ARCH-07)."""
        if fill_reason == "normal":
            self.metrics.incr("mdc_fill_total")
        elif fill_reason == "lease_recovery":
            self.metrics.incr("mdc_lease_recovery_fill_total")
        elif fill_reason in ("emergency", "degraded"):
            self.metrics.incr("mdc_emergency_fallback_total")
            # DEPRECATED umbrella kept for existing dashboards: it now
            # counts ONLY unauthorised/emergency fills (ARCH-07).
            self.metrics.incr("mdc_fallback_rest_total")
        logical_id = f"mdv1-{uuid.uuid4().hex[:12]}"
        self.metrics.record_http_attempt(logical_id)
        self.metrics.journal(
            "MDC_HTTP_ATTEMPT_V1", key=key, endpoint=endpoint,
            logical_request_id=logical_id, reason=fill_reason)
        sent_at = self._now_ms()
        payload = fill()  # exceptions PROPAGATE (fail-closed, no stale reuse)
        received_at = self._now_ms()
        entry = {
            "key": key,
            "endpoint": endpoint,
            "fetched_at_ms": sent_at,
            "source_received_at_ms": received_at,
            "provenance": {
                "source": "bybit_api",
                "endpoint": endpoint,
                "request_fingerprint": entry_checksum(
                    {"endpoint": endpoint, "key": key})[:16],
                "logical_request_id": logical_id,
                "fetched_at_ms": sent_at,
                "source_received_at_ms": received_at,
                "ret_code": payload.get("ret_code", 0)
                if isinstance(payload, dict) else 0,
                "fill_reason": fill_reason,
            },
            **{k: v for k, v in payload.items()
               if k not in ("ret_code", "key")},
        }
        if cutoff is not None and received_at > int(cutoff) and \
                pit_mode != PIT_HISTORICAL_REPLAY:
            self.metrics.incr("mdc_cutoff_reject_total")
            self.metrics.journal(
                "MDC_CUTOFF_REJECT_V1", key=key,
                source_received_at_ms=received_at,
                decision_cutoff_ms=int(cutoff),
                logical_request_id=logical_id, action="late_fill_stored")
        gaps = list((entry.get("coverage") or {}).get("missing") or
                    (entry.get("coverage") or {}).get("gaps") or [])
        if immutable_window and gaps:
            # An INCOMPLETE historical window is NEVER cached as immutable —
            # a frozen partial range would mask the missing candles from
            # every later decision.  The entry still serves the CURRENT
            # caller (with its gaps reported, coverage_valid=False); the
            # next caller refetches through the same single-flight path.
            self.metrics.incr("mdc_incomplete_not_cached_total")
            self.metrics.journal(
                "MDC_INCOMPLETE_NOT_CACHED_V1", key=key,
                gap_count=len(gaps), gaps=gaps[:32])
            return entry
        if not self._persist(key, entry, fill_reason, owner_token):
            return entry
        self.metrics.journal(
            "MDC_FILL_V1", key=key, endpoint=endpoint,
            logical_request_id=logical_id, source_received_at_ms=received_at,
            reason=fill_reason)
        return entry

    def _persist(self, key: str, entry: dict[str, Any], fill_reason: str,
                 owner_token: str | None = None) -> bool:
        """Write the entry, honouring ownership and state failures (ARCH-02).

        Publication is ownership-FENCED (F02): when the lease provides
        ``publish_fence``, the ownership re-check and the store write run
        inside one stable-key critical section — a reclaim can never
        interleave between the check and the write, so a stale owner can
        never overwrite its successor's entry.  The check is
        GENERATION-scoped (F02-B): the caller passes the ``owner_token``
        captured at ``acquire``, so a fill that outlived a reclaim by the
        very same lease instance cannot publish through the new
        generation's identity.

        Degraded / emergency fills can never confirm ownership at all:
        the documented degraded contract is in-process single-flight with
        NO cache write (D-R5) — the result is still served to its caller,
        so it can never corrupt the shared cache or overwrite a
        legitimate owner's result.  Lease doubles without the fence keep
        the historical check-then-write contract; when even that cannot
        confirm ownership, publication is forbidden.
        """
        if fill_reason not in ("normal", "lease_recovery"):
            self.metrics.journal(
                "MDC_DEGRADED_NOT_CACHED_V1", key=key, reason=fill_reason)
            return False
        fence = getattr(self._lease, "publish_fence", None)
        is_owner = getattr(self._lease, "is_owner", None)
        if callable(fence):
            if owner_token is not None:
                with fence(key, owner_token=owner_token) as owned:
                    if not owned:
                        return self._reject_lost_ownership(
                            key, entry, fill_reason)
                    return self._write_entry(key, entry, fill_reason)
            with fence(key) as owned:
                if not owned:
                    return self._reject_lost_ownership(key, entry, fill_reason)
                return self._write_entry(key, entry, fill_reason)
        if callable(is_owner):
            if not is_owner(key):
                return self._reject_lost_ownership(key, entry, fill_reason)
            return self._write_entry(key, entry, fill_reason)
        # Ownership cannot be confirmed at all (no fence, no is_owner):
        # a shared-cache write is forbidden (F02 invariants).
        return self._reject_lost_ownership(key, entry, fill_reason)

    def _reject_lost_ownership(
            self, key: str, entry: dict[str, Any], fill_reason: str) -> bool:
        # Ownership was lost during the fill (lease TTL expiry + reclaim)
        # or could not be re-verified.  A stale owner must NEVER overwrite
        # its successor's entry — the result is served to this caller
        # only, and the incident is counted (ARCH-02 D-R4).
        self.metrics.incr("mdc_lease_lost_total")
        self.metrics.journal(
            "MDC_LEASE_LOST_V1", key=key, reason=fill_reason)
        entry["ownership_lost"] = True
        return False

    def _write_entry(
            self, key: str, entry: dict[str, Any], fill_reason: str) -> bool:
        try:
            self._store.write(key, entry)
        except (StoreError, OSError) as exc:
            # Cache-write failure: the FETCHED data is still valid for this
            # caller (it came straight from the client); the failure is
            # reported explicitly and never breaks the request silently.
            self.metrics.incr("mdc_store_write_failure_total")
            self.metrics.journal(
                "MDC_STORE_WRITE_FAILURE_V1", key=key, error=str(exc))
            entry["store_write_failed"] = True
            return False
        return True

    def _degraded_fill(
        self, key: str, endpoint: str, fill: Callable[[], dict[str, Any]],
        cutoff: int | None, immutable_window: bool, pit_mode: str,
        exc: LeaseStateError,
    ) -> tuple[dict[str, Any] | None, ServedMeta]:
        """Bounded degradation when the lease state is unusable (L2/ARCH-02).

        Single-flight degrades to ONE in-process fill per key (never a
        fanout inside the process), the request still goes through the
        injected ``BybitClient`` (= the shared limiter), and the state
        failure is reported explicitly.
        """
        self.metrics.incr("mdc_state_degraded_total")
        self.metrics.journal(
            "MDC_STATE_DEGRADED_V1", key=key, error=str(exc))
        lock = self._local_lock(key)
        with lock:
            entry = self._do_fill(
                key, endpoint, fill, cutoff, immutable_window, pit_mode,
                fill_reason="degraded")
        age_s = max(0.0, (self._now_ms() - int(entry["fetched_at_ms"])) / _MS)
        if pit_mode != PIT_HISTORICAL_REPLAY and \
                not self._passes_cutoff(entry, cutoff):
            self.metrics.incr("mdc_cutoff_reject_total")
            return None, self._meta(
                key, "rest_degraded", entry, age_s, status=STATUS_LATE,
                reason="fill_completed_after_cutoff", pit_mode=pit_mode)
        meta = self._meta(key, "rest_degraded", entry, age_s,
                          pit_mode=pit_mode, degraded=True,
                          reason="lease_state_unavailable")
        return entry, meta

    def _local_lock(self, key: str) -> threading.Lock:
        with self._local_locks_guard:
            lock = self._local_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._local_locks[key] = lock
            return lock

    # ------------------------------------------------------------------
    # fill implementations (through BybitClient only)
    # ------------------------------------------------------------------
    def _fill_tickers(self, category: str) -> dict[str, Any]:
        rows = self._client.get_tickers(category=category)
        return {
            "payload": [dict(row) for row in rows],
            "coverage": {"window_kind": WINDOW_SNAPSHOT},
            "forming": None,
        }

    def _fill_klines(
        self, symbol: str, iv: str, limit: int, grid_ms: int,
        window_kind: str,
    ) -> dict[str, Any]:
        # Fetch limit+1 so the Nth closed bar exists even when a bar is forming.
        # Codex review P1: the real client returns app.models.Candle objects —
        # normalize to canonical rows BEFORE any parsing/indexing.
        raw = normalize_bar_rows(
            self._client.get_klines(symbol, interval=iv, limit=limit + 1))
        now_ms = self._now_ms()
        closed, forming, rej_off_grid, rej_dup = self._split_closed(
            raw, grid_ms, now_ms)
        closed = closed[-limit:]
        exp_from, exp_to, _ = self._expected_window(
            WINDOW_CLOSED_LATEST, grid_ms, limit=limit, now_ms=now_ms)
        coverage = self._coverage(
            WINDOW_CLOSED_LATEST, closed, grid_ms, exp_from, exp_to,
            rejected_off_grid=rej_off_grid, rejected_duplicates=rej_dup)
        if forming is not None:
            self.metrics.incr("mdc_forming_separated_total")
        if not coverage.complete:
            self.metrics.incr("mdc_coverage_invalid_total")
        return {
            "payload": [list(b) for b in closed],
            "forming": list(forming) if forming is not None else None,
            "coverage": self._coverage_field(coverage, grid_ms),
        }

    def _fill_range(
        self, symbol: str, iv: str, start_ms: int, end_ms: int, grid_ms: int,
    ) -> dict[str, Any]:
        fetcher = getattr(self._client, "get_klines_range", None)
        if fetcher is None:
            raise RuntimeError("client has no get_klines_range; range "
                               "windows are fail-closed")
        # Codex review P1: real range fetches return app.models.Candle
        # objects — normalize to canonical rows before parsing.
        raw = normalize_bar_rows(fetcher(symbol, interval=iv,
                                         start_ms=start_ms, end_ms=end_ms))
        now_ms = self._now_ms()
        closed, forming, rej_off_grid, rej_dup = self._split_closed(
            raw, grid_ms, now_ms)
        # Gap expectation covers only CLOSED grid positions: a bar that has
        # not closed yet is not a gap.  An EMPTY payload produces the FULL
        # expected missing-timestamp list (Codex review P2) — never [].
        exp_from, exp_to, _ = self._expected_window(
            WINDOW_RANGE, grid_ms, start_ms=start_ms, end_ms=end_ms,
            now_ms=now_ms)
        coverage = self._coverage(
            WINDOW_RANGE, closed, grid_ms, exp_from, exp_to,
            rejected_off_grid=rej_off_grid, rejected_duplicates=rej_dup)
        if not coverage.complete:
            self.metrics.incr("mdc_coverage_invalid_total")
        return {
            "payload": [list(b) for b in closed],
            "forming": list(forming) if forming is not None else None,
            "coverage": self._coverage_field(coverage, grid_ms),
        }

    def _fill_funding(self, symbol: str) -> dict[str, Any]:
        """Funding observation, tri-state (no zero fabrication)."""
        observed_at = self._now_ms()
        rate: float | None = None
        status = FUNDING_MISSING
        period_ms: int | None = None

        observation = getattr(self._client, "get_funding_observation", None)
        if callable(observation):
            # Period-aware source (Issue #341 shape) when provided.
            try:
                obs = observation(symbol)
            except Exception:
                obs = None
                status = FUNDING_API_ERROR
            if isinstance(obs, dict):
                status = str(obs.get("status") or FUNDING_MISSING)
                rate = obs.get("rate_percent")
                period_ms = obs.get("funding_rate_timestamp")
        else:
            legacy = getattr(self._client, "get_funding_rate", None)
            if not callable(legacy):
                raise RuntimeError("client has neither get_funding_observation "
                                   "nor get_funding_rate")
            try:
                value = legacy(symbol)
            except Exception:
                value = None
                status = FUNDING_API_ERROR
            if value is not None:
                rate = float(value)          # PERCENT at the engine boundary
                status = FUNDING_OK
                period_ms = None             # period NOT confirmed by this path

        if rate is not None and status == FUNDING_OK:
            rate = float(rate)               # genuine 0.0 stays 0.0
        else:
            rate = None                      # UNKNOWN — never zero
        return {
            "payload": None,
            "forming": None,
            "rate_percent": rate,
            "funding_status": status,
            "funding_rate_timestamp": period_ms,
            "observed_at_ms": observed_at,
            "coverage": {"window_kind": WINDOW_SNAPSHOT},
        }

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _grid_ms(interval: str) -> int:
        if interval in ("D", "W", "M"):
            return {"D": 86_400_000, "W": 604_800_000, "M": 2_592_000_000}[interval]
        return int(interval) * 60_000

    @staticmethod
    def _split_closed(
        bars: list[Any], grid_ms: int, now_ms: int,
    ) -> tuple[list[Any], Any | None, int, int]:
        """Split raw bars into CLOSED bars and the single forming bar.

        A bar is closed iff ``open_time + grid <= now``.  Off-grid or
        duplicate bars are REJECTED and COUNTED (never synthesised, never
        silently dropped — ARCH-04).
        """
        seen: set[int] = set()
        closed: list[Any] = []
        forming: Any | None = None
        rej_off_grid = 0
        rej_dup = 0
        for bar in bars:
            open_ts = _bar_open(bar)
            if open_ts % grid_ms != 0:
                rej_off_grid += 1          # off-grid: REJECT
                continue
            if open_ts in seen:
                rej_dup += 1               # duplicate: REJECT
                continue
            seen.add(open_ts)
            if _bar_close(bar, grid_ms) <= now_ms:
                closed.append(bar)
            else:
                forming = bar        # last wins; only ONE bar can be forming
        closed.sort(key=_bar_open)
        return closed, forming, rej_off_grid, rej_dup

    @staticmethod
    def _expected_window(
        window_kind: str, grid_ms: int, *,
        limit: int | None = None,
        start_ms: int | None = None, end_ms: int | None = None,
        cutoff_ms: int | None = None, now_ms: int = 0,
    ) -> tuple[int | None, int | None, bool]:
        """Expected CLOSED grid window ``[from, to]`` for one request.

        ARCH-04: the expectation is the REQUESTED window (for ranges) or
        the last ``limit`` closed positions (for latest windows), clipped
        to what can already be closed at ``now_ms`` and — when a decision
        cutoff is given — to what is visible at that cutoff.  ``clipped``
        reports that the cutoff moved the expectation.
        """
        last_closed_open = ((now_ms - grid_ms) // grid_ms) * grid_ms
        clipped = False
        if cutoff_ms is not None:
            cutoff_last = ((int(cutoff_ms) - grid_ms) // grid_ms) * grid_ms
            if cutoff_last < last_closed_open:
                clipped = True
                last_closed_open = cutoff_last
        if window_kind == WINDOW_RANGE:
            lo = -(-int(start_ms) // grid_ms) * grid_ms      # ceil-align
            hi = (int(end_ms) // grid_ms) * grid_ms           # floor-align
            if hi > last_closed_open:
                clipped = True
                hi = last_closed_open
        else:
            hi = last_closed_open
            lo = hi - (int(limit) - 1) * grid_ms
        if lo > hi:
            return None, None, clipped
        return lo, hi, clipped

    @classmethod
    def _coverage(
        cls, window_kind: str, bars: list[Any], grid_ms: int,
        exp_from: int | None, exp_to: int | None, *,
        rejected_off_grid: int = 0, rejected_duplicates: int = 0,
        cutoff_clipped: bool = False, vacuous: bool = False,
    ) -> CoverageReport:
        """Expected-window completeness (ARCH-04).

        ``vacuous`` marks a window where NOTHING is expected yet (the
        request is entirely ahead of what has closed at ``now``) — an empty
        payload there is complete-by-vacuity.  An empty payload that is
        empty because the CUTOFF clipped the expectation is NOT complete:
        "empty after cutoff" never reads as valid coverage.
        """
        have = {_bar_open(b) for b in bars}
        expected_count = 0
        missing: list[int] = []
        truncated = False
        if exp_from is not None and exp_to is not None and exp_from <= exp_to:
            expected_count = (exp_to - exp_from) // grid_ms + 1
            ts = exp_from
            while ts <= exp_to:
                if ts not in have:
                    if len(missing) >= MAX_MISSING_REPORTED:
                        truncated = True
                        break
                    missing.append(ts)
                ts += grid_ms
        in_window = sorted(ts for ts in have
                           if exp_from is not None and exp_to is not None
                           and exp_from <= ts <= exp_to)
        if in_window:
            first, last = in_window[0], in_window[-1]
            leading = tuple(t for t in missing if t < first)
            trailing = tuple(t for t in missing if t > last)
            internal = tuple(t for t in missing if first < t < last)
        else:
            leading, trailing, internal = tuple(missing), (), ()
        # "insufficient history" = rows arrived contiguous but the window
        # head is unbacked (consistent with the exchange not having older
        # bars) — reported explicitly, never presented as full coverage.
        insufficient = bool(in_window) and bool(leading) and \
            not internal and not trailing
        return CoverageReport(
            window_kind=window_kind,
            expected_from_ms=exp_from,
            expected_to_ms=exp_to,
            expected_count=expected_count,
            actual_count=len(in_window),
            missing=tuple(missing),
            leading_missing=leading,
            trailing_missing=trailing,
            internal_gaps=internal,
            missing_truncated=truncated,
            complete=(expected_count > 0 and not missing) or vacuous,
            insufficient_history=insufficient,
            rejected_off_grid=rejected_off_grid,
            rejected_duplicates=rejected_duplicates,
            cutoff_clipped=cutoff_clipped,
        )

    def _serve_coverage(
        self, window_kind: str, grid_ms: int, bars: list[Any],
        entry: dict[str, Any] | None, *,
        limit: int | None = None,
        start_ms: int | None = None, end_ms: int | None = None,
        cutoff_ms: int | None, now_ms: int,
    ) -> CoverageReport:
        """Serve-time coverage: expectation w.r.t. the DECISION window."""
        exp_from, exp_to, clipped = self._expected_window(
            window_kind, grid_ms, limit=limit, start_ms=start_ms,
            end_ms=end_ms, cutoff_ms=cutoff_ms, now_ms=now_ms)
        # "nothing expected yet" is decided against NOW (not the cutoff):
        # a window beyond what has closed at now is vacuously complete,
        # while a window emptied by the cutoff is NOT valid coverage
        # (ARCH-04: "empty after cutoff" is never coverage_valid=True).
        now_from, now_to, _ = self._expected_window(
            window_kind, grid_ms, limit=limit, start_ms=start_ms,
            end_ms=end_ms, cutoff_ms=None, now_ms=now_ms)
        vacuous = not (now_from is not None and now_to is not None
                       and now_from <= now_to)
        fill_cov = (entry or {}).get("coverage") or {}
        return self._coverage(
            window_kind, bars, grid_ms, exp_from, exp_to,
            rejected_off_grid=int(fill_cov.get("rejected_off_grid") or 0),
            rejected_duplicates=int(fill_cov.get("rejected_duplicates") or 0),
            cutoff_clipped=clipped, vacuous=vacuous,
        )

    @staticmethod
    def _coverage_field(coverage: CoverageReport, grid_ms: int) -> dict[str, Any]:
        to_close = (coverage.expected_to_ms + grid_ms
                    if coverage.expected_to_ms is not None else None)
        return {
            "window_kind": coverage.window_kind,
            "grid_ms": grid_ms,
            "from_ms": coverage.expected_from_ms,
            "to_ms": to_close,
            "closed_through_ms": to_close,
            "expected_count": coverage.expected_count,
            "actual_count": coverage.actual_count,
            "missing": list(coverage.missing),
            "gaps": list(coverage.missing),       # legacy field name
            "leading_missing": list(coverage.leading_missing),
            "trailing_missing": list(coverage.trailing_missing),
            "internal_gaps": list(coverage.internal_gaps),
            "complete": coverage.complete,
            "coverage_valid": coverage.complete,
            "insufficient_history": coverage.insufficient_history,
            "rejected_off_grid": coverage.rejected_off_grid,
            "rejected_duplicates": coverage.rejected_duplicates,
        }

    @staticmethod
    def _is_fresh(
        entry: dict[str, Any], ttl_s: float | None, immutable_window: bool,
        grid_ms: int | None, now_ms: int,
    ) -> tuple[bool, str]:
        if immutable_window:
            return True, "immutable"
        fetched_ms = int(entry.get("fetched_at_ms") or 0)
        if ttl_s is not None:
            if (now_ms - fetched_ms) / _MS <= float(ttl_s):
                return True, "ttl"
            return False, "ttl_expired"
        # Closed-bar windows expire when the NEXT bar closes.
        closed_through = int(
            (entry.get("coverage") or {}).get("closed_through_ms") or 0)
        if grid_ms and closed_through:
            if now_ms < closed_through + grid_ms:
                return True, "before_next_close"
            return False, "next_bar_closed"
        return False, "no_freshness_basis"

    @staticmethod
    def _passes_cutoff(
        entry: dict[str, Any], cutoff: int | None,
    ) -> bool:
        if cutoff is None:
            return True
        received = int(entry.get("source_received_at_ms") or
                       entry.get("fetched_at_ms") or 0)
        return received <= int(cutoff)

    @staticmethod
    def _row_visible(
        bar: Any, grid_ms: int, cutoff: int | None,
    ) -> bool:
        """PIT row filter: only CLOSED rows whose close <= cutoff are visible.

        Without a cutoff (historical replay without one) the entry content
        is trusted as filled: fills store CLOSED bars only (the forming bar
        lives in the ``forming`` field).
        """
        if cutoff is None:
            return True
        return _bar_close(bar, grid_ms) <= int(cutoff)

    @staticmethod
    def _meta(
        key: str, source: str, entry: dict[str, Any], age_s: float,
        coalesced: bool = False, status: str = STATUS_OK,
        pit_mode: str = PIT_PROSPECTIVE, reason: str = "",
        degraded: bool = False,
    ) -> ServedMeta:
        return ServedMeta(
            key=key, source=source,
            entry_fetched_at_ms=int(entry.get("fetched_at_ms") or 0),
            entry_received_at_ms=int(entry.get("source_received_at_ms") or 0),
            age_s=age_s, status=status,
            logical_request_id=(entry.get("provenance") or {}).get(
                "logical_request_id"),
            coalesced=coalesced,
            pit_mode=pit_mode,
            reason=reason,
            store_write_failed=bool(entry.get("store_write_failed")),
            ownership_lost=bool(entry.get("ownership_lost")),
            degraded=degraded,
        )

    @staticmethod
    def _meta_unavailable(
        key: str, status: str, reason: str, pit_mode: str,
    ) -> ServedMeta:
        return ServedMeta(
            key=key, source="none",
            entry_fetched_at_ms=0, entry_received_at_ms=0,
            age_s=0.0, status=status, reason=reason, pit_mode=pit_mode,
        )
