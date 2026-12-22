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

class RuntimeService:
    """Runnable research runtime: capture + admission + exits + persistence."""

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
        self.observation_capture = ObservationCapture(self.fingerprint)
        self.runtimes: dict[str, ProspectiveVariantRuntime] = {}
        self.pipeline = SourcePipeline(
            adapter=adapter, store=self.capture, runtimes=self.runtimes,
            repository=repository, prospective_start=prospective_start,
            freeze_ts=freeze_ts, variant_ids=self.variant_ids)
        self._persisted_decisions: set[tuple[str, str, int]] = set()
        self._last_attempt_at: dict[tuple[str, str], dt.datetime] = {}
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
            if self.repository is not None:
                rt.state = self.repository.load_variant_state(vid)
            self.runtimes[vid] = rt
            state = rt.state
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
                if rec.status == "ENTERED":
                    pos = self._position_for(rt, rec.source_event_key)
                    if pos is not None:
                        self.repository.insert_position(pos)
        self._persisted_decisions.add(ident)
        if rec.status == "ENTERED":
            pos = self._position_for(rt, rec.source_event_key)
            if pos is not None:
                self._record_entry_observation(rt, pos, rec, now)

    @staticmethod
    def _position_for(rt: ProspectiveVariantRuntime,
                      source_event_key: str) -> Position | None:
        for pos in reversed(rt.state.positions):
            if pos.source_event_key == source_event_key:
                return pos
        return None

    def _record_entry_observation(self, rt: ProspectiveVariantRuntime,
                                  pos: Position, rec: AdmissionRecord,
                                  now: dt.datetime) -> None:
        quote = self.market_feed.observed_price(pos.symbol, rec.decision_time_ms)
        funding = self.market_feed.funding_rate_at(pos.symbol, rec.decision_time_ms)
        obs = self.observation_capture.record_decision_input(
            execution_cycle_id=f"entry:{pos.position_key}",
            observed_at=now, received_at=now, decision_at=now,
            symbol=pos.symbol, observed_market_price=pos.entry_market_price,
            mark_price=(quote.value if quote.usable else None),
            price_source=pos.entry_price_source,
            source_coverage={"kind": "ENTRY_DECISION"},
            funding_rate=(funding.value if funding.usable else None),
            funding_observed_at=(now if funding.usable else None),
            source_event_key=pos.source_event_key,
            position_key=pos.position_key, variant_id=rt.spec.variant_id)
        if self.repository is not None:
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
    def _exit_bar(self, symbol: str, at_ms: int) -> tuple[float | None, float | None]:
        bar_fn = getattr(self.market_feed, "bar_1m_at", None)
        if bar_fn is None:
            return (None, None)
        bar = bar_fn(symbol, at_ms)
        return ((bar.high, bar.low) if bar is not None else (None, None))

    def _process_positions(self, rt: ProspectiveVariantRuntime,
                           now: dt.datetime) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for pos in list(rt.state.positions):
            if pos.status != STATUS_OPEN:
                continue
            at_ms = int(now.timestamp() * 1000)
            quote = self.market_feed.observed_price(pos.symbol, at_ms)
            if not quote.usable:
                # No observation -> no decision.  Never zero-filled.
                events.append({"position_key": pos.position_key,
                               "action": "DEFERRED_NO_QUOTE"})
                continue
            price = float(quote.value)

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

            if now >= pos.deadline_at:
                before = len(pos.legs)
                rt.close_at_deadline(pos, now, price)
                for leg in pos.legs[before:]:
                    self._persist_leg(rt, pos, leg)
                if pos.status == STATUS_CLOSED:
                    self._persist_position_update(rt, pos, now)
                events.append({"position_key": pos.position_key,
                               "action": "TIMEOUT_CLOSE"})
                continue

            before = len(pos.legs)
            high, low = self._exit_bar(pos.symbol, at_ms)
            leg = rt.evaluate_exits(pos, now, price, high=high, low=low)
            if leg is not None:
                self._persist_leg(rt, pos, leg)
                if pos.status == STATUS_CLOSED:
                    self._persist_position_update(rt, pos, now)
                events.append({"position_key": pos.position_key,
                               "action": "EXIT", "exit_reason": leg.exit_reason,
                               "quantity": leg.quantity})
        return events

    def _flush_decisions(self, rt: ProspectiveVariantRuntime,
                         now: dt.datetime) -> None:
        for rec in list(rt.state.decisions):
            ident = (rt.spec.variant_id, rec.source_event_key, rec.attempt_no)
            if ident not in self._persisted_decisions:
                self._persist_decision(rt, rec, now)

    # -- one service cycle -----------------------------------------------
    def cycle(self, now: dt.datetime | None = None) -> dict[str, Any]:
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
        reports: list[dict[str, Any]] = []
        while max_cycles is None or len(reports) < max_cycles:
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
                "decisions": len(state.decisions),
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
