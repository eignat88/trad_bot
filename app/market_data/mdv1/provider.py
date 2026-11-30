"""MDV1 provider — the shared market-data cache facade.

Issue #343, implementation of the approved ADR (option A) and Data Contract.

Responsibilities (all enforced here):

* **One canonical key per data set** (``contract.make_cache_key``) — shared
  across processes and release trees through the ONE absolute state path.
* **Freshness gates** (Data Contract §3): tickers TTL (8 s), funding TTL
  (3600 s), closed bars immutable but "latest closed" expires when the NEXT
  bar closes.  A stale entry is a MISS — a cache is never a freshness bypass.
* **Closed-only / forming separation** (§5): the forming bar is extracted and
  reported separately (``forming``); it is never served as a closed bar and
  is never persisted into a closed-window entry.
* **No lookahead** (§5): a served row must satisfy ``close_time <= decision
  cutoff`` AND the entry's ``source_received_at <= decision cutoff``.
* **Provenance** (§2): every fill records source/endpoint/request fingerprint,
  ``fetched_at_ms`` (request send), ``source_received_at_ms`` (response
  receipt), ``ret_code`` and ``logical_request_id``.  A cache READ NEVER
  refreshes ``fetched_at`` — age is measured from the original fetch.
* **Single-flight coalescing** (§3): one REST fill per key at a time via the
  cross-process lease; concurrent losers wait for the winner's entry and
  only fall back through ``BybitClient`` (i.e. the GLOBAL RATE LIMITER) when
  the lease expires — never a parallel REST fanout, never a limiter bypass
  on miss, timeout or cache-state corruption.
* **Funding tri-state** (aligned with Issue #341): MISSING/INVALID/API_ERROR
  stay UNKNOWN; a genuine 0.0 is a value; UNKNOWN is never zero-substituted
  and a previous funding period is never served for a newer due period
  (``due_period_ms`` mismatch ⇒ UNKNOWN).

This module performs NO HTTP of its own: every network touch goes through
the injected ``BybitClient`` (retry budget + telemetry + shared limiter).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from app.market_data.mdv1.contract import (
    MDV1_CONTRACT_VERSION,
    WINDOW_CLOSED_LATEST,
    WINDOW_LATEST,
    WINDOW_RANGE,
    WINDOW_SNAPSHOT,
    config_fingerprint,
    latest_spec,
    make_cache_key,
    normalize_interval,
    range_spec,
    entry_checksum,
)
from app.market_data.mdv1.lease import SingleFlightLease
from app.market_data.mdv1.metrics import Metrics
from app.market_data.mdv1.store import MarketDataStore, StoreConfig

# Funding tri-state statuses (Issue #304/#341 vocabulary).
FUNDING_OK = "OK"
FUNDING_MISSING = "MISSING"      # not yet published for the due period
FUNDING_INVALID = "INVALID"      # unusable payload
FUNDING_API_ERROR = "API_ERROR"  # transport/API failure

_MS = 1000.0


class ClientProtocol(Protocol):
    """The subset of ``BybitClient`` the cache needs (structural typing)."""

    def get_klines(self, symbol: str, interval: str = "5", limit: int = 200) -> list: ...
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
    """Provenance of one served payload (contract §2)."""
    key: str
    source: str                  # "cache" | "rest"
    entry_fetched_at_ms: int     # NEVER refreshed on a cache read
    entry_received_at_ms: int    # source_received_at_ms
    age_s: float
    status: str                  # "ok" | "unknown"
    logical_request_id: str | None = None
    coalesced: bool = False


@dataclass(frozen=True)
class KlineResult:
    bars: list[Any]              # CLOSED bars only (Candle-compatible tuples)
    forming: Any | None          # the forming bar, separated (or None)
    gaps: list[int]              # missing open timestamps (range windows)
    meta: ServedMeta

    @property
    def coverage_valid(self) -> bool:
        return not self.gaps


@dataclass(frozen=True)
class FundingResult:
    rate_percent: float | None   # None == UNKNOWN (never fabricated zero)
    status: str                  # FUNDING_OK / _MISSING / _INVALID / _API_ERROR
    period_ms: int | None        # confirmed funding instant, if known
    observed_at_ms: int          # observation time (never refreshed on read)
    meta: ServedMeta


def _bar_open(bar: Any) -> int:
    return int(bar[0])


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

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------
    def get_tickers(
        self, category: str = "linear", *, decision_cutoff_ms: int | None = None,
    ) -> tuple[list[dict[str, Any]], ServedMeta]:
        """Whole-market tickers, TTL ≤ 10 s (contract §3)."""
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
    ) -> KlineResult:
        """Last ``limit`` CLOSED bars (contract §5: closed-only).

        The forming bar is fetched as part of the response but extracted and
        returned separately (``forming``) — it is NEVER mixed into ``bars``
        and never persisted inside a closed-window entry.
        """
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
        )
        bars = [b for b in ((entry or {}).get("payload") or [])
                if self._row_visible(b, grid_ms, decision_cutoff_ms)]
        forming = (entry or {}).get("forming")
        if forming is not None and \
                not self._row_visible(forming, grid_ms, decision_cutoff_ms):
            forming = None
        if not include_forming:
            forming = None
        gaps = list((entry or {}).get("coverage", {}).get("gaps") or [])
        return KlineResult(bars=bars, forming=forming, gaps=gaps, meta=meta)

    def get_klines_range_closed(
        self,
        symbol: str,
        interval: str,
        start_ms: int,
        end_ms: int,
        *,
        decision_cutoff_ms: int | None = None,
    ) -> KlineResult:
        """Immutable historical window of CLOSED bars (contract §5).

        Fail-closed: the underlying range fetch raises on transport errors
        and never fabricates gaps; gaps found in the payload are RECORDED
        (``coverage.gaps``) and reported — never filled.
        """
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
        )
        # PIT rule for historical windows: a row is visible iff its CLOSE
        # TIME is <= the decision cutoff (rows are historical; the fetch
        # wall-clock is meaningless for them).
        bars = [b for b in ((entry or {}).get("payload") or [])
                if self._row_visible(b, grid_ms, decision_cutoff_ms)]
        gaps = list((entry or {}).get("coverage", {}).get("gaps") or [])
        return KlineResult(bars=bars, forming=None, gaps=gaps, meta=meta)

    def get_funding(
        self,
        symbol: str,
        *,
        due_period_ms: int | None = None,
        decision_cutoff_ms: int | None = None,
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
            status="ok" if status == FUNDING_OK and rate is not None else "unknown",
            logical_request_id=meta.logical_request_id,
            coalesced=meta.coalesced,
        )
        return FundingResult(
            rate_percent=rate, status=status,
            period_ms=period_ms, observed_at_ms=observed, meta=served_meta,
        )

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
    ) -> tuple[dict[str, Any] | None, ServedMeta]:
        now_ms = self._now_ms()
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
        if entry is not None:
            if not immutable_window and \
                    not self._passes_cutoff(entry, decision_cutoff_ms):
                # Live data received after the decision cutoff can never be
                # used (historical range windows are filtered ROW-wise).
                self.metrics.incr("mdc_stale_reject_total")
                entry = None
        if entry is not None:
            self.metrics.incr("mdc_hit_total")
            age_s = max(0.0, (now_ms - int(entry["fetched_at_ms"])) / _MS)
            self.metrics.observe_ms("mdc_freshness_age_ms", age_s * _MS)
            # READ NEVER REFRESHES fetched_at / observed_at (contract §2).
            return entry, self._meta(key, "cache", entry, age_s)

        # ---- miss: single-flight fill --------------------------------
        self.metrics.incr("mdc_miss_total")
        wait_start = self._clock()
        acquired = self._lease.acquire(key)
        if acquired is None:
            self.metrics.incr("mdc_coalesced_total")
            entry = self._wait_for_winner(key, ttl_s, immutable_window,
                                          grid_ms, decision_cutoff_ms)
            if entry is not None:
                waited_ms = (self._clock() - wait_start) * _MS
                self.metrics.observe_ms("mdc_lease_wait_ms", waited_ms)
                age_s = max(0.0, (now_ms - int(entry["fetched_at_ms"])) / _MS)
                return entry, self._meta(key, "cache", entry, age_s,
                                         coalesced=True)
            # Lease expired/holder dead: exactly ONE bounded fallback, still
            # through BybitClient == through the shared limiter. Never more.
            entry = self._do_fill(key, endpoint, fill, decision_cutoff_ms)
            age_s = max(0.0, (self._now_ms() - int(entry["fetched_at_ms"])) / _MS)
            return entry, self._meta(key, "rest", entry, age_s)
        try:
            entry = self._do_fill(key, endpoint, fill, decision_cutoff_ms)
        finally:
            self._lease.release(key)
        if not immutable_window and \
                not self._passes_cutoff(entry, decision_cutoff_ms):
            # The fill completed AFTER the decision cutoff: it is stored for
            # later decisions, but THIS decision must not see it.
            self.metrics.incr("mdc_stale_reject_total")
            age_s = max(0.0, (self._now_ms() - int(entry["fetched_at_ms"])) / _MS)
            return None, self._meta(key, "rest", entry, age_s, status="late")
        age_s = max(0.0, (self._now_ms() - int(entry["fetched_at_ms"])) / _MS)
        return entry, self._meta(key, "rest", entry, age_s)

    def _wait_for_winner(
        self, key: str, ttl_s: float | None, immutable_window: bool,
        grid_ms: int | None, decision_cutoff_ms: int | None,
    ) -> dict[str, Any] | None:
        deadline = self._clock() + self._cfg.max_wait_s
        while self._clock() < deadline:
            entry, reason = self._store.read_with_reason(key)
            if reason == "ok" and entry is not None:
                fresh, _ = self._is_fresh(entry, ttl_s, immutable_window,
                                          grid_ms, self._now_ms())
                if fresh and self._passes_cutoff(entry, decision_cutoff_ms):
                    return entry
            if self._lease.holder(key) is None:
                return None  # winner died / released without writing
            time.sleep(0.02)
        return None

    def _do_fill(
        self, key: str, endpoint: str,
        fill: Callable[[], dict[str, Any]],
        decision_cutoff_ms: int | None,
    ) -> dict[str, Any]:
        """Run the fill through BybitClient and persist the entry."""
        self.metrics.incr("mdc_fallback_rest_total")
        logical_id = f"mdv1-{uuid.uuid4().hex[:12]}"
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
            },
            **{k: v for k, v in payload.items()
               if k not in ("ret_code", "key")},
        }
        if decision_cutoff_ms is not None and \
                received_at > int(decision_cutoff_ms):
            self.metrics.incr("mdc_stale_reject_total")
            self.metrics.journal(
                "MDC_CUTOFF_REJECT_V1", key=key,
                source_received_at_ms=received_at,
                decision_cutoff_ms=int(decision_cutoff_ms),
            )
        self._store.write(key, entry)
        self.metrics.journal(
            "MDC_FILL_V1", key=key, endpoint=endpoint,
            logical_request_id=logical_id, source_received_at_ms=received_at,
        )
        return entry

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
        raw = self._client.get_klines(symbol, interval=iv, limit=limit + 1)
        now_ms = self._now_ms()
        closed, forming = self._split_closed(raw, grid_ms, now_ms)
        closed = closed[-limit:]
        gaps = self._find_gaps(closed, grid_ms) if closed else []
        if gaps or forming is not None:
            pass  # gaps recorded below; forming separation counted
        if forming is not None:
            self.metrics.incr("mdc_forming_separated_total")
        if gaps:
            self.metrics.incr("mdc_coverage_invalid_total")
        return {
            "payload": [list(b) for b in closed],
            "forming": list(forming) if forming is not None else None,
            "coverage": {
                "window_kind": window_kind,
                "grid_ms": grid_ms,
                "from_ms": _bar_open(closed[0]) if closed else None,
                "to_ms": (_bar_open(closed[-1]) + grid_ms) if closed else None,
                "closed_through_ms": (_bar_open(closed[-1]) + grid_ms)
                if closed else None,
                "gaps": gaps,
            },
        }

    def _fill_range(
        self, symbol: str, iv: str, start_ms: int, end_ms: int, grid_ms: int,
    ) -> dict[str, Any]:
        fetcher = getattr(self._client, "get_klines_range", None)
        if fetcher is None:
            raise RuntimeError("client has no get_klines_range; range "
                               "windows are fail-closed")
        raw = fetcher(symbol, interval=iv, start_ms=start_ms, end_ms=end_ms)
        now_ms = self._now_ms()
        closed, forming = self._split_closed(raw, grid_ms, now_ms)
        # Gap expectation covers only CLOSED grid positions: a bar that has
        # not closed yet is not a gap.
        last_closed_open = ((now_ms - grid_ms) // grid_ms) * grid_ms
        exp_to = min((end_ms // grid_ms) * grid_ms, last_closed_open)
        exp_from = -(-start_ms // grid_ms) * grid_ms
        gaps = self._find_gaps(closed, grid_ms,
                               expected_from=exp_from, expected_to=exp_to) \
            if closed or exp_from <= exp_to else []
        if gaps:
            self.metrics.incr("mdc_coverage_invalid_total")
        return {
            "payload": [list(b) for b in closed],
            "forming": list(forming) if forming is not None else None,
            "coverage": {
                "window_kind": WINDOW_RANGE,
                "grid_ms": grid_ms,
                "from_ms": start_ms,
                "to_ms": end_ms,
                "closed_through_ms": (_bar_open(closed[-1]) + grid_ms)
                if closed else None,
                "gaps": gaps,
            },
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
    ) -> tuple[list[Any], Any | None]:
        """Split raw bars into CLOSED bars and the single forming bar.

        A bar is closed iff ``open_time + grid <= now``.  Off-grid or
        duplicate bars are rejected (never synthesised).
        """
        seen: set[int] = set()
        closed: list[Any] = []
        forming: Any | None = None
        for bar in bars:
            open_ts = _bar_open(bar)
            if open_ts % grid_ms != 0:
                continue  # off-grid: REJECT
            if open_ts in seen:
                continue  # duplicate: REJECT
            seen.add(open_ts)
            if _bar_close(bar, grid_ms) <= now_ms:
                closed.append(bar)
            else:
                forming = bar        # last wins; only ONE bar can be forming
        closed.sort(key=_bar_open)
        return closed, forming

    @staticmethod
    def _find_gaps(
        bars: list[Any], grid_ms: int,
        expected_from: int | None = None, expected_to: int | None = None,
    ) -> list[int]:
        """Missing grid positions.  Bar opens live on the ABSOLUTE grid."""
        if not bars:
            return []
        have = {_bar_open(b) for b in bars}
        opens = sorted(have)
        if expected_from is not None:
            first = -(-int(expected_from) // grid_ms) * grid_ms  # ceil-align
        else:
            first = opens[0]
        if expected_to is not None:
            last = (int(expected_to) // grid_ms) * grid_ms      # floor-align
        else:
            last = opens[-1]
        gaps: list[int] = []
        ts = first
        while ts <= last:
            if ts not in have:
                gaps.append(ts)
            ts += grid_ms
        return gaps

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
        entry: dict[str, Any], decision_cutoff_ms: int | None,
    ) -> bool:
        if decision_cutoff_ms is None:
            return True
        received = int(entry.get("source_received_at_ms") or
                       entry.get("fetched_at_ms") or 0)
        return received <= int(decision_cutoff_ms)

    @staticmethod
    def _row_visible(
        bar: Any, grid_ms: int, decision_cutoff_ms: int | None,
    ) -> bool:
        """PIT row filter: only CLOSED rows whose close <= cutoff are visible.

        Without a cutoff the entry content is trusted as filled: fills store
        CLOSED bars only (the forming bar lives in the ``forming`` field).
        """
        if decision_cutoff_ms is None:
            return True
        return _bar_close(bar, grid_ms) <= int(decision_cutoff_ms)

    @staticmethod
    def _meta(
        key: str, source: str, entry: dict[str, Any], age_s: float,
        coalesced: bool = False, status: str = "ok",
    ) -> ServedMeta:
        return ServedMeta(
            key=key, source=source,
            entry_fetched_at_ms=int(entry.get("fetched_at_ms") or 0),
            entry_received_at_ms=int(entry.get("source_received_at_ms") or 0),
            age_s=age_s, status=status,
            logical_request_id=(entry.get("provenance") or {}).get(
                "logical_request_id"),
            coalesced=coalesced,
        )
