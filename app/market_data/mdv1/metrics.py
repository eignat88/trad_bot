"""MDV1 metrics — ``mdc_*`` counters and ``BYBIT_API_CALL`` cross-check.

Issue #343 (Data contract §6), acceptance hardening ARCH-07.  Counters are
per-process in memory and are also appended to a JSONL metrics file
(bounded by rotation) so a runbook can read them without instrumenting
every consumer.

Counter groups (stable contract — dashboards depend on the names):

**request outcomes**

* ``mdc_hit_total``              — served from cache within the freshness gate
* ``mdc_miss_total``             — no usable entry (absent/stale/foreign)
* ``mdc_coalesced_total``        — another live owner held the fill lease
* ``mdc_lease_wait_ms``          — time spent waiting for a coalesced fill
* ``mdc_pit_unavailable_total``  — no PIT-admissible data possible for the
  requested decision cutoff (explicit unavailability, no REST burned)
* ``mdc_busy_total``             — fill not authorised (live owner kept the
  lease past ``max_wait``): explicit busy, never a parallel REST fanout

**rejections**

* ``mdc_stale_reject_total``     — entry present but failed a FRESHNESS gate
* ``mdc_cutoff_reject_total``    — entry/fill failed the DECISION CUTOFF
  (PIT) gate — counted separately from freshness (ARCH-07)
* ``mdc_corrupt_total``          — checksum/contract/fingerprint rejection
* ``mdc_coverage_invalid_total`` — window failed gap/duplicate/off-grid checks
* ``mdc_incomplete_not_cached_total`` — an INCOMPLETE historical range was
  served with its gaps reported but NOT cached as immutable

**REST accounting (ARCH-07: one counter per cause, no umbrella counter)**

* ``mdc_http_attempt_total``     — ACTUAL HTTP attempts (every ``fill()``
  that reached the injected ``BybitClient``).  This is the counter that
  reconciles with ``BYBIT_API_CALL`` telemetry.
* ``mdc_fill_total``             — authorised single-flight fills (normal)
* ``mdc_lease_recovery_fill_total`` — fills run after re-acquiring a lease
  whose previous holder died / timed out (crash recovery)
* ``mdc_emergency_fallback_total`` — fills that ran WITHOUT single-flight
  authorisation (only possible on a degraded lease state).  Kept for
  compatibility; after ARCH-02 it must stay 0 in a healthy state dir.
* ``mdc_fallback_rest_total``    — DEPRECATED umbrella name, kept for
  existing dashboards: it now counts EXACTLY the emergency fallbacks
  (never the normal single-flight fills).
* ``mdc_suppressed_rest_total``  — REST calls deliberately NOT made because
  no admissible result was possible (expired decision cutoff) or because a
  usable entry already existed.

**state / ownership (ARCH-02, L2)**

* ``mdc_store_write_failure_total`` — cache entry write failed (data still
  served to the caller, marked ``store_write_failed``)
* ``mdc_lease_lost_total``      — ownership lost during a fill; the result
  was NOT persisted over the new owner's entry
* ``mdc_lease_release_race_total`` — a stale owner's release hit a lease
  that had changed hands (restored, never deleted)
* ``mdc_state_degraded_total``  — lease/store state unavailable; the
  request ran through the bounded degraded path

**data quality**

* ``mdc_freshness_age_ms``       — age of the served entry at read time
* ``mdc_forming_separated_total``— forming bar extracted and NOT served as closed
* ``mdc_funding_unknown_total``  — funding kept UNKNOWN (never zero-substituted)
* ``mdc_candle30_crosscheck_total`` / ``mdc_candle30_crosscheck_mismatch_total``

Cross-check: ``crosscheck(bybit_api_call_delta)`` compares the number of
``BYBIT_API_CALL`` telemetry lines observed for the MDV1 caller against
``mdc_http_attempt_total`` — every REST request the cache issues must show
up as exactly one telemetry line, and a mismatch is reported loudly (no
silent divergence).  Correlation is by ``logical_request_id`` (recorded in
``MDC_FILL_V1`` / ``MDC_HTTP_ATTEMPT_V1`` journal rows) so MDV1 telemetry
reconciles with the existing logical request IDs and the #345
``BYBIT_API_CALL`` stream WITHOUT any extra network request.  The
telemetry source is injected (a callable) so this module never opens
journald or log files by itself.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable

COUNTER_NAMES = (
    # request outcomes
    "mdc_hit_total",
    "mdc_miss_total",
    "mdc_coalesced_total",
    "mdc_lease_wait_ms",
    "mdc_pit_unavailable_total",
    "mdc_busy_total",
    # rejections
    "mdc_stale_reject_total",
    "mdc_cutoff_reject_total",
    "mdc_corrupt_total",
    "mdc_coverage_invalid_total",
    "mdc_incomplete_not_cached_total",
    # REST accounting
    "mdc_http_attempt_total",
    "mdc_fill_total",
    "mdc_lease_recovery_fill_total",
    "mdc_emergency_fallback_total",
    "mdc_fallback_rest_total",
    "mdc_suppressed_rest_total",
    # state / ownership
    "mdc_store_write_failure_total",
    "mdc_lease_lost_total",
    "mdc_lease_release_race_total",
    "mdc_state_degraded_total",
    # data quality
    "mdc_freshness_age_ms",
    "mdc_forming_separated_total",
    "mdc_funding_unknown_total",
    "mdc_candle30_crosscheck_total",
    "mdc_candle30_crosscheck_mismatch_total",
)

#: Counter that represents ACTUAL HTTP attempts (the ``BYBIT_API_CALL``
#: reconciliation basis).  Kept as a module constant so the load test and
#: the runbook can never compare against a stale name.
HTTP_ATTEMPT_COUNTER = "mdc_http_attempt_total"


class Metrics:
    """Thread-safe in-memory counters + optional JSONL journal."""

    def __init__(
        self,
        *,
        metrics_path: str | None = None,
        clock: Callable[[], float] = time.time,
        max_journal_bytes: int = 8 * 1024 * 1024,
    ) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, float] = {name: 0.0 for name in COUNTER_NAMES}
        self._clock = clock
        self._path = metrics_path
        self._max_bytes = max_journal_bytes
        #: logical request ids of every HTTP attempt, newest last (bounded)
        self.http_logical_ids: list[str] = []
        self._max_ids = 4096

    # -- counting ------------------------------------------------------
    def incr(self, name: str, value: float = 1.0) -> None:
        if name not in self._counters:
            raise KeyError(f"unknown mdv1 counter {name!r}")
        with self._lock:
            self._counters[name] += float(value)

    def observe_ms(self, name: str, ms: float) -> None:
        """Record a latency/age observation (stored as a running total)."""
        self.incr(name, ms)

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            return dict(self._counters)

    def record_http_attempt(self, logical_request_id: str) -> None:
        """Register one ACTUAL HTTP attempt with its logical request id."""
        self.incr(HTTP_ATTEMPT_COUNTER)
        with self._lock:
            self.http_logical_ids.append(logical_request_id)
            if len(self.http_logical_ids) > self._max_ids:
                del self.http_logical_ids[:len(self.http_logical_ids)
                                          - self._max_ids]

    # -- journal -------------------------------------------------------
    def journal(self, event: str, **fields: Any) -> None:
        """Append one structured metrics event (best-effort, bounded)."""
        if not self._path:
            return
        record = {
            "ts": round(self._clock(), 3),
            "event": event,
            **fields,
        }
        line = json.dumps(record, sort_keys=True, default=str) + "\n"
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self._path)), exist_ok=True)
            size = os.path.getsize(self._path) if os.path.exists(self._path) else 0
            if size + len(line) > self._max_bytes:
                os.replace(self._path, self._path + ".1")
            with open(self._path, "a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            pass  # metrics must never break a fetch

    # -- cross-check ---------------------------------------------------
    def crosscheck(
        self,
        bybit_api_call_delta: float,
        *,
        window_label: str = "window",
    ) -> dict[str, Any]:
        """Compare observed ``BYBIT_API_CALL`` lines vs actual HTTP attempts.

        ``bybit_api_call_delta`` is the number of BYBIT_API_CALL telemetry
        lines attributed to the MDV1 caller in the same window (provided by
        the caller / runbook — e.g. counted from ``monitoring.api_metric_sec``
        or the telemetry stream).  Returns a verdict dict; ``match`` is
        ``False`` when the cache issued HTTP attempts that did not
        materialise as telemetry (or vice versa) — that is a metric-integrity
        defect, reported loudly, never smoothed over.

        ARCH-07: the reconciliation basis is ``mdc_http_attempt_total`` (=
        actual HTTP attempts), NOT the deprecated umbrella
        ``mdc_fallback_rest_total``.
        """
        snap = self.snapshot()
        expected = snap[HTTP_ATTEMPT_COUNTER]
        delta = float(bybit_api_call_delta)
        match = abs(delta - expected) <= 1.0  # ±1 tolerance for in-flight rows
        verdict = {
            "window": window_label,
            "mdc_http_attempt_total": expected,
            "mdc_fallback_rest_total": snap.get("mdc_fallback_rest_total", 0.0),
            "mdc_fill_total": snap.get("mdc_fill_total", 0.0),
            "mdc_lease_recovery_fill_total":
                snap.get("mdc_lease_recovery_fill_total", 0.0),
            "mdc_emergency_fallback_total":
                snap.get("mdc_emergency_fallback_total", 0.0),
            "mdc_suppressed_rest_total":
                snap.get("mdc_suppressed_rest_total", 0.0),
            "bybit_api_call_delta": delta,
            "match": match,
            "diff": delta - expected,
            "logical_request_ids": list(self.http_logical_ids[-16:]),
        }
        self.journal("MDC_CROSSCHECK_V1", **verdict)
        return verdict


__all__ = ["Metrics", "COUNTER_NAMES", "HTTP_ATTEMPT_COUNTER"]
