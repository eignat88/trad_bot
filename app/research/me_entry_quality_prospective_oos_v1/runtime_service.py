"""The long-running runtime service for the prospective OOS.

One service owns four fully isolated variant runtimes (A/C/J/K) over the ONE
shared PRE_FILTER_SOURCE stream.  Per cycle it:

1. pulls + captures + persists source events (ALWAYS — capture is
   prospective evidence and runs even while the experiment is DISABLED);
2. processes the per-variant pending-event queue (RETRY_UNTIL_TTL) — the
   TTL expiry sweep is part of this step: a pending event past its TTL is
   disposed of by the frozen admission guard order;
3. evaluates exits on the ``STOP_FIRST`` ladder and terminal closes
   (incl. the max-hold deadline);
4. settles funding on the quantity outstanding at each funding instant
   (never twice: ``funding_periods_charged`` is durable);
5. persists EVERY decision (one transaction per source-event decision);
6. reports health.

ACTIVATION GUARD — the experiment ships ``DISABLED``.  When the activation
record is not ``ACTIVE`` the service performs NO admission and opens NO
position; it may only capture source events and report health.  Nothing in
this module can change the activation record: activation is an
administrative act outside the runtime contour.

Restart recovery (:meth:`RuntimeService.recover`) rebuilds each
``VariantState`` from the persisted ledgers WITHOUT re-booking fees or
funding: the cash balance, the funding period counters and every decision
attempt number are read back, never recomputed forward.

Market data is injected through a pluggable provider
(:class:`PriceFundingProvider`); :class:`InMemoryMarketFeed` and
:class:`JsonlMarketFeed` are the two shipped bindings.  This module never
imports the live trading / gate / execution code paths.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from .constants import (
    ACTIVATION_DEFAULT,
    CAPACITY_OPEN_POSITIONS,
    EXPERIMENT_ID,
    IMPLEMENTATION_REVISION,
    OBSERVATION_MAX_BYTES,
    SOURCE_CAPTURE_DEGRADED,
    SOURCE_CAPTURE_FAILED,
    SOURCE_CAPTURE_HEALTHY,
    SOURCE_CAPTURE_WAITING,
    SYMBOL_COOLDOWN_HOURS,
    VARIANT_IDS,
)
from .features import (
    Candle,
    FeatureEngine,
    FeatureValue,
    SOURCE_MISSING,
    SOURCE_OK,
)
from .decision_index import PersistedDecisionIndex
from .observation_capture import ObservationCapture
from .persistence import (
    Repository,
    event_state_for_decision,
    funding_settlement_observation,
)
from .protocol import protocol_fingerprint
from .runtime import (
    AdmissionRecord,
    CloseLeg,
    Position,
    ProspectiveVariantRuntime,
    STATUS_CLOSED,
    STATUS_OPEN,
    VariantState,
)
from .source import SourceCaptureStore
from .source_integration import SourcePipeline, UpstreamSourceAdapter

MINUTE_MS = 60_000

logger = logging.getLogger(__name__)

#: TIMEOUT price rule (п.5): a decision made within this many seconds of the
#: deadline fills at the live observed quote (the working contour's own
#: behaviour); after a longer lag the newest quote observed at-or-before the
#: deadline is required (PIT), and without one the outcome is DEFERRED.
TIMEOUT_QUOTE_LAG_LIMIT_S = 180.0

#: Missing-range fetch budget per position per cycle (п.4.6/п.4.12): the
#: rest of a long gap is retried in later cycles instead of hammering the
#: shared rate-limited API in one cycle.
WALK_FETCH_BUDGET_PER_CYCLE = 8


# ---------------------------------------------------------------------------
# Pluggable price / funding provider + market feeds
# ---------------------------------------------------------------------------

class PriceFundingProvider(Protocol):
    """Point-in-time price / funding observations for one symbol."""

    def observed_price(self, symbol: str, at_ms: int) -> FeatureValue: ...
    def funding_rate_at(self, symbol: str, at_ms: int) -> FeatureValue: ...
    def last_closed_1m(self, symbol: str, at_ms: int) -> FeatureValue: ...
    def candle_1m_at(self, symbol: str, open_ms: int) -> FeatureValue: ...


class InMemoryMarketFeed:
    """``MarketFeed`` backed by an injected provider (or in-memory tapes).

    ``prices`` maps a symbol to an ascending ``(ms, price)`` tape; the
    observation at ``at_ms`` is the LAST tape point at-or-before ``at_ms``
    (point-in-time: a future point is never returned).  ``funding_rate`` is
    a scalar rate (percent) or ``None`` for UNKNOWN (never zero-filled).
    """

    def __init__(self, *, provider: PriceFundingProvider | None = None,
                 prices: Mapping[str, Sequence[tuple[int, float]]] | None = None,
                 funding_rate: float | None = 0.01,
                 candle_source: Any | None = None):
        self.provider = provider
        self.prices = {k: sorted(v) for k, v in (prices or {}).items()}
        self.funding_rate = funding_rate
        self.candle_source = candle_source

    # -- provider-backed lookups ----------------------------------------
    def observed_price(self, symbol: str, at_ms: int) -> FeatureValue:
        if self.provider is not None:
            return self.provider.observed_price(symbol, at_ms)
        tape = self.prices.get(symbol, ())
        usable = [(ms, px) for ms, px in tape if ms <= at_ms]
        if not usable:
            return FeatureValue(None, SOURCE_MISSING)
        return FeatureValue(usable[-1][1], SOURCE_OK)

    def funding_rate_at(self, symbol: str, at_ms: int) -> FeatureValue:
        if self.provider is not None:
            return self.provider.funding_rate_at(symbol, at_ms)
        if self.funding_rate is None:
            return FeatureValue(None, SOURCE_MISSING)
        return FeatureValue(self.funding_rate, SOURCE_OK)

    def last_closed_1m(self, symbol: str, at_ms: int) -> FeatureValue:
        if self.provider is not None:
            return self.provider.last_closed_1m(symbol, at_ms)
        close_ms = (at_ms // MINUTE_MS) * MINUTE_MS
        return self.candle_1m_at(symbol, close_ms - MINUTE_MS)

    def candle_1m_at(self, symbol: str, open_ms: int) -> FeatureValue:
        if self.provider is not None:
            return self.provider.candle_1m_at(symbol, open_ms)
        if self.candle_source is not None:
            rows = self.candle_source.closed_1m(symbol, open_ms + MINUTE_MS, 1)
            if rows:
                return FeatureValue(rows[-1].close, SOURCE_OK)
        return FeatureValue(None, SOURCE_MISSING)

    # -- CandleSource surface (feature engine) --------------------------
    def closed_1m(self, symbol: str, end_ms: int, count: int):
        if self.candle_source is None:
            return []
        return self.candle_source.closed_1m(symbol, end_ms, count)

    def coverage(self, symbol: str) -> dict[str, Any]:
        if self.candle_source is None:
            return {"symbol": symbol, "rows": 0}
        return self.candle_source.coverage(symbol)

    def bar_1m_at(self, symbol: str, open_ms: int) -> Candle | None:
        """Optional: the fully closed 1m bar (for exit high/low widening)."""
        if self.candle_source is None:
            return None
        rows = self.candle_source.closed_1m(symbol, open_ms + MINUTE_MS, 1)
        return rows[-1] if rows else None


class JsonlMarketFeed:
    """Rolling JSONL market-observation feed (point-in-time).

    Each line: ``{"ts_ms", "symbol", "price", "funding_rate", "open",
    "high", "low", "close", "volume", "turnover"}``.  A lookup at ``at_ms``
    returns the LAST observation at-or-before ``at_ms`` — never a future
    value, never a zero-filled gap (a gap is ``SOURCE_MISSING``).
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _rows(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue        # torn trailing line: not an observation
            if isinstance(row, dict) and row.get("ts_ms") is not None:
                out.append(row)
        out.sort(key=lambda r: int(r["ts_ms"]))
        return out

    def _at_or_before(self, symbol: str, at_ms: int) -> dict[str, Any] | None:
        best = None
        for row in self._rows():
            if row.get("symbol") == symbol and int(row["ts_ms"]) <= at_ms:
                best = row
        return best

    def observed_price(self, symbol: str, at_ms: int) -> FeatureValue:
        row = self._at_or_before(symbol, at_ms)
        price = (row or {}).get("price")
        return FeatureValue(float(price), SOURCE_OK) if price is not None \
            else FeatureValue(None, SOURCE_MISSING)

    def funding_rate_at(self, symbol: str, at_ms: int) -> FeatureValue:
        row = self._at_or_before(symbol, at_ms)
        rate = (row or {}).get("funding_rate")
        return FeatureValue(float(rate), SOURCE_OK) if rate is not None \
            else FeatureValue(None, SOURCE_MISSING)

    def _candle_rows(self, symbol: str) -> list[dict[str, Any]]:
        return [r for r in self._rows()
                if r.get("symbol") == symbol and r.get("close") is not None]

    def closed_1m(self, symbol: str, end_ms: int, count: int):
        rows = [r for r in self._candle_rows(symbol)
                if int(r["ts_ms"]) + MINUTE_MS <= end_ms]
        return [
            Candle(open_ms=int(r["ts_ms"]), open=float(r.get("open", r["close"])),
                   high=float(r.get("high", r["close"])),
                   low=float(r.get("low", r["close"])),
                   close=float(r["close"]),
                   volume=float(r.get("volume", 0.0) or 0.0),
                   turnover=float(r.get("turnover", 0.0) or 0.0))
            for r in rows[-count:]
        ]

    def coverage(self, symbol: str) -> dict[str, Any]:
        rows = self._candle_rows(symbol)
        return {
            "symbol": symbol, "rows": len(rows),
            "first_ms": int(rows[0]["ts_ms"]) if rows else None,
            "last_ms": int(rows[-1]["ts_ms"]) if rows else None,
        }

    def last_closed_1m(self, symbol: str, at_ms: int) -> FeatureValue:
        rows = self.closed_1m(symbol, at_ms, 1)
        return FeatureValue(rows[-1].close, SOURCE_OK) if rows \
            else FeatureValue(None, SOURCE_MISSING)

    def candle_1m_at(self, symbol: str, open_ms: int) -> FeatureValue:
        for row in self._candle_rows(symbol):
            if int(row["ts_ms"]) == open_ms:
                return FeatureValue(float(row["close"]), SOURCE_OK)
        return FeatureValue(None, SOURCE_MISSING)

    def bar_1m_at(self, symbol: str, open_ms: int) -> Candle | None:
        rows = self.closed_1m(symbol, open_ms + MINUTE_MS, 1)
        return rows[-1] if rows else None


# ---------------------------------------------------------------------------
# Runtime service
# ---------------------------------------------------------------------------

def _accepts_now(fn: Any) -> bool:
    """True when ``fn`` accepts a ``now`` keyword (shared-fetch timestamp)."""
    try:
        import inspect
        return "now" in inspect.signature(fn).parameters
    except (TypeError, ValueError):  # pragma: no cover - C callables
        return False


class RuntimeService:
    """Runnable research runtime: capture + admission + exits + persistence."""

    RECENT_DECISIONS_LIMIT = 1024

    def __init__(self, *, adapter: UpstreamSourceAdapter,
                 market_feed: Any,
                 repository: Repository | None = None,
                 candle_source: Any | None = None,
                 prospective_start: dt.datetime | None = None,
                 freeze_ts: dt.datetime | None = None,
                 now_fn: Callable[[], dt.datetime] | None = None,
                 activation_fn: Callable[[], tuple[str, dt.datetime | None]] | None = None,
                 variant_ids: Sequence[str] = VARIANT_IDS,
                 protocol_fingerprint: str | None = None,
                 max_open: int = CAPACITY_OPEN_POSITIONS,
                 cooldown_hours: float = SYMBOL_COOLDOWN_HOURS,
                 pending_retry_seconds: float = 60.0):
        self.repository = repository
        self.market_feed = market_feed
        self.candle_source = candle_source or market_feed
        #: Explicit prospective boundary, or None — in which case the DURABLE
        #: activation ``freeze_ts`` is the boundary.  NEVER ``now()`` (the
        #: Issue #359 drift).
        self.prospective_start = prospective_start
        self.freeze_ts = freeze_ts
        self.now_fn = now_fn or (lambda: dt.datetime.now(dt.timezone.utc))
        self.activation_fn = activation_fn
        self.variant_ids = tuple(variant_ids)
        self.fingerprint = protocol_fingerprint or protocol_fingerprint_module()
        self.max_open = max_open
        self.cooldown_hours = cooldown_hours
        self.pending_retry_seconds = float(pending_retry_seconds)

        self.capture = SourceCaptureStore(prospective_start=prospective_start)
        self.features = FeatureEngine(self.candle_source)
        self.observation_capture = ObservationCapture(
            self.fingerprint,
            max_rows=1024,
            max_failures=128,
        )
        self.runtimes: dict[str, ProspectiveVariantRuntime] = {}
        self.pipeline = SourcePipeline(
            adapter=adapter, store=self.capture, runtimes=self.runtimes,
            repository=repository, prospective_start=prospective_start,
            freeze_ts=freeze_ts, variant_ids=self.variant_ids)
        self._persisted_decisions = PersistedDecisionIndex()
        self._evicted_decision_counts: dict[str, int] = {}
        self._last_attempt_at: dict[tuple[str, str], dt.datetime] = {}
        #: Exit-evaluation cursor per position: the close_ms of the newest
        #: 1m bar already walked through the STOP_FIRST ladder (Issue #359 —
        #: several candles may elapse between two service cycles).
        self._exit_bar_ms: dict[str, int] = {}   # legacy in-memory probe only
        # -- exit-path integrity (Issue #359 follow-up) --------------------
        # gap taxonomy (п.4.10): TEMPORARY -> RECOVERED / UNRESOLVED
        self._exit_gaps: dict[str, dict[str, Any]] = {}
        self._gap_counters: dict[str, int] = {
            "temporary": 0, "recovered": 0, "unresolved": 0,
        }
        self.last_cycle: dict[str, Any] | None = None
        self.cycle_count = 0
        if self.freeze_ts is None:
            # Resolve the DURABLE activation freeze right away: it is the
            # prospective boundary until explicitly overridden (Issue #359).
            _status, freeze = self.activation_state()
            if freeze is not None:
                self.freeze_ts = freeze
                self.pipeline.freeze_ts = freeze
        self._register_runtime_run()

    def _register_runtime_run(self) -> None:
        """One durable ``runtime_run`` row per PROCESS start (Issue #359 §7).

        Carries the implementation revision and the fix deployment timestamp
        and feeds the "runtime restart count" metric.  Best-effort: a
        repository failure must never keep the research runtime from
        starting — it is surfaced through the health report instead.
        """
        self.run_key = f"run-{uuid.uuid4().hex}"
        self.run_registered = False
        if self.repository is None:
            return
        try:
            started_at = self.now_fn()
            self.repository.register_runtime_run(
                run_key=self.run_key, started_at=started_at,
                implementation_revision=IMPLEMENTATION_REVISION,
                detail={"protocol_fingerprint": self.fingerprint,
                        "experiment_id": EXPERIMENT_ID})
            self.run_registered = True
            self.run_started_at = started_at
        except Exception as exc:  # noqa: BLE001
            self.run_registration_error = f"{type(exc).__name__}: {exc}"

    # -- activation guard ------------------------------------------------
    def activation_state(self) -> tuple[str, dt.datetime | None]:
        if self.activation_fn is not None:
            return self.activation_fn()
        if self.repository is not None:
            try:
                with self.repository.readonly() as ro:
                    row = ro.activation_row()
                if row is None:
                    return (ACTIVATION_DEFAULT, None)
                freeze = row.get("freeze_ts")
                return (str(row.get("status") or ACTIVATION_DEFAULT),
                        freeze if isinstance(freeze, dt.datetime) else None)
            except Exception:  # noqa: BLE001
                # Fail CLOSED: an unreachable activation record is NOT ACTIVE.
                return (ACTIVATION_DEFAULT, None)
        return (ACTIVATION_DEFAULT, None)

    def _active(self) -> bool:
        return self.activation_state()[0] == "ACTIVE"

    # -- restart recovery ------------------------------------------------
    def recover(self, now: dt.datetime | None = None) -> dict[str, Any]:
        """Rebuild every ``VariantState`` from the ledgers.

        No fee, slippage or funding is booked here: balances and funding
        period counters are read back exactly as persisted, so recovery is
        idempotent and can never double-book.
        """
        now = now or self.now_fn()
        summary: dict[str, Any] = {}
        for vid in self.variant_ids:
            rt = ProspectiveVariantRuntime(
                vid, self.market_feed, self.features, as_of=now,
                protocol_fingerprint=self.fingerprint,
                max_open=self.max_open, cooldown_hours=self.cooldown_hours)
            compact_total = None

            if self.repository is not None:
                compact_loader = getattr(
                    self.repository,
                    "load_variant_state_compact",
                    None,
                )

                if compact_loader is not None:
                    rt.state, compact_total = compact_loader(
                        vid,
                        recent_limit=self.RECENT_DECISIONS_LIMIT,
                        persisted_index=self._persisted_decisions,
                    )
                else:
                    rt.state = self.repository.load_variant_state(vid)

            self.runtimes[vid] = rt
            state = rt.state
            # RC3 repair (ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1):
            # every decision restored from the ledger is ALREADY durable —
            # seeding the idempotency set here stops the first post-restart
            # cycle from replaying historical economic entries (which used
            # to re-record a duplicate ENTRY_DECISION observation for every
            # historically ENTERED event).
            for rec in state.decisions:
                self._persisted_decisions.add(
                    (vid, rec.source_event_key, rec.attempt_no))
            self._evicted_decision_counts[vid] = (
                compact_total - len(state.decisions)
                if compact_total is not None else 0
            )
            self._compact_committed_decisions(rt)

            summary[vid] = {
                "balance": state.balance,
                "positions": len(state.positions),
                "open_positions": state.open_count(),
                "pending": len(state.pending),
                "terminal": len(state.terminal),
                "attempts": dict(state.attempts),
                "funding_periods_charged": {
                    p.position_key: p.funding_periods_charged
                    for p in state.positions},
            }
        self.pipeline.runtimes = self.runtimes
        return summary

    # -- persistence of every decision ----------------------------------
    def _persist_decision(self, rt: ProspectiveVariantRuntime,
                          rec: AdmissionRecord, now: dt.datetime) -> None:
        ident = (rt.spec.variant_id, rec.source_event_key, rec.attempt_no)
        if ident in self._persisted_decisions:
            return
        self._last_attempt_at[(rt.spec.variant_id, rec.source_event_key)] = \
            rec.decided_at
        if self.repository is not None:
            # RC3 repair (ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1):
            # only a FIRST-TIME, non-redelivery ENTERED record is an
            # ECONOMIC entry.  A terminal redelivery (status_reason
            # ALREADY_TERMINAL) and a replay after an ambiguous commit both
            # find the position already in the ledger — insert_position
            # returns False — so the balance advance and the immutable
            # ENTRY_DECISION observation are written exactly once, atomically
            # with the position itself.
            redelivered = rec.status_reason == "ALREADY_TERMINAL"
            pos = None
            if rec.status == "ENTERED" and not redelivered:
                pos = self._position_for(rt, rec.source_event_key)
            # Build the entry evidence BEFORE the transaction (review D-2):
            # the feed / point-in-time lookups must not hold the entry
            # transaction open.  The INSERT stays inside the transaction,
            # gated on a genuinely new position — a replay may append a
            # phantom in-memory capture row, but never a second durable
            # observation, balance write or position.
            obs = self._build_entry_observation(rt, pos, rec, now) \
                if pos is not None else None
            with self.repository.transaction():
                self.repository.insert_admission_decision(rec)
                if rec.feature_snapshot is not None:
                    self.repository.insert_feature_snapshot(
                        rec.feature_snapshot,
                        source_event_key=rec.source_event_key,
                        variant_id=rt.spec.variant_id)
                self.repository.upsert_event_state(
                    rt.spec.variant_id, rec.source_event_key,
                    event_state_for_decision(rec.status, rec.status_reason),
                    rec.attempt_no)
                if pos is not None:
                    is_new = self.repository.insert_position(pos)
                    if is_new:
                        # crash-window repair: balance advance + entry
                        # evidence commit IN THE SAME TRANSACTION as the
                        # position — no partial economic entry can ever be
                        # observed by recovery.
                        self.repository.upsert_virtual_balance(
                            rt.spec.variant_id, rt.state.balance, now)
                        self.repository.insert_execution_observation(obs)
        self._persisted_decisions.add(ident)

    @staticmethod
    def _position_for(rt: ProspectiveVariantRuntime,
                      source_event_key: str) -> Position | None:
        for pos in reversed(rt.state.positions):
            if pos.source_event_key == source_event_key:
                return pos
        return None

    def _build_entry_observation(self, rt: ProspectiveVariantRuntime,
                                 pos: Position, rec: AdmissionRecord,
                                 now: dt.datetime):
        """Build the immutable ENTRY_DECISION evidence for a NEW entry.

        Built BEFORE the entry transaction (review D-2: no feed I/O while a
        transaction is open); the caller INSERTs it inside the transaction,
        only when the position row was just created (exactly-once), so the
        evidence commits atomically with the position and the balance
        (RC3 repair).
        """
        quote = self.market_feed.observed_price(pos.symbol, rec.decision_time_ms)
        funding = self.market_feed.funding_rate_at(pos.symbol, rec.decision_time_ms)
        # Issue #359 PIT: record the ACTUAL receipt/observation times of the
        # market data used — never the decision time as a receipt time.
        # ``decision_at`` remains the real decision instant (``now``).
        prov: dict[str, Any] = {}
        get_obs = getattr(self.market_feed, "last_observation", None)
        if get_obs is not None:
            prov = get_obs(pos.symbol) or {}
        observed_at = prov.get("observed_at") or now
        received_at = prov.get("received_at") or observed_at
        fund_prov: dict[str, Any] = {}
        get_fund = getattr(self.market_feed, "last_funding_observation", None)
        if get_fund is not None:
            fund_prov = get_fund(pos.symbol) or {}
        funding_observed_at = fund_prov.get("observed_at") or (
            now if funding.usable else None)
        source_coverage = {
            "kind": "ENTRY_DECISION",
            "provider": prov.get("provider"),
            "source_quality": prov.get("source_quality"),
            "source_ts": prov.get("source_ts"),
            "cache_identity": prov.get("cache_identity"),
            "funding_source_ts": fund_prov.get("funding_ts_ms"),
            "observation_age_s": (now - observed_at).total_seconds()
            if isinstance(observed_at, dt.datetime) else None,
            "quote_status": quote.status,
            "funding_status": funding.status,
        }
        obs = self.observation_capture.record_decision_input(
            execution_cycle_id=f"entry:{pos.position_key}",
            observed_at=observed_at, received_at=received_at, decision_at=now,
            symbol=pos.symbol, observed_market_price=pos.entry_market_price,
            mark_price=(quote.value if quote.usable else None),
            price_source=pos.entry_price_source,
            source_coverage=source_coverage,
            funding_rate=(funding.value if funding.usable else None),
            funding_observed_at=funding_observed_at,
            source_event_key=pos.source_event_key,
            position_key=pos.position_key, variant_id=rt.spec.variant_id)
        return obs

    def _persist_feed_health(self, symbols: Sequence[str],
                             now: dt.datetime) -> None:
        """One append-only MARKET_FEED_HEALTH row per symbol per cycle.

        Feeds the Grafana "Market Feed Health" section (Issue #359 п.9),
        kept SEPARATE from Source Capture Health: captured signals never
        imply trading readiness.  Best-effort research capture — it never
        gates anything and never disturbs the trading contour.
        """
        if self.repository is None or not symbols:
            return
        feed = self.market_feed
        provider = getattr(feed, "provider_name", feed.__class__.__name__)
        at_ms = int(now.timestamp() * 1000)
        for symbol in symbols:
            price = (feed.observed_price(symbol, at_ms)
                     if hasattr(feed, "observed_price") else None)
            funding = (feed.funding_rate_at(symbol, at_ms)
                       if hasattr(feed, "funding_rate_at") else None)
            cov = feed.coverage(symbol) if hasattr(feed, "coverage") else {}
            diag = feed.diagnostics() if hasattr(feed, "diagnostics") else {}
            status_fn = getattr(feed, "health_status", None)
            status = ((status_fn(now) if _accepts_now(status_fn) else status_fn())
                      if status_fn is not None else None)
            prov = {}
            get_obs = getattr(feed, "last_observation", None)
            if get_obs is not None:
                prov = get_obs(symbol) or {}
            obs = self.observation_capture.record_decision_input(
                execution_cycle_id=(
                    f"feedhealth:{self.run_key}:{self.cycle_count}:{symbol}"),
                observed_at=prov.get("observed_at") or now,
                received_at=prov.get("received_at") or now,
                decision_at=now,
                symbol=symbol,
                observed_market_price=(price.value if price is not None
                                       and price.usable else None),
                mark_price=None,
                price_source=provider,
                funding_rate=(funding.value if funding is not None
                              and funding.usable else None),
                source_coverage={
                    "kind": "MARKET_FEED_HEALTH",
                    "status": status,
                    "quote_status": price.status if price is not None else None,
                    "funding_status": (funding.status if funding is not None
                                       else None),
                    "coverage": cov,
                    "counters": diag.get("counters", {}),
                    "current_cycle_errors": diag.get("current_cycle_errors", 0),
                    "consecutive_successful_cycles":
                        diag.get("consecutive_successful_cycles", 0),
                    "last_successful_cycle_at":
                        diag.get("last_successful_cycle_at"),
                    "unresolved_gaps": diag.get("unresolved_gaps", {}),
                    "required_symbol_freshness":
                        diag.get("required_symbol_freshness", {}),
                    # R2-F04: the AUTHORITATIVE required-instrument list
                    # (feed diagnostics) — panel 991 cross-checks the
                    # freshness map against it, so a symbol the feed
                    # failed to report can never read as confirmed.
                    "required_symbols": diag.get("required_symbols", []),
                    "unresolved_exit_gaps": len(self._exit_gaps),
                    "exit_gap_counters": dict(self._gap_counters),
                    "cache_identity": getattr(feed, "cache_identity", None),
                },
                variant_id=None)
            self.observation_capture.safe(
                lambda o=obs: self.repository.insert_execution_observation(o))

    def _persist_exit_eval(self, pos: Position, now: dt.datetime,
                           bars_evaluated: int, expected: int,
                           data_gap: bool, *,
                           gap_state: str = "NONE",
                           cursor_next_open_ms: int | None = None,
                           gap_range: tuple[int, int] | None = None,
                           deferred: str | None = None) -> None:
        """Persist one EXIT_EVAL state row (Grafana exit-eval coverage).

        ``bars_evaluated`` counts bars ACTUALLY processed by the ladder
        (п.4.11) — never the requested count; ``gap_state`` carries the
        temporary/recovered/unresolved gap taxonomy (п.4.10).
        """
        if self.repository is None:
            return
        obs = self.observation_capture.record_decision_input(
            execution_cycle_id=f"exiteval:{pos.position_key}:{now.isoformat()}",
            observed_at=now, received_at=now, decision_at=now,
            symbol=pos.symbol,
            observed_market_price=None, mark_price=None,
            price_source="EXIT_EVAL",
            source_coverage={"kind": "EXIT_EVAL",
                             "bars_evaluated": bars_evaluated,
                             "expected_bars": expected,
                             "data_gap": data_gap,
                             "gap_state": gap_state,
                             "cursor_next_open_ms": cursor_next_open_ms,
                             "gap_start_ms": (gap_range[0]
                                              if gap_range else None),
                             "gap_end_ms": (gap_range[1]
                                            if gap_range else None),
                             "deferred_reason": deferred},
            source_event_key=pos.source_event_key,
            position_key=pos.position_key, variant_id=pos.variant_id)
        self.observation_capture.safe(
            lambda: self.repository.insert_execution_observation(obs))

    def _persist_leg(self, rt: ProspectiveVariantRuntime, pos: Position,
                     leg: CloseLeg) -> None:
        if self.repository is not None:
            with self.repository.transaction():
                self.repository.insert_close_leg(pos.position_key, leg)
                self.repository.update_position(pos)
                self.repository.upsert_virtual_balance(
                    rt.spec.variant_id, rt.state.balance, leg.executed_at)

    def _persist_position_update(self, rt: ProspectiveVariantRuntime,
                                 pos: Position, now: dt.datetime) -> None:
        if self.repository is not None:
            with self.repository.transaction():
                self.repository.update_position(pos)
                self.repository.upsert_virtual_balance(
                    rt.spec.variant_id, rt.state.balance, now)

    def _persist_funding_settlement(self, rt: ProspectiveVariantRuntime,
                                    pos: Position, before: tuple[float, int],
                                    now: dt.datetime) -> None:
        """Persist one funding settlement atomically.

        The position counters (signed ``funding_paid``, ``periods``), the
        balance and the immutable per-settlement evidence advance in ONE
        transaction, so recovery can never double-charge and the funding
        observation time/rate is retained for audit (migrations 098+099).
        """
        amount = pos.funding_paid - before[0]
        obs = funding_settlement_observation(
            pos, amount, at=now, periods_charged=pos.funding_periods_charged)
        if self.repository is not None:
            with self.repository.transaction():
                self.repository.update_position(pos)
                self.repository.upsert_virtual_balance(
                    rt.spec.variant_id, rt.state.balance, now)
                self.repository.insert_execution_observation(obs)
                # Durable retention-free copy (migration 102, PR #371 R1):
                # written atomically with the ledger advance, so funding
                # history never depends on execution_observation retention.
                self.repository.insert_funding_settlement(obs)

    # -- pending queue + TTL sweep ---------------------------------------
    def _process_pending(self, rt: ProspectiveVariantRuntime,
                         now: dt.datetime) -> list[AdmissionRecord]:
        """Retry-until-TTL processing of the per-variant pending queue.

        The TTL sweep runs EVERY cycle (an event at/past its TTL is disposed
        of immediately); ordinary retries are throttled to one attempt per
        ``pending_retry_seconds`` so a source-blocked event does not generate
        an admission row per second.
        """
        out: list[AdmissionRecord] = []
        ttl_sec = rt.spec.entry_ttl_minutes * 60.0
        vid = rt.spec.variant_id
        for key, ev in list(rt.state.pending.items()):
            age = (now - ev.signal_time).total_seconds()
            last = self._last_attempt_at.get((vid, key))
            due = (last is None
                   or (now - last).total_seconds() >= self.pending_retry_seconds
                   or age >= ttl_sec)
            if not due:
                continue
            self._last_attempt_at[(vid, key)] = now
            rec = rt.admit(ev, now)     # TTL guard disposes of expired events
            self._persist_decision(rt, rec, now)
            out.append(rec)
        return out

    # -- exits / deadline / funding --------------------------------------
    def _ceil_open_ms(self, ts_ms: int) -> int:
        """First UTC minute-grid OPEN at-or-after ``ts_ms``."""
        return (ts_ms + MINUTE_MS - 1) // MINUTE_MS * MINUTE_MS

    def _walk_bar(self, symbol: str, open_ms: int,
                  at_ms: int) -> Any | None:
        """PIT bar lookup across feed implementations (п.4.2/4.7)."""
        bar_fn = getattr(self.market_feed, "bar_1m_at", None)
        if bar_fn is None:
            return None
        try:
            return bar_fn(symbol, open_ms, at_ms)
        except TypeError:
            return bar_fn(symbol, open_ms)

    def _load_exit_cursor(self, pos: Position) -> dict[str, Any]:
        """The durable exit-walk cursor (п.4.9), with safe reconstruction.

        A persisted cursor resumes EXACTLY where the walk stopped.  Without
        one (upgrade path / legacy position) the walk is reconstructed from
        the first eligible bar and is IDEMPOTENT: the frozen stage guards
        skip already-taken TP legs, terminal closes are already persisted and
        ``insert_close_leg`` deduplicates by ``(position_key, leg_seq)``.
        """
        rec = None
        if self.repository is not None:
            getter = getattr(self.repository, "get_exit_cursor", None)
            if getter is not None:
                rec = getter(pos.position_key)
        if rec is not None:
            # the persisted cursor is the authoritative WALK state
            return {"next_open_ms": int(rec["next_open_ms"]),
                    "provenance": "WALK",
                    "bars_total": int(rec.get("bars_evaluated_total") or 0)}
        entered_ms = int(pos.entered_at.timestamp() * 1000)
        start = self._ceil_open_ms(entered_ms)
        legs = getattr(pos, "legs", ()) or ()
        if legs:
            # Causal reconstruction (п.4): a candle SETTLED before the newest
            # recorded close decision belongs to history — it must never be
            # applied to the LATER position state (e.g. a pre-partial-close
            # candle firing a deeper TP against the post-close state).  The
            # replay starts at the candle that was still FORMING at the last
            # close decision; everything before it is already settled by the
            # recorded legs.
            settled_ms = max(int(l.executed_at.timestamp() * 1000)
                             for l in legs)
            start = max(start, settled_ms // MINUTE_MS * MINUTE_MS)
        return {"next_open_ms": start,
                "provenance": "RECONSTRUCTED", "bars_total": 0}

    def _save_exit_cursor(self, pos: Position, next_open_ms: int,
                          bars_total: int, provenance: str,
                          gap_state: str = "NONE",
                          gap_range: tuple[int, int] | None = None,
                          gap_first_seen: dt.datetime | None = None) -> None:
        """Persist the durable cursor.  MANDATORY state, not telemetry.

        The write is NOT wrapped in ``observation_capture.safe()``: a failed
        state save must fail the cycle LOUDLY instead of silently turning a
        failed persistence into "successful processing".  The walk itself is
        idempotent on replay (legs are written before the cursor, stage
        guards skip taken stages, ``insert_close_leg`` deduplicates by
        ``(position_key, leg_seq)`` and the balance is an absolute upsert),
        so the retry/restart path converges without double booking.
        """
        if self.repository is None:
            return
        save = getattr(self.repository, "upsert_exit_cursor", None)
        if save is None:
            return
        with self.repository.transaction():
            save(
                pos.position_key, symbol=pos.symbol, variant_id=pos.variant_id,
                next_open_ms=int(next_open_ms),
                cursor_provenance=provenance,
                bars_evaluated_total=int(bars_total),
                gap_state=gap_state,
                gap_start_ms=(gap_range[0] if gap_range else None),
                gap_end_ms=(gap_range[1] if gap_range else None),
                gap_first_seen_at=gap_first_seen)

    def _fetch_walk_bar(self, symbol: str, missing_open_ms: int,
                        walk_end: int, now: dt.datetime,
                        at_ms: int) -> Any | None:
        """п.4.6/4.12: retry the missing range THROUGH the shared limiter.

        The fetch starts at the MISSING bar (the beginning of the range is
        never skipped) and is chunked by the adapter (``MAX_KLINE_LIMIT``).
        """
        fetch = getattr(self.market_feed, "fetch_closed_1m_range", None)
        if fetch is None:
            return None
        chunk_end = min(missing_open_ms + 239 * MINUTE_MS, walk_end)
        try:
            if _accepts_now(fetch):
                fetch(symbol, missing_open_ms, chunk_end, now=now)
            else:
                fetch(symbol, missing_open_ms, chunk_end)
        except Exception:  # noqa: BLE001 — a fetch failure stays a visible gap
            logger.warning("exit walk: missing-range fetch failed for %s "
                           "at %s (gap stays visible, retried next cycle)",
                           symbol, missing_open_ms, exc_info=True)
            return None
        return self._walk_bar(symbol, missing_open_ms, at_ms)

    def _deadline_quote(self, pos: Position, now: dt.datetime, price: float | None,
                        deadline_ms: int) -> tuple[float | None, str]:
        """The TIMEOUT fill price (п.5) — the OBSERVED quote, never fabricated.

        * decision within ``TIMEOUT_QUOTE_LAG_LIMIT_S`` of the deadline: the
          live observed quote — exactly what the working contour uses at its
          own cycle (frozen protocol: "TIMEOUT fills at the observed quote");
        * after a longer lag the newest quote observed AT-OR-BEFORE the
          deadline (PIT: a later quote is never applied to the deadline);
        * neither available -> ``(None, ...)``: the outcome is DEFERRED —
          a knowingly unconfirmed close is never formed.
        """
        deadline_at = dt.datetime.fromtimestamp(
            deadline_ms / 1000.0, tz=dt.timezone.utc)
        lag_s = (now - deadline_at).total_seconds()
        if lag_s <= TIMEOUT_QUOTE_LAG_LIMIT_S and price is not None:
            return float(price), "LIVE_QUOTE_AT_DECISION"
        getter = getattr(self.market_feed, "quote_at_or_before", None)
        if getter is not None:
            res = getter(pos.symbol, deadline_ms)
            if res is not None and getattr(res, "usable", False):
                return float(res.value), "QUOTE_AT_OR_BEFORE_DEADLINE"
        return None, "NO_DEADLINE_QUOTE"

    def _exit_cycle(self, rt: "ProspectiveVariantRuntime", pos: Position,
                    now: dt.datetime, price: float | None, at_ms: int,
                    events: list[dict[str, Any]]) -> None:
        """One causally ordered exit evaluation for one open position.

        (п.4 / п.5 — Issue #359 exit-path integrity)

        1. the expected bars are the exact UTC minute-grid sequence from the
           first bar whose WHOLE interval lies after the entry (Codex R2 P1:
           the entry-straddling candle is inadmissible) up to the last closed
           bar (or up to the deadline for a deadline decision);
        2. every bar is walked STRICTLY IN ORDER through the frozen
           STOP_FIRST ladder, widened by its OWN close only — a future quote
           is never applied to an earlier candle;
        3. the cursor advances ONLY over the confirmed contiguous sequence —
           the first missing bar stops the walk and is retried in later
           cycles through the shared rate-limited API (п.4.5/4.6/4.12);
        4. with an unknown mandatory-candle sequence NO outcome is formed
           (no fallback evaluation, no TIMEOUT — п.4.8/п.5);
        5. TIMEOUT is finalized only after every eligible candle up to the
           deadline has been evaluated; a pre-deadline SL/TP fires first
           (frozen STOP_FIRST policy) and the fill price is the observed
           quote of the timeout decision (see ``_deadline_quote``).
        """
        entered_ms = int(pos.entered_at.timestamp() * 1000)
        deadline_ms = int(pos.deadline_at.timestamp() * 1000)
        first_open = self._ceil_open_ms(entered_ms)
        # a candle is SL/TP-eligible only when its WHOLE interval lies before
        # the deadline (same admissibility rule as at the entry boundary)
        last_eligible_open = (deadline_ms - MINUTE_MS) // MINUTE_MS * MINUTE_MS
        at_deadline = now >= pos.deadline_at
        walk_end = last_eligible_open if at_deadline else \
            (at_ms // MINUTE_MS) * MINUTE_MS - MINUTE_MS

        cur = self._load_exit_cursor(pos)
        provenance = cur["provenance"]
        bars_total = cur["bars_total"]
        next_open = max(cur["next_open_ms"], first_open)
        expected = (max(walk_end - next_open, 0) // MINUTE_MS) + 1 \
            if walk_end >= next_open else 0

        gap: tuple[int, int] | None = None
        processed = 0
        open_ms = next_open
        fetch_budget = WALK_FETCH_BUDGET_PER_CYCLE
        while open_ms <= walk_end:
            bar = self._walk_bar(pos.symbol, open_ms, at_ms)
            if bar is None and fetch_budget > 0:
                fetch_budget -= 1
                bar = self._fetch_walk_bar(pos.symbol, open_ms, walk_end,
                                           now, at_ms)
            if bar is None:
                # STOP at the first missing bar: the cursor never advances
                # across it and the range is retried in later cycles.
                gap = (open_ms, walk_end)
                break
            # п.1 (crash-eq review): each candle is evaluated to its CONVERGED
            # STOP_FIRST outcome.  The frozen ladder may take several stages
            # from one candle's range (TP1 then TP2); the working contour
            # converges to exactly this over its per-cycle re-evaluations of
            # the same merged bar.  Each ``evaluate_exits`` call still returns
            # at most ONE leg (frozen) and each stage fills at its LEVEL.
            # This makes bar-range outcomes independent of cycle count,
            # restarts and crash windows.
            while True:
                leg = rt.evaluate_exits(pos, now, bar.close,
                                        high=bar.high, low=bar.low)
                if leg is None:
                    break
                self._emit_exit(events, rt, pos, leg, now)
                if pos.status != STATUS_OPEN:
                    break
            processed += 1
            open_ms += MINUTE_MS
            if pos.status != STATUS_OPEN:
                break
        bars_total += processed

        # -- gap taxonomy (п.4.10) ---------------------------------------
        gap_state = "NONE"
        gap_first_seen: dt.datetime | None = None
        if gap is not None:
            gap_first_seen = now
            seen = self._exit_gaps.get(pos.position_key)
            if seen is None:
                gap_state = "TEMPORARY"
                self._gap_counters["temporary"] += 1
                self._exit_gaps[pos.position_key] = {
                    "symbol": pos.symbol,
                    "start_open_ms": gap[0], "end_open_ms": gap[1],
                    "first_seen_at": now, "retries": 1,
                }
            else:
                seen["retries"] += 1
                gap_state = "UNRESOLVED"
                gap_first_seen = seen.get("first_seen_at", now)
                if not seen.get("counted_unresolved"):
                    seen["counted_unresolved"] = True
                    self._gap_counters["unresolved"] += 1
        else:
            if self._exit_gaps.pop(pos.position_key, None) is not None:
                gap_state = "RECOVERED"
                self._gap_counters["recovered"] += 1

        if gap is not None and pos.status != STATUS_OPEN:
            gap = None  # the walk finished terminally before the gap
        self._save_exit_cursor(pos, open_ms, bars_total, provenance,
                               gap_state if gap is not None else
                               ("RECOVERED" if gap_state == "RECOVERED"
                                else "NONE"),
                               gap, gap_first_seen)

        # -- EXIT_EVAL bookkeeping ---------------------------------------
        data_gap = gap is not None
        if pos.status != STATUS_OPEN:
            events.append({"position_key": pos.position_key,
                           "action": "EXIT_EVAL",
                           "bars_evaluated": processed, "expected_bars": expected,
                           "data_gap": data_gap, "gap_state": gap_state,
                           "cursor_next_open_ms": open_ms})
            self._persist_exit_eval(pos, now, processed, expected, data_gap,
                                    gap_state=gap_state,
                                    cursor_next_open_ms=open_ms,
                                    gap_range=gap)
            return
        if data_gap:
            # п.4.8: with an unknown mandatory-candle sequence NO outcome is
            # formed — no fallback, no TIMEOUT.  The range is retried later.
            events.append({"position_key": pos.position_key,
                           "action": "EXIT_EVAL_INCOMPLETE",
                           "bars_evaluated": processed, "expected_bars": expected,
                           "data_gap": True, "gap_state": gap_state,
                           "gap_start_ms": gap[0] if gap else None,
                           "cursor_next_open_ms": open_ms})
            self._persist_exit_eval(pos, now, processed, expected, True,
                                    gap_state=gap_state,
                                    cursor_next_open_ms=open_ms,
                                    gap_range=gap)
            return

        if at_deadline:
            # п.5: every eligible candle up to the deadline is walked above;
            # TIMEOUT is finalized ONLY now — a pre-deadline SL/TP has already
            # fired through the ladder.
            quote, quote_src = self._deadline_quote(pos, now, price, deadline_ms)
            if quote is None:
                events.append({"position_key": pos.position_key,
                               "action": "EXIT_EVAL_DEFERRED",
                               "reason": "NO_DEADLINE_QUOTE",
                               "bars_evaluated": processed,
                               "expected_bars": expected})
                self._persist_exit_eval(pos, now, processed, expected, False,
                                        gap_state="UNRESOLVED",
                                        cursor_next_open_ms=open_ms,
                                        deferred="NO_DEADLINE_QUOTE")
                return
            # STOP_FIRST at the timeout instant: a level touched by the
            # observed quote fires BEFORE the TIMEOUT close.
            leg = rt.evaluate_exits(pos, now, quote)
            self._emit_exit(events, rt, pos, leg, now)
            if pos.status == STATUS_OPEN:
                before = len(pos.legs)
                rt.close_at_deadline(pos, now, quote)
                for lgc in pos.legs[before:]:
                    self._persist_leg(rt, pos, lgc)
                if pos.status == STATUS_CLOSED:
                    self._persist_position_update(rt, pos, now)
                events.append({"position_key": pos.position_key,
                               "action": "TIMEOUT_CLOSE",
                               "deadline_quote_source": quote_src})
            self._persist_exit_eval(pos, now, processed, expected, False,
                                    cursor_next_open_ms=open_ms)
            return

        # -- current-cycle live check (frozen ``_merge_bars`` semantics) ---
        # the last admissible closed bar widened by the LIVE observed quote:
        # a level touched during the still-forming bar is never missed.  Only
        # runs on a COMPLETE walk (п.4.8).
        last_bar = self._walk_bar(pos.symbol, open_ms - MINUTE_MS, at_ms) \
            if open_ms > first_open else None
        high = last_bar.high if last_bar is not None else None
        low = last_bar.low if last_bar is not None else None
        if price is not None:
            leg = rt.evaluate_exits(pos, now, price, high=high, low=low)
            self._emit_exit(events, rt, pos, leg, now)
        events.append({"position_key": pos.position_key,
                       "action": "EXIT_EVAL",
                       "bars_evaluated": processed, "expected_bars": expected,
                       "data_gap": False, "gap_state": gap_state,
                       "cursor_next_open_ms": open_ms})
        self._persist_exit_eval(pos, now, processed, expected, False,
                                gap_state=gap_state,
                                cursor_next_open_ms=open_ms)

    def _process_positions(self, rt: ProspectiveVariantRuntime,
                           now: dt.datetime) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for pos in list(rt.state.positions):
            if pos.status != STATUS_OPEN:
                continue
            at_ms = int(now.timestamp() * 1000)
            quote = self.market_feed.observed_price(pos.symbol, at_ms)
            price = float(quote.value) if quote.usable else None
            if price is None:
                # No observation -> no live-quote decision.  Never
                # zero-filled.  The historical bar walk still runs (it needs
                # no live quote) and only the quote-dependent steps defer.
                events.append({"position_key": pos.position_key,
                               "action": "DEFERRED_NO_QUOTE"})

            # funding settlement (idempotent; resumes at the first uncharged
            # period — never double-books across restarts)
            before_funding = (pos.funding_paid, pos.funding_periods_charged)
            rt._settle_funding(pos, now)
            if (pos.funding_paid, pos.funding_periods_charged) != before_funding:
                self._persist_funding_settlement(rt, pos, before_funding, now)
                events.append({"position_key": pos.position_key,
                               "action": "FUNDING_SETTLED",
                               "funding_paid": pos.funding_paid,
                               "funding_periods_charged":
                                   pos.funding_periods_charged})

            self._exit_cycle(rt, pos, now, price, at_ms, events)
        return events

    def _emit_exit(self, events: list[dict[str, Any]],
                   rt: "ProspectiveVariantRuntime", pos: Position,
                   leg: Any, now: dt.datetime) -> None:
        if leg is None:
            return
        self._persist_leg(rt, pos, leg)
        if pos.status == STATUS_CLOSED:
            self._persist_position_update(rt, pos, now)
        events.append({"position_key": pos.position_key,
                       "action": "EXIT", "exit_reason": leg.exit_reason,
                       "quantity": leg.quantity})

    def _flush_decisions(self, rt: ProspectiveVariantRuntime,
                         now: dt.datetime) -> None:
        for rec in list(rt.state.decisions):
            ident = (rt.spec.variant_id, rec.source_event_key, rec.attempt_no)
            if ident not in self._persisted_decisions:
                self._persist_decision(rt, rec, now)

        self._compact_committed_decisions(rt)

    def _compact_committed_decisions(
        self, rt: ProspectiveVariantRuntime
    ) -> None:
        # Without a durable repository, preserve the complete history.
        if self.repository is None:
            return

        decisions = rt.state.decisions
        excess = len(decisions) - self.RECENT_DECISIONS_LIMIT

        if excess <= 0:
            return

        vid = rt.spec.variant_id

        # Do not discard any unconfirmed decision.
        for rec in decisions[:excess]:
            ident = (vid, rec.source_event_key, rec.attempt_no)
            if ident not in self._persisted_decisions:
                return

        del decisions[:excess]

        self._evicted_decision_counts[vid] = (
            self._evicted_decision_counts.get(vid, 0) + excess
        )

    # -- one service cycle -----------------------------------------------
    def cycle(self, now: dt.datetime | None = None) -> dict[str, Any]:
        pinned = now is not None
        now = now or self.now_fn()
        if not self.runtimes:
            self.recover(now)
        status, freeze_ts = self.activation_state()
        if freeze_ts is not None and self.freeze_ts is None:
            self.freeze_ts = freeze_ts
            self.pipeline.freeze_ts = freeze_ts
        report: dict[str, Any] = {
            "now": now.isoformat(), "activation": status,
            "admission": "ACTIVE",
        }

        # 1. capture ALWAYS (prospective evidence), admission only when ACTIVE
        active = status == "ACTIVE"
        ingest = self.pipeline.step(now, allow_distribution=active)
        report["source"] = ingest

        if not active:
            # The DISABLED guard: no admission, no positions, no exits —
            # capture and health only.
            report["admission"] = "SKIPPED_ACTIVATION_DISABLED"
            self.cycle_count += 1
            self.last_cycle = report
            return report

        # 1b. ONE shared market fetch BEFORE the decision cutoff (Issue #359
        # PIT): the observations used by every variant must be physically in
        # hand before ``decision_at`` — fixing the cutoff earlier than the
        # fetch would make every decision PIT-reject its own inputs.  The
        # single sample below is reused by A/C/J/K (no per-variant calls).
        begin_cycle = getattr(self.market_feed, "begin_cycle", None)
        if begin_cycle is not None:
            needed: set[str] = set()
            for vid in self.variant_ids:
                rt = self.runtimes.get(vid)
                if rt is None:
                    continue
                needed.update(ev.symbol for ev in rt.state.pending.values())
                needed.update(pos.symbol for pos in rt.state.positions
                              if pos.status == STATUS_OPEN)
            report["market_feed"] = begin_cycle(sorted(needed), now=now) \
                if _accepts_now(begin_cycle) else begin_cycle(sorted(needed))
            if not pinned:
                # Decision cutoff AFTER the fetch — the actual receipt times
                # are strictly before the decision time now.
                now = self.now_fn()
                report["now"] = now.isoformat()
            self._persist_feed_health(sorted(needed), now)

        variant_reports: dict[str, Any] = {}
        for vid in self.variant_ids:
            rt = self.runtimes.get(vid)
            if rt is None:
                continue
            pending = self._process_pending(rt, now)
            exits = self._process_positions(rt, now)
            self._flush_decisions(rt, now)
            if self.repository is not None:
                with self.repository.transaction():
                    self.repository.upsert_virtual_balance(
                        vid, rt.state.balance, now)
            variant_reports[vid] = {
                "decisions_this_cycle": len(pending),
                "exit_events": exits,
                "open_positions": rt.state.open_count(),
                "pending": len(rt.state.pending),
                "balance": rt.state.balance,
            }
        report["variants"] = variant_reports
        self.cycle_count += 1
        self.last_cycle = report
        return report

    def run_once(self) -> dict[str, Any]:
        return self.cycle()

    def run(self, *, interval_seconds: float = 1.0,
            max_cycles: int | None = None) -> list[dict[str, Any]]:
        """Service loop.  ``max_cycles=1`` is the ``--once`` mode."""
        if max_cycles is None:
            while True:
                self.cycle()
                time.sleep(interval_seconds)

        reports: list[dict[str, Any]] = []
        while len(reports) < max_cycles:
            reports.append(self.cycle())
            if max_cycles is not None and len(reports) >= max_cycles:
                break
            time.sleep(interval_seconds)
        return reports

    # -- health ----------------------------------------------------------
    def source_capture_health(self, now: dt.datetime | None = None) -> dict[str, Any]:
        """The Issue #359 source-capture health verdict.

        ``HEALTHY`` is only possible when capture is actually working:

        * ``SOURCE_CAPTURE_FAILED``  — an unacknowledged capture failure is
          active (the event is held and retried, never skipped);
        * ``SOURCE_COVERAGE_DEGRADED`` — upstream events EXIST but none (or
          too few) reached ``source_event`` — the exact incident symptom;
          the dashboard must never show HEALTHY here;
        * ``WAITING_FOR_SOURCE``     — no eligible upstream event yet, or the
          activation boundary is not fixed yet (pre-activation hold);
        * ``HEALTHY``                — events are flowing and persisting.
        """
        now = now or self.now_fn()
        pipe = self.pipeline
        upstream_seen = pipe.last_upstream_signal_time is not None
        captured = pipe.last_ingested_signal_time is not None
        if pipe.capture_failure_active or pipe.last_capture_error is not None:
            state = SOURCE_CAPTURE_FAILED
        elif upstream_seen and not captured:
            state = SOURCE_CAPTURE_DEGRADED
        elif pipe.awaiting_boundary_seen or not upstream_seen:
            state = SOURCE_CAPTURE_WAITING
        else:
            state = SOURCE_CAPTURE_HEALTHY
        return {
            "state": state,
            "generated_at": now.isoformat(),
            "upstream_seen": upstream_seen,
            "captured_event_seen": captured,
            "capture_failures_total": pipe.capture_failed_count,
            "capture_failure_active": bool(pipe.capture_failure_active),
            "last_capture_error": pipe.last_capture_error,
            "backfill_rejected": pipe.backfill_rejected_count,
            "invalid_rejected": len(pipe.rejected_invalid),
            "awaiting_activation_boundary": bool(pipe.awaiting_boundary_seen),
            "last_upstream_signal_time": (
                pipe.last_upstream_signal_time.isoformat()
                if pipe.last_upstream_signal_time else None),
            "last_successful_source_capture": (
                pipe.last_ingested_signal_time.isoformat()
                if pipe.last_ingested_signal_time else None),
            "implementation_revision": IMPLEMENTATION_REVISION,
            "runtime_run_key": self.run_key,
        }

    def market_feed_health(self, now: dt.datetime | None = None) -> dict[str, Any]:
        """Market Feed Health — kept SEPARATE from Source Capture Health.

        Captured signals never imply trading readiness: the trading contour
        is only ready when the feed serves real prices, complete VWAP-120
        windows with actual turnover and confirmed funding.  Read-only.
        """
        feed = self.market_feed
        provider = getattr(feed, "provider_name", feed.__class__.__name__)
        diag_fn = getattr(feed, "diagnostics", None)
        diag: dict[str, Any] = diag_fn() if diag_fn is not None else {}
        status_fn = getattr(feed, "health_status", None)
        if status_fn is not None:
            status = status_fn(now) if _accepts_now(status_fn) else status_fn()
        elif diag:
            status = "MARKET_FEED_HEALTHY"
        else:
            status = "MARKET_FEED_NOT_CONFIGURED"
        return {
            "provider": provider,
            "status": status,
            "diagnostics": diag,
            # exit-walk gap taxonomy (п.4.10/п.6): unresolved data gaps are
            # first-class health facts, cumulative vs current separated
            "unresolved_exit_gaps": {
                key: {
                    "symbol": rec.get("symbol"),
                    "start_open_ms": rec.get("start_open_ms"),
                    "end_open_ms": rec.get("end_open_ms"),
                    "first_seen_at": (rec.get("first_seen_at").isoformat()
                                      if rec.get("first_seen_at") else None),
                    "retries": rec.get("retries"),
                }
                for key, rec in self._exit_gaps.items()
            },
            "exit_gap_counters": dict(self._gap_counters),
            "generated_at": (now or self.now_fn()).isoformat(),
        }

    def health(self, now: dt.datetime | None = None) -> dict[str, Any]:
        now = now or self.now_fn()
        status, freeze_ts = self.activation_state()

        if self.repository is not None:
            try:
                with self.repository.readonly() as ro:
                    db = ro.ping()
            except Exception as exc:  # noqa: BLE001
                db = {"reachable": False, "detail": f"{type(exc).__name__}: {exc}"}
        else:
            db = {"reachable": False, "detail": "persistence not configured"}

        retention = self.observation_capture.retention_report(now)
        variants: dict[str, Any] = {}
        for vid in self.variant_ids:
            rt = self.runtimes.get(vid)
            if rt is None:
                variants[vid] = {"recovered": False}
                continue
            state = rt.state
            last_decision = (state.decisions[-1].decided_at.isoformat()
                             if state.decisions else None)
            open_count = state.open_count()
            variants[vid] = {
                "recovered": True,
                "open_positions": open_count,
                "open_by_symbol": dict(state.open_by_symbol),
                "pending_queue": len(state.pending),
                "capacity_utilisation": (
                    open_count / self.max_open if self.max_open else 0.0),
                "capacity_limit": self.max_open,
                "last_decision_at": last_decision,
                "decisions": (
                    len(state.decisions)
                    + self._evicted_decision_counts.get(vid, 0)
                ),
                "retained_decisions": len(state.decisions),
                "evicted_decisions": self._evicted_decision_counts.get(vid, 0),
                "balance": state.balance,
                "terminal_events": len(state.terminal),
            }

        source_binding = self.pipeline.source_binding()
        last_ingested = self.pipeline.last_ingested_signal_time
        source_lag = ((now - last_ingested).total_seconds()
                      if last_ingested is not None else None)

        health: dict[str, Any] = {
            "experiment_id": EXPERIMENT_ID,
            "protocol_fingerprint": self.fingerprint,
            "implementation_revision": IMPLEMENTATION_REVISION,
            "generated_at": now.isoformat(),
            "activation": {"status": status,
                           "freeze_ts": freeze_ts.isoformat()
                           if freeze_ts else None},
            "activation_gate": ("ACTIVE" if status == "ACTIVE"
                                 else f"{status}_NO_ADMISSION"),
            "db_reachability": db,
            "source_binding": source_binding,
            "source_capture": self.source_capture_health(now),
            "market_feed": self.market_feed_health(now),
            "runtime": {
                "run_key": self.run_key,
                "run_registered": bool(getattr(self, "run_registered", False)),
                "run_registration_error": getattr(
                    self, "run_registration_error", None),
                "cycles": self.cycle_count,
            },
            "source": {
                "lag_seconds": source_lag,
                "last_ingested_signal_time": (
                    last_ingested.isoformat() if last_ingested else None),
                "polled_events": getattr(self.pipeline, "last_upstream_signal_time",
                                         None) is not None,
                "backfill_rejected": self.pipeline.backfill_rejected_count,
            },
            "capture": {
                "coverage": self.pipeline.completeness_audit(),
                "stored_events": len(self.capture.events()),
                "rejected_backfill": len(self.capture.rejected_backfill),
            },
            "disk": {
                "observation_retention": retention,
                "estimated_bytes_scope": "in_memory",
                "estimated_bytes": retention["estimated_bytes"],
                "max_bytes": OBSERVATION_MAX_BYTES,
                "within_bound": retention["within_bound"],
            },
            "variants": variants,
            "cycles": self.cycle_count,
        }
        return health


def protocol_fingerprint_module() -> str:
    """Late-bound import wrapper (keeps the frozen fingerprint untouched)."""
    return protocol_fingerprint()
