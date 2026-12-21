"""PRE_FILTER_SOURCE capture — the single prospective source stream.

The stream is **prospective-only** and **independent of admission**: an event
is recorded the moment the upstream detector produces it, regardless of slot
occupancy, cooldown, capacity or the outcome of any entry-quality filter.  All
four variants (A/C/J/K) read the SAME stream.

Guarantees implemented here:

* **Deterministic identity** — ``source_event_key`` is a pure function of the
  upstream identity fields, so the same source event delivered twice maps to
  the same key and a redelivery can never create a second event.
* **Idempotent redelivery** — a repeat delivery bumps ``redelivery_count`` and
  leaves the first-seen snapshot byte-identical; nothing is overwritten.
* **No historical backfill** — every capture carries a wall-clock ``received_at``
  and an explicit ``signal_time``; a capture whose ``signal_time`` predates the
  experiment's prospective start is rejected with ``BACKFILL_FORBIDDEN``.
* **Completeness audit** — the capture can be compared against the upstream
  detector's own event count to prove that no source event was dropped.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable

from .constants import (
    BACKFILL_FORBIDDEN,
    SETUP_STATE_READY,
    SOURCE_DIRECTION,
    SOURCE_EVENT_KIND,
    SOURCE_SCANNER,
    TRADE_DIRECTION,
)


class BackfillForbidden(RuntimeError):
    """Raised when a capture would write an event older than the OOS start."""


@dataclass(frozen=True)
class SourceEvent:
    source_event_key: str
    source_identity: str
    event_key: str
    symbol: str
    signal_time: dt.datetime
    captured_at: dt.datetime
    received_at: dt.datetime
    setup_state: str = SETUP_STATE_READY
    scanner: str = SOURCE_SCANNER
    source_direction: str = SOURCE_DIRECTION
    trade_direction: str = TRADE_DIRECTION
    source_payload: dict[str, Any] = field(default_factory=dict)
    redelivery_count: int = 0

    def identity_dict(self) -> dict[str, Any]:
        return {
            "scanner": self.scanner,
            "symbol": self.symbol,
            "signal_time_ms": int(self.signal_time.timestamp() * 1000),
            "setup_state": self.setup_state,
            "source_identity": self.source_identity,
            "event_key": self.event_key,
        }


def deterministic_event_key(*, scanner: str, symbol: str, signal_time: dt.datetime,
                            setup_state: str, source_identity: str, event_key: str) -> str:
    payload = {
        "scanner": scanner,
        "symbol": symbol,
        "signal_time_ms": int(signal_time.timestamp() * 1000),
        "setup_state": setup_state,
        "source_identity": source_identity,
        "event_key": event_key,
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("ascii")).hexdigest()


@dataclass
class CaptureResult:
    source_event_key: str
    created: bool
    redelivery_count: int


class SourceCaptureStore:
    """In-memory reference store; the SQL store implements the same contract.

    The production-side implementation lives behind the same four methods so
    the capture logic is testable without a database.
    """

    def __init__(self, prospective_start: dt.datetime | None = None):
        self.prospective_start = prospective_start
        self._by_key: dict[str, SourceEvent] = {}
        self._by_event_key: dict[str, str] = {}
        self.rejected_backfill: list[dict[str, Any]] = []

    # -- capture ---------------------------------------------------------
    def capture(self, *, symbol: str, signal_time: dt.datetime, captured_at: dt.datetime,
                received_at: dt.datetime, source_identity: str, event_key: str,
                setup_state: str = SETUP_STATE_READY,
                source_payload: dict[str, Any] | None = None) -> CaptureResult:
        if self.prospective_start is not None and (
                received_at < self.prospective_start
                or signal_time < self.prospective_start):
            # Historical backfill is forbidden outright; the event is recorded
            # as rejected so the refusal is auditable rather than silent.
            self.rejected_backfill.append({
                "symbol": symbol,
                "signal_time": signal_time.isoformat(),
                "received_at": received_at.isoformat(),
                "reason": "BACKFILL_FORBIDDEN",
            })
            if BACKFILL_FORBIDDEN:
                raise BackfillForbidden(
                    f"source event {event_key} predates the prospective start "
                    f"{self.prospective_start.isoformat()}")
        key = deterministic_event_key(
            scanner=SOURCE_SCANNER, symbol=symbol, signal_time=signal_time,
            setup_state=setup_state, source_identity=source_identity,
            event_key=event_key)
        existing_key = self._by_event_key.get(event_key)
        if existing_key is not None:
            old = self._by_key[existing_key]
            self._by_key[existing_key] = SourceEvent(
                source_event_key=old.source_event_key,
                source_identity=old.source_identity,
                event_key=old.event_key,
                symbol=old.symbol,
                signal_time=old.signal_time,
                captured_at=old.captured_at,
                received_at=old.received_at,
                setup_state=old.setup_state,
                scanner=old.scanner,
                source_direction=old.source_direction,
                trade_direction=old.trade_direction,
                source_payload=old.source_payload,      # preserved VERBATIM
                redelivery_count=old.redelivery_count + 1,
            )
            return CaptureResult(existing_key, False, old.redelivery_count + 1)

        ev = SourceEvent(
            source_event_key=key, source_identity=source_identity, event_key=event_key,
            symbol=symbol, signal_time=signal_time, captured_at=captured_at,
            received_at=received_at, setup_state=setup_state,
            source_payload=dict(source_payload or {}),
        )
        self._by_key[key] = ev
        self._by_event_key[event_key] = key
        return CaptureResult(key, True, 0)

    # -- read ------------------------------------------------------------
    def get(self, source_event_key: str) -> SourceEvent | None:
        return self._by_key.get(source_event_key)

    def events(self) -> list[SourceEvent]:
        return sorted(self._by_key.values(), key=lambda e: (e.signal_time, e.event_key))

    def stream(self, as_of: dt.datetime | None = None) -> list[SourceEvent]:
        """The shared prospective stream in the frozen admission order."""
        out = self.events()
        if as_of is not None:
            out = [e for e in out if e.signal_time <= as_of]
        return out

    # -- audit -----------------------------------------------------------
    def completeness_audit(self, upstream_event_keys: Iterable[str]) -> dict[str, Any]:
        """Compare against the upstream detector's own event list."""
        upstream = set(upstream_event_keys)
        captured = set(self._by_event_key)
        missing = sorted(upstream - captured)
        extra = sorted(captured - upstream)
        return {
            "upstream_events": len(upstream),
            "captured_events": len(captured),
            "missing_from_capture": len(missing),
            "unexpected_in_capture": len(extra),
            "missing_keys": missing[:50],
            "extra_keys": extra[:50],
            "complete": not missing,
            "rejected_backfill": len(self.rejected_backfill),
        }
