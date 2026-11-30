"""MDV1 metrics — ``mdc_*`` counters and ``BYBIT_API_CALL`` cross-check.

Issue #343 (Data contract §6).  Counters are per-process in memory and are
also appended to a JSONL metrics file (bounded by rotation) so a runbook can
read them without instrumenting every consumer.

Counter names (stable contract — dashboards depend on them):

* ``mdc_hit_total``              — served from cache within the freshness gate
* ``mdc_miss_total``             — no usable entry (absent/stale/foreign)
* ``mdc_coalesced_total``        — another live owner held the fill lease
* ``mdc_lease_wait_ms``          — time spent waiting for a coalesced fill
* ``mdc_stale_reject_total``     — entry present but failed a freshness gate
* ``mdc_corrupt_total``          — checksum/contract/fingerprint rejection
* ``mdc_fallback_rest_total``    — cache miss led to an actual REST call
* ``mdc_freshness_age_ms``       — age of the served entry at read time
* ``mdc_coverage_invalid_total`` — window failed gap/duplicate/off-grid checks
* ``mdc_forming_separated_total``— forming bar extracted and NOT served as closed
* ``mdc_funding_unknown_total``  — funding kept UNKNOWN (never zero-substituted)
* ``mdc_candle30_crosscheck_total`` / ``mdc_candle30_crosscheck_mismatch_total``

Cross-check: ``crosscheck(bybit_api_call_delta)`` compares the number of
``BYBIT_API_CALL`` telemetry lines observed for the MDV1 caller against
``mdc_fallback_rest_total`` — every REST request the cache issues must show
up as exactly one telemetry line, and a mismatch is reported loudly (no
silent divergence).  The telemetry source is injected (a callable) so this
module never opens journald or log files by itself.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable

COUNTER_NAMES = (
    "mdc_hit_total",
    "mdc_miss_total",
    "mdc_coalesced_total",
    "mdc_lease_wait_ms",
    "mdc_stale_reject_total",
    "mdc_corrupt_total",
    "mdc_fallback_rest_total",
    "mdc_freshness_age_ms",
    "mdc_coverage_invalid_total",
    "mdc_forming_separated_total",
    "mdc_funding_unknown_total",
    "mdc_candle30_crosscheck_total",
    "mdc_candle30_crosscheck_mismatch_total",
)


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
        """Compare observed ``BYBIT_API_CALL`` lines vs cache-induced REST calls.

        ``bybit_api_call_delta`` is the number of BYBIT_API_CALL telemetry
        lines attributed to the MDV1 caller in the same window (provided by
        the caller / runbook — e.g. counted from ``monitoring.api_metric_sec``
        or the telemetry stream).  Returns a verdict dict; ``match`` is
        ``False`` when the cache issued REST calls that did not materialise
        as telemetry (or vice versa) — that is a metric-integrity defect,
        reported loudly, never smoothed over.
        """
        snap = self.snapshot()
        expected = snap["mdc_fallback_rest_total"]
        delta = float(bybit_api_call_delta)
        match = abs(delta - expected) <= 1.0  # ±1 tolerance for in-flight rows
        verdict = {
            "window": window_label,
            "mdc_fallback_rest_total": expected,
            "bybit_api_call_delta": delta,
            "match": match,
            "diff": delta - expected,
        }
        self.journal("MDC_CROSSCHECK_V1", **verdict)
        return verdict


__all__ = ["Metrics", "COUNTER_NAMES"]
