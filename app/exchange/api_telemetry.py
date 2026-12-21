"""Bybit API call telemetry — BYBIT_API_TELEMETRY_V1 (Issue #228, first slice).

Logs every HTTP request made through ``BybitClient`` (``_public_get`` GET
calls and ``create_order`` POST calls) as exactly one structured record per
HTTP attempt, collects per-cycle statistics, detects duplicate requests, and
reports rate-limit events.

Schema ``BYBIT_API_TELEMETRY_V1`` — every attempt record carries:

* ``logical_request_id`` — one id per logical request (one ``_public_get`` /
  ``create_order`` call); every HTTP attempt of that request (timeout
  retries, rate-limit retries) shares it;
* ``attempt_index`` / ``total_attempts`` — 1-based position of this HTTP
  attempt inside the logical request (strictly ordered) and the attempt
  budget (max HTTP attempts the logical request may make);
* ``service_tag`` — explicit service tag (env ``BYBIT_SERVICE_NAME`` wins,
  otherwise caller-path heuristics) for per-service / per-checkout
  breakdown;
* ``endpoint``, ``method``, ``status_code`` / ``status_code_source`` —
  ``status_code`` is always populated with an integer sentinel and never
  guesses a status: the real HTTP status when one was measured
  (``status_code_source=measured``), ``0`` with
  ``status_code_source=unknown_response_status`` when a response exists but
  exposes no measurable status, and ``0`` with
  ``status_code_source=no_response`` when no HTTP response was received at
  all (transport/timeout failure);
* ``ret_code`` / ``ret_msg`` — Bybit API result envelope;
* ``retry_reason`` — why this attempt happened: ``none`` (first attempt),
  ``timeout`` or ``rate_limit`` (retry of the same logical request);
* ``X-Bapi-Limit`` / ``X-Bapi-Limit-Status`` / ``X-Bapi-Limit-Reset-Timestamp``
  values, or an explicit ``headers_absent=true`` marker when the CDN strips
  these headers (or the transport delivered none).

Log format: one ``BYBIT_API_CALL`` line per attempt. The historical prefix
(``service= endpoint= caller= symbol= interval= limit= duration_ms= result=``
plus ``retMsg=``/``status=`` where they existed before) is byte-compatible
with pre-existing analytics; the V1 fields are appended as one uniform
``telemetry_v=1 ...`` suffix on every variant.

Stream accounting (BYBIT_LIMITER_TELEMETRY_HARDENING_V1, Issue #341 GAP-01):
every record additionally carries an append-only ``emitter=<id>
stream_seq=<n>`` pair — a process-unique emitter id and a strictly monotonic
per-emitter sequence number — and the process periodically logs a
``BYBIT_TELEMETRY_STREAM`` cumulative-counter anchor (every
``BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY`` records, default 50). Together with
the per-cycle ``telemetry_stream`` snapshot the ME runtimes embed in their
cycle JSON, this is the INDEPENDENT producer-side expected-count evidence
for telemetry-stream completeness: the collector never has to (and never
may) infer absolute completeness from the union of observed records.

Untrusted free-form values (Bybit ``retMsg``, the ``BYBIT_SERVICE_NAME``
override, caller/symbol/interval strings) are escaped before emission: ``\\``,
newline, carriage return and tab become visible two-character escapes, any
other control character becomes ``\\xNN`` and ``=`` becomes ``\\x3d``, so a
provider message or env value can never forge an extra record, forge a
``key=value`` token or break the one-line-per-attempt contract. Space is
additionally escaped to ``\\x20`` in every keyed field except ``retMsg``
(whose ordinary legacy output legitimately contains spaces); ordinary legacy
output without control characters or ``=`` is preserved byte-for-byte.

Security contract: No API keys, secrets, signatures, authorization headers,
or private request payloads are ever captured or logged — records hold an
explicit allowlist of scalar fields only; response headers are reduced to the
three ``X-Bapi-Limit*`` values before anything is stored. Failure records
carry only the exception type/category label (e.g. ``ConnectionResetError``)
— exception text (``str(exc)``/``repr(exc)``) may embed credentials or the
signed payload and never reaches telemetry.

Telemetry is strictly observational (fail-open): recording errors are
swallowed by the caller-side guard and must never fail or alter a fetch.

Bounded retention (ISSUE_362_RUNTIME_MEMORY_GROWTH_AND_OOM_HARDENING_V1):
the per-attempt ``ApiCallRecord`` list is a DIAGNOSTIC buffer, not a ledger.
Every attempt is still counted (cycle counters, ``_by_*`` aggregates,
duplicate counters, RPS window, lifetime totals, stream anchors) and every
attempt still emits exactly one ``BYBIT_API_CALL``/``BYBIT_API_SKIP`` log
line — but the record OBJECT is only kept while a cycle is explicitly open
(``begin_cycle()``), and never more than ``max_retained_records`` of them.
This is what stops a long-running process that never opens a cycle (the ME
Inverse SHORT V3 / OOS-2 V2 runtimes) from retaining one ``ApiCallRecord``
per HTTP request for the whole process lifetime. ``CycleSummary`` numbers are
derived from the cycle COUNTERS, never from ``len(self._calls)``, so the
retention bound can never distort a summary.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

logger = logging.getLogger("bybit_api_telemetry")

# Explicit service tag env var (wins over caller-path heuristics).
SERVICE_ENV = "BYBIT_SERVICE_NAME"

# Value used in log lines for absent optional scalars.
_NONE = "none"


def _fmt_opt(value: Any) -> str:
    """Render an optional scalar for a journald-friendly key=value line."""
    return _NONE if value is None else str(value)


# ---------------------------------------------------------------------------
# Free-form value sanitization (log-injection hardening)
# ---------------------------------------------------------------------------

_ESCAPE_MAP = {
    "\\": "\\\\",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


def _sanitize(value: Any, *, escape_spaces: bool = False) -> str:
    """Escape control characters in a free-form value before log emission.

    Backslash, newline, carriage return and tab become visible two-character
    escapes; every other control character becomes ``\\xNN`` and ``=``
    becomes ``\\x3d`` so no value can forge a ``key=value`` token. With
    ``escape_spaces`` the space character becomes ``\\x20`` as well, keeping
    keyed ``field=\\S+`` values parseable and injection-proof. Ordinary
    legacy output (plain text without control characters or ``=``) is
    preserved byte-for-byte.
    """
    out: list[str] = []
    for ch in str(value):
        escape = _ESCAPE_MAP.get(ch)
        if escape is not None:
            out.append(escape)
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append("\\x%02x" % ord(ch))
        elif ch == "=":
            out.append("\\x3d")
        elif escape_spaces and ch == " ":
            out.append("\\x20")
        else:
            out.append(ch)
    return "".join(out)


# ---------------------------------------------------------------------------
# Response metadata extraction (status + X-Bapi-Limit* headers only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResponseMeta:
    """The only response data telemetry is allowed to keep.

    ``status_code`` is ``None`` when the response object exposes no status
    (e.g. a minimal mock); ``headers_absent`` is ``True`` when none of the
    ``X-Bapi-Limit*`` headers were observable.
    """

    status_code: int | None = None
    bapi_limit: int | None = None
    bapi_limit_status: int | None = None
    bapi_limit_reset_ms: int | None = None
    headers_absent: bool = True


EMPTY_RESPONSE_META = ResponseMeta()

_BAPI_LIMIT = "X-Bapi-Limit"
_BAPI_LIMIT_STATUS = "X-Bapi-Limit-Status"
_BAPI_LIMIT_RESET = "X-Bapi-Limit-Reset-Timestamp"


def _header_value(headers: Any, name: str) -> Any:
    """Case-insensitive single-header lookup over header-ish objects."""
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        try:
            value = getter(name)
        except Exception:
            value = None
        if value is not None:
            return value
        try:
            items = list(headers.items())
        except Exception:
            items = []
        for key, value in items:
            if str(key).lower() == name.lower():
                return value
        return None
    try:
        for key, value in headers:
            if str(key).lower() == name.lower():
                return value
    except Exception:
        return None
    return None


def _parse_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def extract_response_meta(response: Any) -> ResponseMeta:
    """Reduce a response object to the allowlisted telemetry metadata.

    Fail-open and side-effect-free: never raises, never touches request
    data, and keeps only the HTTP status and the three ``X-Bapi-Limit*``
    header values (never raw headers, never auth headers).
    """
    if response is None:
        return EMPTY_RESPONSE_META
    status: Any = None
    try:
        status = getattr(response, "status_code", None)
        if status is None:
            status = getattr(response, "status", None)
        if status is None:
            getcode = getattr(response, "getcode", None)
            if callable(getcode):
                status = getcode()
    except Exception:
        status = None
    try:
        headers = getattr(response, "headers", None)
        if headers is None:
            getheaders = getattr(response, "getheaders", None)
            if callable(getheaders):
                headers = getheaders()
    except Exception:
        headers = None

    limit = _parse_int(_header_value(headers, _BAPI_LIMIT))
    limit_status = _parse_int(_header_value(headers, _BAPI_LIMIT_STATUS))
    limit_reset = _parse_int(_header_value(headers, _BAPI_LIMIT_RESET))
    headers_absent = limit is None and limit_status is None and limit_reset is None
    return ResponseMeta(
        status_code=_parse_int(status),
        bapi_limit=limit,
        bapi_limit_status=limit_status,
        bapi_limit_reset_ms=limit_reset,
        headers_absent=headers_absent,
    )


# ---------------------------------------------------------------------------
# Service tagging (explicit tag first, heuristics as fallback)
# ---------------------------------------------------------------------------

# Ordered: first match wins. The legacy heuristics keep their historical
# order and tags so existing BYBIT_API_CALL analytics stay stable; the V1
# entries only cover callers that previously fell through to "other"
# (ME R V3, SRR evaluator, v2d shadow, prospective/HTF research runners).
_SERVICE_PATTERNS: tuple[tuple[str, str], ...] = (
    # --- legacy heuristics (order preserved) ---
    ("scanner_runner", "scanner"),
    ("context_builder", "scanner"),
    ("orchestrator", "scanner"),
    ("paper_runner", "paper"),
    ("paper/cli", "paper"),
    ("position_monitor", "paper"),
    ("shadow/runner", "shadow"),
    ("shadow/backfill", "shadow"),
    ("shadow/evaluator", "shadow"),
    ("analytics", "analytics"),
    ("candle_sync", "analytics"),
    ("outcome_cli", "outcome"),
    ("outcome", "outcome"),
    ("market_data", "market_data"),
    ("scanner/cli", "scanner_cli"),
    # --- BYBIT_API_TELEMETRY_V1: explicit tags for former "other" consumers ---
    ("me_r_long_early_mae_v3", "me_r_v3"),
    ("isolated_oos", "me_r_v3"),
    ("me_r_v3", "me_r_v3"),
    ("srr_", "srr"),
    ("me_short", "me_short_a"),
    ("v2d_", "shadow_v2d"),
    ("me_r_long_close_location", "me_r_close_location"),
    ("prospective_evaluator", "prospective_eval"),
    ("evaluator_runner", "prospective_eval"),
    ("research/evaluator", "prospective_eval"),
    ("htf_baseline", "htf_baseline"),
    ("htf_keylevel", "htf_baseline"),
    ("scanners/cli", "scanner_cli"),
    ("live_exchange", "live"),
    ("app/main.py", "live"),
    ("bot.py", "live"),
    ("backtest", "backtest"),
)


def detect_service_tag(caller: str) -> str:
    """Map a caller path to a service tag via the ordered heuristics."""
    normalized = (caller or "").replace("\\", "/")
    for pattern, tag in _SERVICE_PATTERNS:
        if pattern in normalized:
            return tag
    return "other"


def resolve_service_tag(caller: str = "") -> str:
    """Resolve the service tag: explicit env tag wins, heuristics fallback."""
    explicit = os.environ.get(SERVICE_ENV, "").strip()
    if explicit:
        return explicit
    return detect_service_tag(caller)


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass
class ApiCallRecord:
    timestamp: float
    endpoint: str
    caller: str
    symbol: str
    interval: str
    limit: int
    duration_ms: float
    result: str          # OK | RATE_LIMIT | ERROR | TIMEOUT
    ret_msg: str = ""
    status_code: int = 0
    # --- BYBIT_API_TELEMETRY_V1 (Issue #228) ---
    logical_request_id: str = ""
    attempt_index: int = 1
    total_attempts: int = 1
    service_tag: str = ""
    method: str = "GET"
    ret_code: int | None = None
    retry_reason: str = "none"      # none | timeout | rate_limit
    bapi_limit: int | None = None
    bapi_limit_status: int | None = None
    bapi_limit_reset_ms: int | None = None
    headers_absent: bool = True
    # measured | unknown_response_status | no_response — never guess a
    # status: status_code keeps the integer sentinel (0 = not measured) and
    # this marker says why (review PR #232 / Issue #228).
    status_code_source: str = "measured"


@dataclass
class EndpointStats:
    total: int = 0
    success: int = 0
    failed: int = 0
    rate_limited: int = 0
    total_duration_ms: float = 0.0
    min_duration_ms: float = float("inf")
    max_duration_ms: float = 0.0


@dataclass(frozen=True)
class DuplicateKey:
    symbol: str
    interval: str
    limit: int


@dataclass
class CycleSummary:
    cycle_id: int
    start_time: float
    symbols: list[str] = field(default_factory=list)
    total_calls: int = 0
    success: int = 0
    failed: int = 0
    rate_limited: int = 0
    per_endpoint: dict[str, EndpointStats] = field(default_factory=dict)
    per_caller: dict[str, EndpointStats] = field(default_factory=dict)
    per_symbol: dict[str, EndpointStats] = field(default_factory=dict)
    per_interval: dict[str, EndpointStats] = field(default_factory=dict)
    duplicate_keys: dict[DuplicateKey, int] = field(default_factory=dict)
    peak_rps: float = 0.0
    peak_rps_window_ms: float = 0.0
    duration_sec: float = 0.0


# Historical BYBIT_API_CALL prefixes — byte-compatible with pre-existing
# journald analytics. The V1 fields are appended as one uniform suffix.
_OK_FMT = (
    "BYBIT_API_CALL service=%s endpoint=%s caller=%s "
    "symbol=%s interval=%s limit=%d duration_ms=%.0f result=%s"
)
_RL_FMT = _OK_FMT + " retMsg=%s"
_ERR_FMT = _RL_FMT + " status=%d"
_TELEMETRY_SUFFIX = (
    " telemetry_v=1 logical_request_id=%s attempt_index=%d total_attempts=%d"
    " method=%s status_code=%d status_code_source=%s ret_code=%s retry_reason=%s"
    " bapi_limit=%s bapi_limit_status=%s bapi_limit_reset_ms=%s"
    " headers_absent=%s"
    # BYBIT_LIMITER_TELEMETRY_HARDENING_V1 (Issue #341, GAP-01): the
    # producer-side EVENT SEQUENCE — every emitted record carries the
    # process-unique emitter id and its strictly monotonic per-emitter
    # sequence number.  APPEND-ONLY: every legacy prefix and V1 field above
    # stays byte-compatible.  The collector can prove stream completeness
    # from this independent mechanism (gaps = lost records) and never has to
    # infer expected counts from the observed union of records.
    " emitter=%s stream_seq=%d"
)
_QUEUE_STREAM_SUFFIX = " emitter=%s stream_seq=%d"
#: ``BYBIT_TELEMETRY_STREAM`` — the producer-side CUMULATIVE emission
#: counter anchor (GAP-01: an independent authoritative expected-count
#: source).  Emitted automatically every ``anchor_every`` records and on
#: demand (:meth:`ApiTelemetry.emit_stream_anchor`); the ME runtimes embed
#: the same snapshot in their per-cycle JSON (``telemetry_stream``).
_STREAM_FMT = (
    "BYBIT_TELEMETRY_STREAM telemetry_v=1 emitter=%s api_call=%d api_skip=%d"
    " queue=%d last_seq=%d"
)


def _anchor_every_from_env() -> int:
    """Auto-anchor cadence (records); env-overridable, 0 disables."""
    try:
        value = int(os.environ.get("BYBIT_TELEMETRY_STREAM_ANCHOR_EVERY", "50"))
    except (TypeError, ValueError):
        value = 50
    return max(0, value)


#: Hard ceiling on retained ``ApiCallRecord`` objects (ISSUE_362).  A single
#: cycle normally holds dozens of records; the ceiling only exists so that a
#: pathologically long / never-closed cycle can still not grow the heap.
#: Env-overridable for diagnostics.  **Retention is capped for EVERY value**:
#: ``0`` means "retain zero records" (counters and logs still work), any
#: positive value is the ceiling, and anything invalid or out of range falls
#: back to the default — there is no "uncapped" setting at all.
_DEFAULT_MAX_RETAINED = 10_000

#: Absolute upper bound for a *configured* ceiling.  A fat-fingered
#: environment value must never widen retention, so anything outside
#: ``[0, _MAX_RETAINED_LIMIT]`` falls back to the safe default instead of
#: being trusted.
_MAX_RETAINED_LIMIT = 100_000


def _max_retained_from_env() -> int:
    """Resolve the retention ceiling from the environment, fail-safe.

    The result is **always** a finite ceiling in
    ``[0, _MAX_RETAINED_LIMIT]``:

    * ``0`` retains **zero** records (counters, summaries and log lines are
      unaffected — only the record objects are dropped);
    * a positive value is the ceiling, clamped to ``_MAX_RETAINED_LIMIT``;
    * a negative value is a misconfiguration and falls back to the default;
    * unparseable input falls back to the default.

    The parse never raises (pre-existing fail-open contract).
    """
    raw = os.environ.get("BYBIT_TELEMETRY_MAX_RETAINED_RECORDS")
    if raw is None:
        return _DEFAULT_MAX_RETAINED
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_RETAINED
    if value <= 0:
        # 0 = retain nothing; negative = invalid, but both are finite and
        # both can only ever *reduce* retention, never widen it.
        return 0 if value == 0 else _DEFAULT_MAX_RETAINED
    return min(value, _MAX_RETAINED_LIMIT)


class ApiTelemetry:
    """Thread-safe telemetry singleton for BybitClient API calls."""

    _instance: ApiTelemetry | None = None
    _lock_class = threading.Lock()

    @classmethod
    def get_instance(cls) -> ApiTelemetry:
        if cls._instance is None:
            with cls._lock_class:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled = True
        # BYBIT_LIMITER_TELEMETRY_HARDENING_V1 (Issue #341, GAP-01): the
        # producer-side stream accounting — a process-unique emitter id, a
        # strictly monotonic per-emitter record sequence and the cumulative
        # per-kind emission counters.  Additive observability only: it never
        # touches request handling, budgets or outcomes.
        self._emitter_id = uuid4().hex[:8]
        self._stream_seq = 0
        self._stream_counts = {"api_call": 0, "api_skip": 0, "queue": 0}
        self._anchor_every = _anchor_every_from_env()
        self._pid = os.getpid()
        self._cycle_id = 0
        self._cycle_active = False
        self._cycle_start = 0.0
        self._cycle_symbols: list[str] = []
        #: Diagnostic record buffer — retained ONLY while a cycle is open and
        #: never above ``_max_retained`` (ISSUE_362 bounded retention).
        self._calls: list[ApiCallRecord] = []
        self._max_retained = _max_retained_from_env()
        #: Cycle SCOPED counters.  Reset by ``begin_cycle()``, incremented by
        #: every ``record_call()`` — i.e. exactly the numbers the pre-fix
        #: code derived by iterating ``self._calls`` (which was cleared only
        #: in ``begin_cycle()``).  ``CycleSummary`` reads these, so record
        #: retention can be bounded without changing any summary value.
        self._cycle_total = 0
        self._cycle_success = 0
        self._cycle_failed = 0
        self._cycle_rate_limited = 0
        #: Cumulative retention diagnostics (never reset — process lifetime).
        self._retained_total = 0
        self._retained_dropped_cap = 0
        self._by_endpoint: dict[str, EndpointStats] = defaultdict(EndpointStats)
        self._by_caller: dict[str, EndpointStats] = defaultdict(EndpointStats)
        self._by_symbol: dict[str, EndpointStats] = defaultdict(EndpointStats)
        self._by_interval: dict[str, EndpointStats] = defaultdict(EndpointStats)
        self._by_service: dict[str, EndpointStats] = defaultdict(EndpointStats)
        self._duplicate_counts: dict[DuplicateKey, int] = defaultdict(int)
        self._call_timestamps: list[float] = []
        self._peak_rps = 0.0
        self._peak_rps_window_ms = 0.0
        self._lifetime_total = 0
        self._lifetime_success = 0
        self._lifetime_rate_limited = 0
        self._lifetime_errors = 0

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled

    # ------------------------------------------------------------------
    # BYBIT_LIMITER_TELEMETRY_HARDENING_V1 (Issue #341, GAP-01): producer
    # stream accounting — independent expected-count evidence.
    # ------------------------------------------------------------------
    def _ensure_stream_identity(self) -> None:
        """Re-key the stream after a process split (final acceptance F02).

        Every PROCESS INSTANCE owns a unique emitter id and its own
        ``stream_seq`` / cumulative-counter space.  The project launches
        child processes with the ``multiprocessing`` ``spawn`` start method
        (each child re-imports this module and draws a fresh emitter id),
        but a ``fork``-inherited copy of this singleton would otherwise keep
        the parent's emitter id AND its sequence counters — two processes
        would then share one emitter id and interleave ``stream_seq``
        values, mixing the counters of two process instances.  Detect the
        pid change and start a FRESH per-instance stream: a new emitter id,
        stream_seq=0 and zero counters.  Must run with ``self._lock`` held.
        """
        if self._pid == os.getpid():
            return
        self._pid = os.getpid()
        self._emitter_id = uuid4().hex[:8]
        self._stream_seq = 0
        self._stream_counts = {"api_call": 0, "api_skip": 0, "queue": 0}

    def _register_stream(self, kind: str) -> tuple[str, int, bool]:
        """Count one emitted record: returns (emitter, seq, anchor_due)."""
        with self._lock:
            self._ensure_stream_identity()
            self._stream_seq += 1
            self._stream_counts[kind] = self._stream_counts.get(kind, 0) + 1
            seq = self._stream_seq
            anchor_due = bool(
                self._anchor_every and seq % self._anchor_every == 0)
            return self._emitter_id, seq, anchor_due

    def stream_anchor(self) -> dict[str, Any]:
        """Cumulative emission counters + last sequence of THIS process."""
        with self._lock:
            self._ensure_stream_identity()
            return {
                "emitter": self._emitter_id,
                "api_call": self._stream_counts.get("api_call", 0),
                "api_skip": self._stream_counts.get("api_skip", 0),
                "queue": self._stream_counts.get("queue", 0),
                "last_seq": self._stream_seq,
            }

    def emit_stream_anchor(self) -> None:
        """Log one ``BYBIT_TELEMETRY_STREAM`` counter-anchor line."""
        try:
            anchor = self.stream_anchor()
            logger.info(
                _STREAM_FMT,
                anchor["emitter"], anchor["api_call"], anchor["api_skip"],
                anchor["queue"], anchor["last_seq"],
            )
        except Exception:  # pragma: no cover - telemetry is fail-open
            pass

    def begin_cycle(self, symbols: list[str] | None = None) -> None:
        with self._lock:
            self._cycle_id += 1
            self._cycle_active = True
            self._cycle_start = time.monotonic()
            self._cycle_symbols = list(symbols) if symbols else []
            self._calls.clear()
            # ISSUE_362: restart the cycle-scoped counters together with the
            # record buffer, so counters and retained records stay equivalent
            # to the pre-fix "one list cleared per cycle" behaviour.
            self._cycle_total = 0
            self._cycle_success = 0
            self._cycle_failed = 0
            self._cycle_rate_limited = 0
            self._by_endpoint.clear()
            self._by_caller.clear()
            self._by_symbol.clear()
            self._by_interval.clear()
            self._by_service.clear()
            self._duplicate_counts.clear()
            self._call_timestamps.clear()
            self._peak_rps = 0.0
            self._peak_rps_window_ms = 0.0
        logger.info("CYCLE #%d BEGIN: symbols=%d", self._cycle_id, len(self._cycle_symbols))

    def record_http_attempt(
        self,
        *,
        endpoint: str,
        caller: str,
        symbol: str,
        interval: str,
        limit: int,
        duration_ms: float,
        result: str,
        logical_request_id: str,
        attempt_index: int,
        total_attempts: int,
        method: str = "GET",
        ret_code: int | None = None,
        ret_msg: str = "",
        retry_reason: str = "none",
        response: Any = None,
    ) -> ApiCallRecord:
        """Record exactly one HTTP attempt of a logical request.

        The response is reduced to the allowlisted metadata (HTTP status and
        the ``X-Bapi-Limit*`` headers) via :func:`extract_response_meta`;
        nothing else from the response is ever kept. ``status_code`` is
        always populated without guessing: the real status when the response
        exposes one (``status_code_source=measured``), the ``0`` sentinel
        with ``status_code_source=unknown_response_status`` when a response
        exists but exposes no measurable status, and ``0`` with
        ``status_code_source=no_response`` when no HTTP response was received
        (transport/timeout failure).
        """
        meta = extract_response_meta(response) if response is not None else EMPTY_RESPONSE_META
        if meta.status_code is not None:
            status_code = meta.status_code
            status_code_source = "measured"
        elif response is not None:
            status_code = 0
            status_code_source = "unknown_response_status"
        else:
            status_code = 0
            status_code_source = "no_response"
        return self.record_call(
            endpoint=endpoint,
            caller=caller,
            symbol=symbol,
            interval=interval,
            limit=limit,
            duration_ms=duration_ms,
            result=result,
            ret_msg=ret_msg,
            status_code=status_code,
            status_code_source=status_code_source,
            logical_request_id=logical_request_id,
            attempt_index=attempt_index,
            total_attempts=total_attempts,
            service_tag=None,
            method=method,
            ret_code=ret_code,
            retry_reason=retry_reason,
            bapi_limit=meta.bapi_limit,
            bapi_limit_status=meta.bapi_limit_status,
            bapi_limit_reset_ms=meta.bapi_limit_reset_ms,
            headers_absent=meta.headers_absent,
        )

    def record_call(
        self,
        endpoint: str,
        caller: str,
        symbol: str,
        interval: str,
        limit: int,
        duration_ms: float,
        result: str,
        ret_msg: str = "",
        status_code: int = 0,
        *,
        logical_request_id: str = "",
        attempt_index: int = 1,
        total_attempts: int = 1,
        service_tag: str | None = None,
        method: str = "GET",
        ret_code: int | None = None,
        retry_reason: str = "none",
        bapi_limit: int | None = None,
        bapi_limit_status: int | None = None,
        bapi_limit_reset_ms: int | None = None,
        headers_absent: bool = True,
        status_code_source: str = "",
    ) -> ApiCallRecord:
        """Record one API call (== one HTTP attempt) and emit its log line.

        The first nine parameters are positional-compatible with the
        historical signature; the keyword-only tail carries the
        ``BYBIT_API_TELEMETRY_V1`` fields. When ``status_code_source`` is not
        given it is derived from the supplied ``status_code``: a non-zero
        code is ``measured``, the ``0`` sentinel is ``no_response`` (the
        historical meaning of ``status_code=0``).
        """
        now = time.monotonic()
        if not status_code_source:
            status_code_source = "measured" if status_code else "no_response"
        tag = service_tag or resolve_service_tag(caller)
        record = ApiCallRecord(
            timestamp=now, endpoint=endpoint, caller=caller,
            symbol=symbol, interval=interval, limit=limit,
            duration_ms=duration_ms, result=result,
            ret_msg=ret_msg, status_code=status_code,
            status_code_source=status_code_source,
            logical_request_id=logical_request_id,
            attempt_index=attempt_index,
            total_attempts=total_attempts,
            service_tag=tag,
            method=method,
            ret_code=ret_code,
            retry_reason=retry_reason or "none",
            bapi_limit=bapi_limit,
            bapi_limit_status=bapi_limit_status,
            bapi_limit_reset_ms=bapi_limit_reset_ms,
            headers_absent=headers_absent,
        )

        with self._lock:
            # --- ISSUE_362 bounded retention -----------------------------
            # Cycle counters ALWAYS advance (they replace the pre-fix
            # "iterate self._calls" summary math, so no number changes), but
            # the record OBJECT is kept only while a cycle is explicitly
            # open, and never beyond the hard ceiling.
            self._cycle_total += 1
            if result == "OK":
                self._cycle_success += 1
            elif result == "RATE_LIMIT":
                self._cycle_rate_limited += 1
            else:
                self._cycle_failed += 1
            if self._cycle_active:
                # `_max_retained` is always a finite ceiling (0 = retain
                # nothing), so this comparison alone bounds the buffer for
                # EVERY possible value of the setting.
                if len(self._calls) >= self._max_retained:
                    self._retained_dropped_cap += 1
                else:
                    self._calls.append(record)
                    self._retained_total += 1
            for stats_dict, key in [
                (self._by_endpoint, endpoint),
                (self._by_caller, caller),
                (self._by_symbol, symbol),
                (self._by_interval, interval),
                (self._by_service, tag),
            ]:
                s = stats_dict[key]
                s.total += 1
                s.total_duration_ms += duration_ms
                s.min_duration_ms = min(s.min_duration_ms, duration_ms)
                s.max_duration_ms = max(s.max_duration_ms, duration_ms)
                if result == "OK":
                    s.success += 1
                elif result == "RATE_LIMIT":
                    s.rate_limited += 1
                else:
                    s.failed += 1
            dup_key = DuplicateKey(symbol=symbol, interval=interval, limit=limit)
            self._duplicate_counts[dup_key] += 1
            self._lifetime_total += 1
            if result == "OK":
                self._lifetime_success += 1
            elif result == "RATE_LIMIT":
                self._lifetime_rate_limited += 1
            else:
                self._lifetime_errors += 1
            self._call_timestamps.append(now)
            self._update_rps(now)

        self._emit(record)
        return record

    def _emit(self, record: ApiCallRecord) -> None:
        """Emit exactly one log line for one attempt record.

        The legacy ``BYBIT_API_CALL`` prefixes are preserved byte-compatible;
        the V1 fields share one uniform ``telemetry_v=1`` suffix on every
        variant so parsers can rely on it.

        Every free-form value is passed through :func:`_sanitize` first, so
        control characters or ``key=value`` tokens embedded in provider
        messages or env values cannot forge an extra record or corrupt field
        parsing. Numeric fields are ints/floats by construction and need no
        escaping.
        """
        suffix = (
            _sanitize(record.logical_request_id or _NONE, escape_spaces=True),
            record.attempt_index,
            record.total_attempts,
            _sanitize(record.method, escape_spaces=True),
            record.status_code,
            _sanitize(record.status_code_source or _NONE, escape_spaces=True),
            _sanitize(_fmt_opt(record.ret_code), escape_spaces=True),
            _sanitize(record.retry_reason or _NONE, escape_spaces=True),
            _sanitize(_fmt_opt(record.bapi_limit), escape_spaces=True),
            _sanitize(_fmt_opt(record.bapi_limit_status), escape_spaces=True),
            _sanitize(_fmt_opt(record.bapi_limit_reset_ms), escape_spaces=True),
            "true" if record.headers_absent else "false",
        )
        base = (
            _sanitize(record.service_tag or _NONE, escape_spaces=True),
            _sanitize(record.endpoint, escape_spaces=True),
            _sanitize(record.caller, escape_spaces=True),
            _sanitize(record.symbol, escape_spaces=True),
            _sanitize(record.interval, escape_spaces=True),
            record.limit,
            record.duration_ms,
            _sanitize(record.result, escape_spaces=True),
        )
        # Free-text field: control characters escaped, ordinary spaces kept
        # byte-compatible with legacy retMsg=... output.
        ret_msg = _sanitize(record.ret_msg)
        # GAP-01: producer event sequence + emitter id (append-only).
        emitter, stream_seq, anchor_due = self._register_stream(
            "api_skip" if record.result == "BYBIT_API_SKIP" else "api_call")
        if record.result == "RATE_LIMIT":
            logger.warning(
                _RL_FMT + _TELEMETRY_SUFFIX,
                *base, ret_msg, *suffix, emitter, stream_seq,
            )
        elif record.result != "OK":
            logger.warning(
                _ERR_FMT + _TELEMETRY_SUFFIX,
                *base, ret_msg, record.status_code, *suffix,
                emitter, stream_seq,
            )
        else:
            logger.info(
                _OK_FMT + _TELEMETRY_SUFFIX,
                *base, *suffix, emitter, stream_seq,
            )
        if anchor_due:
            self.emit_stream_anchor()

    def record_queue_telemetry(
        self,
        *,
        logical_request_id: str,
        attempt_index: int,
        caller: str,
        endpoint: str,
        queue_state: str,
        queue_wait_ms: float | None,
        http_duration_ms: float | None,
        retry_backoff_ms: float | None,
        logical_total_ms: float | None,
        limiter_result: str = "",
        limiter_reason: str = "",
    ) -> None:
        """Emit one ``BYBIT_QUEUE_TELEMETRY`` record (Issue #340 / 4.3).

        A SEPARATE record type — the legacy ``BYBIT_API_CALL`` prefixes and
        fields stay byte-compatible.  The four phase durations are kept
        strictly apart per attempt:

        * ``queue_wait_ms``      — the SHARED limiter wait only (grants,
          denials and revoked grants alike).  ``None`` is emitted as
          ``null`` and means UNMEASURED: an explicit ``queue_state=
          DISABLED`` (limiter off) is never mixed with a zero-wait grant;
        * ``http_duration_ms``   — the HTTP attempt alone (queue wait and
          backoff excluded; ``null`` when no HTTP attempt left);
        * ``retry_backoff_ms``   — the backoff slept BEFORE this attempt;
        * ``logical_total_ms``   — the whole logical request so far.

        Every free-form value is escaped via :func:`_sanitize`.  Fail-open
        by contract: never raises into the request path.
        """
        try:
            emitter, stream_seq, anchor_due = self._register_stream("queue")
            line = (
                "BYBIT_QUEUE_TELEMETRY telemetry_v=1"
                " logical_request_id=%s attempt_index=%d caller=%s endpoint=%s"
                " queue_state=%s queue_wait_ms=%s http_duration_ms=%s"
                " retry_backoff_ms=%s logical_total_ms=%s"
                " limiter_result=%s limiter_reason=%s"
                + _QUEUE_STREAM_SUFFIX
            )
            args = (
                _sanitize(logical_request_id or _NONE, escape_spaces=True),
                int(attempt_index),
                _sanitize(caller, escape_spaces=True),
                _sanitize(endpoint, escape_spaces=True),
                _sanitize(queue_state or _NONE, escape_spaces=True),
                _fmt_opt(None if queue_wait_ms is None
                         else round(float(queue_wait_ms))),
                _fmt_opt(None if http_duration_ms is None
                         else round(float(http_duration_ms))),
                _fmt_opt(None if retry_backoff_ms is None
                         else round(float(retry_backoff_ms))),
                _fmt_opt(None if logical_total_ms is None
                         else round(float(logical_total_ms))),
                _sanitize(_fmt_opt(limiter_result or None), escape_spaces=True),
                _sanitize(_fmt_opt(limiter_reason or None), escape_spaces=True),
                emitter,
                stream_seq,
            )
            logger.info(line, *args)
            if anchor_due:
                self.emit_stream_anchor()
        except Exception:  # pragma: no cover - telemetry is fail-open
            pass

    def end_cycle(self) -> CycleSummary:
        with self._lock:
            elapsed = time.monotonic() - self._cycle_start
            self._cycle_active = False
            summary = CycleSummary(
                cycle_id=self._cycle_id,
                start_time=self._cycle_start,
                symbols=list(self._cycle_symbols),
                # ISSUE_362: summary numbers come from the cycle counters, so
                # they are identical to the pre-fix "iterate the record list"
                # values while the record list itself can be (and now is)
                # released as soon as the cycle closes.
                total_calls=self._cycle_total,
                success=self._cycle_success,
                failed=self._cycle_failed,
                rate_limited=self._cycle_rate_limited,
                per_endpoint=dict(self._by_endpoint),
                per_caller=dict(self._by_caller),
                per_symbol=dict(self._by_symbol),
                per_interval=dict(self._by_interval),
                duplicate_keys=dict(self._duplicate_counts),
                peak_rps=self._peak_rps,
                peak_rps_window_ms=self._peak_rps_window_ms,
                duration_sec=elapsed,
            )
            # Records live only inside an explicitly open cycle.
            self._calls.clear()

        logger.info("=" * 80)
        logger.info("CYCLE #%d SUMMARY", summary.cycle_id)
        logger.info("  Symbols scanned:   %d", len(summary.symbols))
        logger.info("  Total API calls:   %d", summary.total_calls)
        logger.info("  Success:           %d", summary.success)
        logger.info("  Failed:            %d", summary.failed)
        logger.info("  Rate limited:      %d", summary.rate_limited)
        logger.info("  Cycle duration:    %.1fs", summary.duration_sec)
        if summary.total_calls > 0:
            logger.info("  Avg calls/symbol:  %.1f",
                         summary.total_calls / max(1, len(summary.symbols)))
            logger.info("  Avg calls/second:  %.1f",
                         summary.total_calls / max(0.001, summary.duration_sec))
        logger.info("  Peak requests/sec: %.1f (window=%.0fms)",
                     summary.peak_rps, summary.peak_rps_window_ms)
        if summary.per_endpoint:
            logger.info("  --- By Endpoint ---")
            for ep, st in sorted(summary.per_endpoint.items(), key=lambda x: -x[1].total):
                logger.info("    %-40s total=%d ok=%d rate_limit=%d avg=%.0fms",
                             ep, st.total, st.success, st.rate_limited,
                             st.total_duration_ms / max(1, st.total))
        if summary.per_caller:
            logger.info("  --- By Caller ---")
            for caller, st in sorted(summary.per_caller.items(), key=lambda x: -x[1].total):
                logger.info("    %-50s total=%d ok=%d rate_limit=%d",
                             caller, st.total, st.success, st.rate_limited)
        if summary.per_interval:
            logger.info("  --- By Interval ---")
            for iv, st in sorted(summary.per_interval.items(), key=lambda x: -x[1].total):
                logger.info("    interval=%-6s total=%d rate_limit=%d",
                             iv, st.total, st.rate_limited)
        duplicates = {k: v for k, v in summary.duplicate_keys.items() if v > 1}
        if duplicates:
            logger.info("  --- Duplicate Requests (within cycle) ---")
            for dk, count in sorted(duplicates.items(), key=lambda x: -x[1]):
                logger.info("    symbol=%-14s interval=%-6s limit=%-4d count=%d",
                             dk.symbol, dk.interval, dk.limit, count)
        logger.info("=" * 80)
        return summary

    # ------------------------------------------------------------------
    # ISSUE_362: safe cycle scoping + bounded-memory diagnostics
    # ------------------------------------------------------------------
    def cycle_scope(self, symbols: list[str] | None = None):
        """Context manager that guarantees ``end_cycle()`` on the way out.

        ``begin_cycle()`` is the ONLY thing that releases the retained record
        buffer, so a cycle that raises must never leave a half-open cycle
        behind.  Additive: existing explicit ``begin_cycle()``/``end_cycle()``
        callers are unaffected.
        """
        telemetry = self

        class _Scope:
            def __enter__(self_inner):
                telemetry.begin_cycle(symbols)
                return telemetry

            def __exit__(self_inner, exc_type, exc, tb):
                try:
                    telemetry.end_cycle()
                except Exception:  # pragma: no cover - fail-open telemetry
                    pass
                return False  # never swallow the caller's exception

        return _Scope()

    def memory_stats(self) -> dict[str, Any]:
        """Bounded-memory diagnostic snapshot (ISSUE_362 / C4).

        Read-only, fail-open, O(number of distinct keys): reports how much
        the telemetry singleton itself is retaining, so a runtime can expose
        ``api_call_records_count`` and friends without any OS-level probing.
        Deliberately additive — it changes no counter, no log line and no
        request behaviour, and it does NOT duplicate the cgroup/proc sampling
        owned by Issue #363 / PR #364.
        """
        try:
            with self._lock:
                self._ensure_stream_identity()
                lifetime = self._lifetime_total
                retained_total = self._retained_total
                dropped_cap = self._retained_dropped_cap
                return {
                    "api_call_records_count": len(self._calls),
                    "api_call_records_retained_total": retained_total,
                    "api_call_records_dropped_by_cap": dropped_cap,
                    "api_call_records_outside_cycle": max(
                        0, lifetime - retained_total - dropped_cap),
                    "api_call_records_max_retained": self._max_retained,
                    "duplicate_keys_count": len(self._duplicate_counts),
                    "endpoint_stats_keys": len(self._by_endpoint),
                    "caller_stats_keys": len(self._by_caller),
                    "symbol_stats_keys": len(self._by_symbol),
                    "interval_stats_keys": len(self._by_interval),
                    "service_stats_keys": len(self._by_service),
                    "call_timestamps_count": len(self._call_timestamps),
                    "cycle_active": bool(self._cycle_active),
                    "cycle_id": self._cycle_id,
                    "cycle_total": self._cycle_total,
                    "lifetime_total": lifetime,
                    "stream_last_seq": self._stream_seq,
                }
        except Exception:  # pragma: no cover - telemetry is fail-open
            return {}

    @property
    def lifetime_totals(self) -> dict[str, int]:
        return {
            "total": self._lifetime_total,
            "success": self._lifetime_success,
            "rate_limited": self._lifetime_rate_limited,
            "errors": self._lifetime_errors,
        }

    @property
    def service_totals(self) -> dict[str, EndpointStats]:
        """Per-service breakdown keyed by explicit ``service_tag``."""
        with self._lock:
            return dict(self._by_service)

    def _update_rps(self, now: float) -> None:
        cutoff = now - 1.0
        self._call_timestamps = [t for t in self._call_timestamps if t > cutoff]
        current_rps = len(self._call_timestamps)
        if current_rps > self._peak_rps:
            self._peak_rps = current_rps
            self._peak_rps_window_ms = (
                (now - self._call_timestamps[0]) * 1000
                if self._call_timestamps else 0
            )

    @staticmethod
    def _detect_service(caller: str) -> str:
        return detect_service_tag(caller)
