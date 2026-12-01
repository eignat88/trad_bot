from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import logging
import math
import socket
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

from app.config import Settings
from app.config.settings import parse_strict_bool_flag
from app.exchange import retry_budget
from app.models import Candle


class BybitError(RuntimeError):
    pass


class BybitTimeoutError(BybitError):
    pass


class BybitAuthError(BybitError):
    """Fail-closed authentication/authorization failure (review R4-3).

    Raised when the exchange denies a signed request on authentication /
    authorization grounds (``ACCESS_DENIED`` retCode — invalid API key,
    invalid signature, permission denied — or HTTP 401/403). It is always
    fail-closed: no retry, and during order reconciliation it keeps the
    durable order-submit block in place (``UNRESOLVED_BLOCKER``).
    """


class BybitRateLimitError(BybitError):
    """Fail-closed rate-limit outcome (BYBIT_RETRY_BUDGET_HARDENING_V1).

    Raised when the rate-limit retry budget is exhausted, when an open
    breaker cooldown defers the request (P3), or when the retry-storm guard
    suppresses a retry. Callers must treat it as a counted drop — never as a
    signal to retry at another layer (Issue #229).

    SCANNER_AC7 (Phase A — observability only): every raise site that KNOWS
    the structured context attaches it as keyword-only attributes so a
    consumer can record *why* a request was dropped without re-parsing
    free text:

    ``limiter_result``
        ``BREAKER_OPEN`` / ``SKIPPED`` / ``STATE_UNAVAILABLE`` / ``REVOKED``
        (shared-limiter ``GrantResult``) or ``RATE_LIMIT`` (Bybit's own
        rate-limit answer, e.g. ``retCode=10006`` / HTTP 429);
    ``limiter_reason``
        the limiter's reason code (``breaker_cooldown_exceeds_deadline``,
        ``deadline``, ...) or the client's deny reason;
    ``queue_wait_ms``
        time ``acquire`` spent waiting for a token / breaker cooldown, when
        a shared grant was involved;
    ``ret_code``
        Bybit ``retCode`` of the response that exhausted the budget;
    ``telemetry_result``
        the ``BYBIT_API_CALL`` ``result=`` label recorded for this same
        failure (``BYBIT_API_SKIP`` / ``RATE_LIMIT``) — the join key into
        the raw telemetry log.

    Defaults stay ``None``: the exception's message, type and behaviour are
    byte-for-byte unchanged, so every existing handler keeps working.
    """

    def __init__(
        self,
        message: str,
        *,
        limiter_result: str | None = None,
        limiter_reason: str | None = None,
        queue_wait_ms: int | None = None,
        ret_code: int | None = None,
        telemetry_result: str | None = None,
    ) -> None:
        super().__init__(message)
        self.limiter_result = limiter_result
        self.limiter_reason = limiter_reason
        self.queue_wait_ms = queue_wait_ms
        self.ret_code = ret_code
        self.telemetry_result = telemetry_result

    @property
    def limiter_label(self) -> str:
        """Secret-free ``limiter=... reason=... queue_wait_ms=...`` summary.

        Mirrors the wording of the ``BYBIT_API_SKIP`` telemetry record so an
        operator can match a consumer-side skip against the raw log line.
        """
        parts: list[str] = []
        if self.limiter_result:
            parts.append(f"limiter={self.limiter_result}")
        if self.limiter_reason:
            parts.append(f"reason={self.limiter_reason}")
        if self.queue_wait_ms is not None:
            parts.append(f"queue_wait_ms={self.queue_wait_ms}")
        if self.ret_code is not None:
            parts.append(f"ret_code={self.ret_code}")
        return " ".join(parts)


class BybitOrderUncertainError(BybitError):
    """Fail-closed double-submit block (BYBIT_RETRY_BUDGET_HARDENING_V1).

    An identical POST /v5/order/create submission has an INDETERMINATE
    outcome (no response / 5xx / unparseable body): the order may exist
    server-side, so re-sending it is blocked instead of risking a double fill.
    """


class _RateLimiter:
    """Thread-safe token-bucket rate limiter.

    Tokens refill at rps tokens per second up to a burst capacity of 1.
    acquire() blocks until a token is available.
    """

    def __init__(self, rps: float = 10.0) -> None:
        self._rps = max(rps, 0.1)
        self._interval = 1.0 / self._rps
        self._lock = threading.Lock()
        # Start with a token ready so the first acquire() is instant.
        self._last_token_time = time.monotonic() - self._interval
        self._stop_event = threading.Event()

    def acquire(self) -> None:
        """Block until a token is available, then consume it."""
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self._last_token_time
                if elapsed >= self._interval:
                    self._last_token_time = now
                    return
                wait_time = self._interval - elapsed
            # Use Event.wait() instead of time.sleep() to avoid being
            # captured by monkeypatch in tests.
            self._stop_event.wait(timeout=wait_time)
            self._stop_event.clear()


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Telemetry helpers (BYBIT_API_TELEMETRY_V1, Issue #228)
# ---------------------------------------------------------------------------

_telemetry = None


def _get_telemetry():
    """Lazy-load the ApiTelemetry singleton (avoids circular import)."""
    global _telemetry
    if _telemetry is None:
        from app.exchange.api_telemetry import ApiTelemetry
        _telemetry = ApiTelemetry.get_instance()
    return _telemetry


def _new_logical_request_id() -> str:
    """One id per logical request (a full _public_get / create_order call)."""
    return uuid4().hex[:16]


def _record_attempt(
    telemetry: Any,
    *,
    endpoint: str,
    caller: str,
    symbol: Any,
    interval: Any,
    limit: Any,
    duration_ms: float,
    result: str,
    logical_request_id: str,
    attempt_index: int,
    total_attempts: int,
    response: Any = None,
    method: str = "GET",
    ret_code: int | None = None,
    ret_msg: str = "",
    retry_reason: str = "none",
    queue_state: str | None = None,
    queue_wait_ms: float | None = None,
    http_duration_ms: float | None = None,
    retry_backoff_ms: float | None = None,
    logical_total_ms: float | None = None,
    limiter_result: str = "",
    limiter_reason: str = "",
) -> None:
    """Record exactly one HTTP attempt as a BYBIT_API_TELEMETRY_V1 record.

    Fail-open by contract: telemetry is strictly observational, so any
    failure here is swallowed and can never fail or alter a fetch. Only the
    allowlisted scalars reach telemetry — the response is reduced to its
    HTTP status and X-Bapi-Limit* headers, and request payloads, credentials
    and auth headers are never passed in.

    ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.3): when ``queue_state`` is given,
    ONE paired ``BYBIT_QUEUE_TELEMETRY`` record is emitted with the phase
    split (shared-limiter wait / HTTP duration / retry backoff / logical
    total) — a separate record type, the ``BYBIT_API_CALL`` line format is
    untouched.  Without ``queue_state`` no queue record is emitted (paths
    that never queue).
    """
    try:
        telemetry.record_http_attempt(
            endpoint=endpoint, caller=caller, symbol=symbol,
            interval=str(interval), limit=int(limit),
            duration_ms=duration_ms, result=result, ret_msg=str(ret_msg),
            logical_request_id=logical_request_id,
            attempt_index=attempt_index,
            total_attempts=total_attempts,
            method=method,
            ret_code=ret_code,
            retry_reason=retry_reason,
            response=response,
        )
    except Exception:
        pass
    if queue_state is not None:
        try:
            telemetry.record_queue_telemetry(
                logical_request_id=logical_request_id,
                attempt_index=attempt_index,
                caller=caller,
                endpoint=endpoint,
                queue_state=queue_state,
                queue_wait_ms=queue_wait_ms,
                http_duration_ms=http_duration_ms,
                retry_backoff_ms=retry_backoff_ms,
                logical_total_ms=logical_total_ms,
                limiter_result=limiter_result,
                limiter_reason=limiter_reason,
            )
        except Exception:
            pass


def _safe_exc_category(exc: BaseException) -> str:
    """Secret-free telemetry label for a failure: the exception TYPE only.

    Exception messages may embed URLs, auth headers, API keys, signatures or
    the signed request payload, so no ``str(exc)``/``repr(exc)`` may ever
    reach a telemetry record (P1 security follow-up, review PR #232 /
    Issue #228). The exception object itself is never modified or wrapped —
    callers re-raise the identical object with its original traceback.
    """
    return type(exc).__name__


def _response_status(response: Any) -> int | None:
    """Measured HTTP status of a response (None when not exposed)."""
    try:
        from app.exchange.api_telemetry import extract_response_meta
        return extract_response_meta(response).status_code
    except Exception:
        return None


def _http_failure_label(response: Any) -> str:
    """Secret-free label for an HTTP-level failure: ``HTTP <status>``.

    Derived from the measured response status only — never from exception
    text — so the legacy ``retMsg=HTTP <status>`` output stays byte-compatible
    while exception messages can never leak into it. Falls back to the bare
    ``HTTP_ERROR`` category when the response exposes no measurable status.
    """
    status = _response_status(response)
    return f"HTTP {status}" if status is not None else "HTTP_ERROR"


def _http_status_error(status: int | None) -> BybitError:
    """Uniform Bybit error for an HTTP status failure (review R4-5).

    The SAME HTTP status produces the SAME exception contract whether the
    status arrived as a returned response or as a raised
    ``urllib.HTTPError``: ``HTTP 401``/``HTTP 403`` is an authentication /
    authorization failure (:class:`BybitAuthError`), every other status is a
    plain :class:`BybitError`. The message is derived from the measured
    status only — never from exception text.
    """
    if status in (401, 403):
        return BybitAuthError(f"HTTP {status}")
    return BybitError(f"HTTP {status}" if status is not None else "HTTP_ERROR")


def _reconciliation_failure_label(exc: BaseException) -> str:
    """Secret-free category label for a reconciliation query failure.

    Exception text may embed URLs, credentials or signatures (security
    contract of BYBIT_API_TELEMETRY_V1), so only the exception TYPE name is
    used — plus an explicit authentication marker for the two auth shapes
    that are recognisable without reading any message content.
    """
    if isinstance(exc, BybitAuthError):
        return "BybitAuthError: authentication/authorization failed"
    if isinstance(exc, HTTPError) and exc.code in (401, 403):
        return (f"HTTPError: authentication/authorization rejected "
                f"(HTTP {exc.code})")
    return type(exc).__name__


def _send_audited(send, record_failure):
    """Run one HTTP send with a narrow unhandled-failure attempt recorder.

    Guarantees exactly one telemetry record per HTTP attempt (Issue #228,
    review PR #232): the instrumented branches already record
    ``TimeoutError``/``socket.timeout`` (timeout retry), ``URLError``
    (transport retry / fail-fast), ``BybitError`` (HTTP and API errors) and
    ``ValueError`` (malformed JSON), so those propagate untouched and are
    never double-recorded. Any other exception raised while sending the
    request (e.g. ``ConnectionResetError``, ``ConnectionAbortedError``, an
    unexpected transport ``OSError``) is recorded here exactly once and
    re-raised as the identical exception object without retrying. Recording
    is fail-open and can never mask the original failure.

    ``record_failure`` receives the exception only to derive a safe label
    with :func:`_safe_exc_category` (type/category name) — exception text
    must never reach telemetry.
    """
    try:
        return send()
    except (TimeoutError, socket.timeout, URLError):
        # recorded by the established timeout/transport branches
        raise
    except Exception as exc:
        record_failure(exc)
        raise


def _resolve_caller() -> str:
    """Walk the stack to find the first caller outside bybit_client.py."""
    for frame_info in inspect.stack():
        filename = frame_info.filename
        if "bybit_client" not in filename:
            parts = filename.replace("\\", "/").split("/")
            for i, part in enumerate(parts):
                if part == "app":
                    return "/".join(parts[i:])
            return filename
    return "<unknown>"


def _is_rate_limit(ret_msg: str) -> bool:
    """Check if the Bybit response indicates a rate limit."""
    return retry_budget.is_rate_limit_result(0, ret_msg)


# ---------------------------------------------------------------------------
# Shared cross-process limiter bridge (GLOBAL_BYBIT_RATE_LIMITER_V1, Phase 4)
# ---------------------------------------------------------------------------

#: The agreed single-order execution budget for POST /v5/order/create: it is
#: BOTH the HTTP send timeout AND the bound on the shared P0 ``acquire`` wait.
#: Passing ``deadline=None`` to ``acquire`` would instead cap the wait at the
#: limiter's generic ``max_wait_s`` (30 s), letting a saturated bucket or an
#: open breaker stall an order well past the execution timeout. Bounding the
#: acquire with the same envelope guarantees ``limiter wait <= execution
#: timeout`` and keeps the order delay acceptable (fail-closed past it).
_ORDER_EXECUTION_TIMEOUT_S = 10.0


def _limiter_skip_label(grant: Any) -> str:
    """Secret-free telemetry label for a shared-limiter deny (``BYBIT_API_SKIP``).

    Only the grant's result enum, reason code and queue-wait are surfaced —
    never exception text or any secret. ``queue wait`` (``waited_ms``) is the
    time ``acquire`` spent waiting for a token / breaker cooldown, which is
    the figure ops needs when a request is deferred by the shared limiter.
    """
    result = getattr(grant, "result", None)
    label = getattr(result, "value", str(result or ""))
    reason = getattr(grant, "reason", "") or ""
    parts = [f"limiter={label}"]
    if reason:
        parts.append(f"reason={reason}")
    waited = getattr(grant, "waited_ms", None)
    if waited:
        parts.append(f"queue_wait_ms={waited}")
    return " ".join(parts)


def _limiter_outcome_for_class(classification: str) -> str:
    """Map a ``retry_budget`` classification to a shared-limiter outcome.

    The limiter's ``record_result`` accepts only {OK, RATE_LIMIT, TIMEOUT,
    AUTH, ERROR, NOT_SENT, REVOKED}; every terminal non-rate-limit class maps
    to ``ERROR`` so it stays NEUTRAL for the breaker (never re-trips it).
    """
    if classification == retry_budget.CLASS_OK:
        return "OK"
    if classification == retry_budget.CLASS_RATE_LIMIT:
        return "RATE_LIMIT"
    if classification == retry_budget.CLASS_TIMEOUT:
        return "TIMEOUT"
    if classification == retry_budget.CLASS_ACCESS_DENIED:
        return "AUTH"
    # API_ERROR / HTTP_ERROR / PAYLOAD_ERROR / TRANSPORT_ERROR: terminal,
    # never a rate limit → neutral (ERROR) for the breaker accounting.
    return "ERROR"


def _limiter_outcome_for_exception(exc: BaseException) -> str:
    """Map an exception raised by the request path to a limiter outcome.

    ``HTTP 429`` (delivered as a raised ``HTTPError``) is a rate limit;
    ``401/403`` is an auth denial; everything else is a terminal non-rate-limit
    outcome so it can never re-trip the shared breaker.
    """
    if isinstance(exc, BybitAuthError):
        return "AUTH"
    if isinstance(exc, BybitRateLimitError):
        return "RATE_LIMIT"
    if isinstance(exc, BybitTimeoutError):
        return "TIMEOUT"
    if isinstance(exc, BybitOrderUncertainError):
        # Indeterminate POST: terminal, never a rate limit (neutral).
        return "ERROR"
    if isinstance(exc, HTTPError):
        status = _response_status(exc)
        if status == 429:
            return "RATE_LIMIT"
        if status in (401, 403):
            return "AUTH"
        return "ERROR"
    if isinstance(exc, URLError):
        return "ERROR"          # transport failure: terminal, not a rate limit
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "TIMEOUT"
    return "ERROR"


class _Response:
    def __init__(self, response):
        self._response = response

    @property
    def status_code(self):
        """HTTP status of the wrapped response (None when not exposed)."""
        status = getattr(self._response, "status", None)
        if status is None:
            getcode = getattr(self._response, "getcode", None)
            if callable(getcode):
                try:
                    status = getcode()
                except Exception:
                    status = None
        return status

    @property
    def headers(self):
        """Headers of the wrapped response (None when not exposed)."""
        return getattr(self._response, "headers", None)

    def raise_for_status(self) -> None:
        if not 200 <= self._response.status < 300:
            raise BybitError(f"HTTP {self._response.status}")

    def json(self) -> dict[str, Any]:
        return json.loads(self._response.read().decode("utf-8"))


class _UrlSession:
    def get(self, url: str, params: dict[str, Any], timeout: int,
            headers: dict[str, str] | None = None) -> _Response:
        query = urlencode(params)
        if headers is None:
            return _Response(urlopen(url + "?" + query, timeout=timeout))
        # Signed private GET (review R4-3): the caller signs EXACTLY the
        # ``urlencode(params)`` string appended here, so the transmitted
        # query string always matches the X-BAPI-SIGN payload.
        return _Response(urlopen(
            Request(url + "?" + query, headers=headers, method="GET"),
            timeout=timeout))

    def post(self, url: str, data: str, headers: dict[str, str], timeout: int) -> _Response:
        request = Request(url, data=data.encode(), headers=headers, method="POST")
        return _Response(urlopen(request, timeout=timeout))


class BybitClient:
    BASE_URL = "https://api.bybit.com"
    _global_limiter: _RateLimiter | None = None
    _global_limiter_lock: type[threading.Lock] = threading.Lock

    def __init__(self, settings: Settings, session: Any | None = None):
        self.settings = settings
        self.session = session or _UrlSession()
        # GLOBAL_BYBIT_RATE_LIMITER_V1 (Phase 4): lazily-built shared limiter
        # (None until the default-off flag is enabled AND a request needs it).
        self._shared_limiter_obj: Any = None
        self._ensure_global_limiter()

    @classmethod
    def _ensure_global_limiter(cls) -> None:
        """Create the global rate limiter if it does not already exist."""
        if cls._global_limiter is None:
            with cls._global_limiter_lock():
                if cls._global_limiter is None:
                    cls._global_limiter = _RateLimiter(
                        rps=getattr(
                            Settings(),
                            "bybit_rate_limit_rps",
                            10.0,
                        )
                    )

    @classmethod
    def get_global_limiter(cls) -> _RateLimiter:
        """Return the global rate limiter, creating it lazily if needed."""
        cls._ensure_global_limiter()
        assert cls._global_limiter is not None
        return cls._global_limiter

    # ------------------------------------------- shared cross-process limiter
    def _limiter_enabled(self) -> bool:
        """True only when the default-off Phase 4 flag is switched on.

        Issue 231 R1 (strict boolean gate): a MISSING flag means ``False``
        (default-off) and only a real Python ``bool`` is accepted. Strings
        (``"false"`` / ``"true"``), numbers, ``None`` and any other type
        raise an explicit configuration error instead of being coerced —
        ``bool("false")`` is ``True``, so coercion could silently switch
        the shared limiter on. Fail-closed: the error propagates and the
        request path never proceeds on a misconfigured flag.

        Issue 231 R2 (two-factor activation): this flag is the RESOLVED
        activation bit produced by ``load_settings()`` — the ENV variable
        ``GLOBAL_BYBIT_RATE_LIMITER_ENABLED`` may only set it when the
        config file grants ``global_bybit_rate_limiter_allow_env: true``.
        Consumers below therefore never re-read the environment: an
        unauthorized ENV value cannot reach this gate.
        """
        return parse_strict_bool_flag(
            getattr(self.settings,
                    "global_bybit_rate_limiter_enabled", False),
            "global_bybit_rate_limiter_enabled",
        )

    def _shared_limiter(self) -> Any:
        """The process-shared cross-process limiter, or ``None`` when off.

        DEFAULT-OFF (Issue #231): returns ``None`` without touching any shared
        state while ``global_bybit_rate_limiter_enabled`` is false, so the GET
        / POST paths keep their exact Issue #229 behavior. When enabled, the
        limiter is built ONCE per client from the client's settings and then
        coordinates through its state file (flock + epoch fencing) across
        threads and processes — no per-request rebuild.
        """
        if not self._limiter_enabled():
            return None                      # default-off: zero I/O
        if self._shared_limiter_obj is None:
            # Lazy import (avoids a module-import cycle) + build. Construction
            # does no file I/O; the state file is opened on first acquire.
            from app.exchange.global_rate_limiter import (
                GlobalBybitRateLimiter,
                LimiterConfig,
            )
            self._shared_limiter_obj = GlobalBybitRateLimiter(
                LimiterConfig.from_settings(self.settings))
        return self._shared_limiter_obj

    #: Bybit V5 recv-window (ms) for signed private requests.
    RECV_WINDOW_MS = "5000"

    def _sign_headers(self, signed_payload: str) -> dict[str, str]:
        """Bybit V5 request authentication headers (review R4-3).

        ``X-BAPI-SIGN = HMAC_SHA256(secret, timestamp + api_key +
        recv_window + signed_payload)`` where ``signed_payload`` is the
        URL-encoded query string for a GET and the raw request body for a
        POST (Bybit V5 authentication contract). A FRESH timestamp is minted
        for every HTTP attempt so a retried attempt can never carry a stale
        timestamp outside the recv-window. Secret hygiene: the headers are
        passed straight to the transport — they are never logged and never
        recorded in telemetry.
        """
        timestamp = str(int(time.time() * 1000))
        signature = hmac.new(
            self.settings.bybit_api_secret.encode(),
            (timestamp + self.settings.bybit_api_key
             + self.RECV_WINDOW_MS + signed_payload).encode(),
            hashlib.sha256).hexdigest()
        return {
            "X-BAPI-API-KEY": self.settings.bybit_api_key,
            "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": self.RECV_WINDOW_MS,
            "X-BAPI-SIGN": signature,
        }

    def _public_get(
        self, endpoint: str, *, retry_priority: str | None = None,
        deadline_s: float | None = None,
        caller_deadline_at: float | None = None, **params: Any
    ) -> dict[str, Any]:
        """One BUDGETED logical GET request (BYBIT_RETRY_BUDGET_HARDENING_V1).

        ``deadline_s`` (optional, default ``None``) tightens the monotonic
        retry envelope for THIS logical request: the effective deadline is
        ``min(bybit_retry_deadline_s, deadline_s)`` measured from this
        call. It can only SHORTEN the existing envelope — never extend it
        — and it applies even when the global retry deadline is disabled.

        ``caller_deadline_at`` (optional, default ``None``) is the
        enclosing capture's ABSOLUTE monotonic deadline (SRR quote phase,
        Codex P2 PR #263): forwarded verbatim into ``_budgeted_get`` and
        min()-clamped there, so nested calls (instrument lookup →
        orderbook) share ONE immutable anchor and can never re-anchor —
        and thereby never extend — the original budget.

        Every blocking step below (breaker gate, shared-limiter acquire,
        request setup, per-attempt HTTP timeout, retry backoff) re-checks
        the same anchored ``deadline_at``, so no new attempt starts past
        the caller's budget. Omitting both keeps the historical behaviour
        byte-for-byte for every existing caller (SRR quote capture, ME
        A/B/C, HTF, VC).
        """
        return self._budgeted_get(
            endpoint, signed=False, retry_priority=retry_priority,
            caller_deadline_s=deadline_s,
            caller_deadline_at=caller_deadline_at, **params)

    def _private_get(
        self, endpoint: str, *, retry_priority: str | None = None, **params: Any
    ) -> dict[str, Any]:
        """One BUDGETED SIGNED logical GET (Bybit V5 auth contract, R4-3).

        Used for the private order queries (``/v5/order/realtime`` /
        ``/v5/order/history``). Identical retry budget, telemetry and
        deadline semantics as :meth:`_public_get` (same single attempt state
        machine, no nested retries); every HTTP attempt carries a FRESH
        Bybit V5 signature over the exact transmitted query string.

        Authentication failures are fail-closed: an exchange-side
        authentication / authorization answer (``ACCESS_DENIED`` retCode or
        HTTP 401/403) raises :class:`BybitAuthError` and during
        reconciliation keeps the durable order-submit block
        (``UNRESOLVED_BLOCKER``) — nothing is retried and nothing is
        resolved without a verifiable exchange confirmation.
        """
        return self._budgeted_get(
            endpoint, signed=True, retry_priority=retry_priority, **params)

    def _budgeted_get(
        self, endpoint: str, *, signed: bool = False,
        retry_priority: str | None = None,
        caller_deadline_s: float | None = None,
        caller_deadline_at: float | None = None, **params: Any
    ) -> dict[str, Any]:
        """One BUDGETED logical GET request (BYBIT_RETRY_BUDGET_HARDENING_V1).

        A single attempt state machine replaces the former L1 timeout loop ×
        L2 rate-limit loop nesting (Issue #229): for **any** error sequence
        this logical request issues at most :data:`HARD_MAX_ATTEMPTS` (≤3)
        HTTP attempts, and there is no independent retry layer above it —
        consumers must never wrap this call in their own retry loop.

        * classification (``app.exchange.retry_budget``): only ``TIMEOUT``
          and ``RATE_LIMIT`` are retryable; non-rate-limit retCode,
          ``ACCESS_DENIED`` (auth denial / "access too frequent"), other HTTP
          errors, malformed payloads and unhandled transport errors are
          fail-closed — unhandled transport errors propagate as the identical
          exception object;
        * **delivery independence (review R4-5)**: an HTTP status is
          classified identically whether it arrives as a returned response or
          as a raised ``urllib.HTTPError`` — HTTP 429 is ALWAYS a rate limit
          (retryable within caps), HTTP 401/403 is fail-closed
          (:class:`BybitAuthError`), any other status fails closed
          (:class:`BybitError`);
        * a response envelope without a VALID ``retCode`` (review R4-1) is
          ambiguous, never ``OK``: fail-closed payload error, no retry;
        * ``signed=True`` (review R4-3) authenticates every attempt with the
          Bybit V5 signature contract (fresh timestamp per attempt) — the
          budget, telemetry and deadlines are identical;
        * per-priority rate-limit retry caps (P0 3 / P1 2 / P2 2 / P3 1)
          truncated by the unified budget and ``bybit_rate_limit_max_retries``;
        * exponential backoff, bounded and non-decreasing per sequence;
          jitter on the rate-limit class (see
          :class:`~app.exchange.retry_budget.BackoffSchedule`);
        * breaker-aware gating: with an open rate-limit cooldown P3 defers
          the request (fail-closed) and P0/P1/P2 wait, bounded;
        * global retry share per window is counted and capped (storm guard)
          — a denied retry fails closed instead of amplifying the burst;
        * deadline fail-closed: ``bybit_retry_deadline_s`` bounds the whole
          logical request.

        Telemetry parity with BYBIT_API_TELEMETRY_V1 (Issue #228): exactly
        ONE ``BYBIT_API_CALL`` record per HTTP attempt, all attempts sharing
        one ``logical_request_id`` with strictly increasing ``attempt_index``
        and ``retry_reason`` in {none, timeout, rate_limit}.
        """
        # Codex P2 (PR #263 — "anchor the caller deadline before request
        # setup"): the monotonic clock is sampled at function ENTRY and the
        # ABSOLUTE deadline is fixed from that sample BEFORE any potentially
        # blocking setup below (settings reads, limiter/breaker/storm
        # construction, telemetry, _resolve_caller) — preparation time is
        # therefore CHARGED to the budget instead of silently extending it.
        # ``caller_deadline_at`` is the enclosing capture's IMMUTABLE
        # monotonic deadline (SRR quote phase) passed through verbatim:
        # min() can only SHORTEN the envelope and no nested call re-anchors
        # it. ``caller_deadline_s`` (historical relative callers) is
        # anchored from the SAME entry sample.
        anchor_mono = time.monotonic()
        deadline_s = retry_budget.float_setting(
            self.settings, "bybit_retry_deadline_s", 60.0)
        deadline_at = (anchor_mono + deadline_s) if deadline_s > 0 else None
        if caller_deadline_at is not None:
            deadline_at = (
                caller_deadline_at if deadline_at is None
                else min(deadline_at, caller_deadline_at)
            )
        if caller_deadline_s is not None:
            caller_relative_at = anchor_mono + max(0.0, caller_deadline_s)
            deadline_at = (
                caller_relative_at if deadline_at is None
                else min(deadline_at, caller_relative_at)
            )

        budget = max(1, min(
            retry_budget.int_setting(self.settings, "bybit_max_attempts", 3),
            retry_budget.HARD_MAX_ATTEMPTS,
        ))
        rl_max_retries = max(0, retry_budget.int_setting(
            self.settings, "bybit_rate_limit_max_retries", 0))
        timeout_backoff = retry_budget.float_setting(
            self.settings, "bybit_retry_backoff", 1.0)
        rl_backoff = retry_budget.float_setting(
            self.settings, "bybit_rate_limit_retry_backoff", 0.5)
        cooldown_s = retry_budget.float_setting(
            self.settings, "bybit_rate_limit_cooldown_s", 2.0)
        max_wait_s = retry_budget.float_setting(
            self.settings, "bybit_breaker_max_wait_s", 30.0)

        priority = retry_budget.resolve_priority(retry_priority, endpoint)
        rl_retry_cap = min(retry_budget.rl_retry_cap(priority), rl_max_retries)

        limiter = self.get_global_limiter()
        breaker = retry_budget.get_breaker()
        storm = retry_budget.get_storm_guard()
        storm.configure(
            window_s=retry_budget.float_setting(
                self.settings, "bybit_retry_storm_window_s", 60.0),
            max_retries=retry_budget.int_setting(
                self.settings, "bybit_retry_storm_max_retries", 30),
            max_share=retry_budget.float_setting(
                self.settings, "bybit_retry_storm_max_share", 0.5),
        )
        schedule = retry_budget.BackoffSchedule(timeout_backoff, rl_backoff)

        # BYBIT_API_TELEMETRY_V1: one logical request spans every HTTP
        # attempt below; each send is recorded exactly once with a strictly
        # increasing attempt_index sharing this logical_request_id.
        logical_request_id = _new_logical_request_id()
        telemetry = _get_telemetry()
        caller = _resolve_caller()
        symbol = params.get("symbol", endpoint)
        interval = params.get("interval", "")
        limit = params.get("limit", 0)
        # The absolute deadline was anchored at function ENTRY (see the
        # anchor block above): every consumer below — breaker gate, limiter
        # acquire, per-attempt timeout, the pre-send checks — enforces the
        # SAME immutable deadline, caller budget included. Nothing here
        # re-samples the clock for ``deadline_at``.

        attempt_index = 0
        sends_made = 0
        rl_retries_used = 0
        timeout_retries_used = 0
        last_class: str | None = None
        last_error: BaseException | None = None
        # SCANNER_AC7 (Phase A — observability only): retCode of the last
        # Bybit rate-limit RESPONSE seen by this logical request (10006, or
        # None for HTTP 429 which carries no body). It is only surfaced on
        # the terminal BybitRateLimitError so a consumer can record WHICH
        # code produced the skip; it never affects classification, budget,
        # backoff or the number of attempts.
        last_rl_ret_code: int | None = None

        def send_once(retry_reason: str, attempt_timeout: float,
                      backoff_ms: float | None = None):
            """One HTTP attempt + exactly one telemetry record (Issue #228)."""
            nonlocal sends_made
            t_start = time.monotonic()
            # ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.3): per-attempt queue
            # accounting; ``rec`` below emits it paired with the attempt
            # record.  ``state=DISABLED`` (limiter off) is explicit and
            # NEVER mixed with a zero-wait grant; ``wait_ms`` is the SHARED
            # limiter wait only; ``sent`` distinguishes a real HTTP attempt
            # (measured duration) from a pre-send denial.
            queue_info: dict[str, Any] = {
                "state": "DISABLED",
                "wait_ms": None,
                "sent": False,
                "http_ms": None,
                "backoff_ms": backoff_ms,
                "limiter_result": "",
                "limiter_reason": "",
            }

            def rec(result: str, *, response: Any = None,
                    ret_code: int | None = None, ret_msg: str = "") -> None:
                now_mono = time.monotonic()
                _record_attempt(
                    telemetry, response=response,
                    endpoint=endpoint, caller=caller, symbol=symbol,
                    interval=interval, limit=limit,
                    duration_ms=(now_mono - t_start) * 1000,
                    result=result, ret_msg=ret_msg,
                    logical_request_id=logical_request_id,
                    attempt_index=attempt_index,
                    total_attempts=budget,
                    ret_code=ret_code,
                    retry_reason=retry_reason,
                    queue_state=queue_info["state"],
                    queue_wait_ms=queue_info["wait_ms"],
                    # ME_RUNTIME_TELEMETRY_EXTENSION_V1 (review 3.3):
                    # http_duration is measured STRICTLY around the
                    # transport call (see ``send`` below) — it never
                    # includes the limiter wait, the retry backoff or the
                    # post-response processing.
                    http_duration_ms=queue_info["http_ms"],
                    retry_backoff_ms=queue_info["backoff_ms"],
                    logical_total_ms=(now_mono - anchor_mono) * 1000,
                    limiter_result=queue_info["limiter_result"],
                    limiter_reason=queue_info["limiter_reason"],
                )

            def _deny_expired_before_send() -> None:
                """Fail closed on an expired ABSOLUTE deadline (Codex P2).

                Called AFTER the blocking shared-limiter ``acquire`` /
                ``prepare_send`` and directly before the HTTP send: no
                request leaves, the already-acquired grant (if any) is
                finalized exactly once as ``NOT_SENT`` (the same
                pre-send denial contract as the order path), telemetry
                keeps its ``BYBIT_API_SKIP`` record, and the denial
                follows the existing ``retry deadline exceeded``
                exception contract (backward compatible).
                """
                if shared is not None and grant is not None:
                    try:
                        shared.record_result(grant.grant_id, priority,
                                             "NOT_SENT")
                    except Exception:  # never mask the denial
                        logger.warning(
                            "%s: shared limiter record_result failed on %s "
                            "(outcome=NOT_SENT)", symbol, endpoint)
                rec("BYBIT_API_SKIP",
                    ret_msg="deadline exceeded before send")
                deny("retry deadline exceeded")

            # --- Phase 4: shared cross-process limiter gate (default-off) ---
            # acquire → prepare_send BEFORE the attempt, record_result after.
            # Any limiter deny/error is FAIL_CLOSED: no HTTP attempt leaves
            # and the logical request stops (never retried at another layer).
            shared = None
            grant = None
            if self._limiter_enabled():
                try:
                    shared = self._shared_limiter()
                    # Issue #253 (max_wait_s contract): the configured
                    # ``global_limiter_max_wait_s`` is an UPPER BOUND for
                    # EVERY caller, not only for ``deadline=None``. Without
                    # this min() the GET path's retry deadline (60 s by
                    # default) silently extends a shared-limiter wait to 60 s
                    # while the documented contract says 30 s — a divergence
                    # that both stalls the caller and hides the configured
                    # figure from operators. Read from the resolved settings
                    # so the bound holds for any limiter implementation.
                    max_wait_s = float(getattr(
                        self.settings, "global_limiter_max_wait_s", 0.0) or 0.0)
                    # ``deadline_at`` is None when the caller disabled the
                    # retry deadline (``bybit_retry_deadline_s <= 0``) — a
                    # supported configuration. min(None, float) would raise
                    # TypeError, which this handler converts into a
                    # BybitRateLimitError and would break EVERY budgeted GET,
                    # so the configured limiter wait alone bounds the acquire
                    # in that case.
                    acquire_deadline = deadline_at
                    if max_wait_s > 0:
                        acquire_deadline = (
                            min(deadline_at, t_start + max_wait_s)
                            if deadline_at is not None
                            else t_start + max_wait_s
                        )
                    grant = shared.acquire(
                        priority, deadline=acquire_deadline,
                        logical_request_id=logical_request_id)
                except Exception as _limiter_exc:
                    queue_info.update(
                        state="ERROR",
                        limiter_result="LIMITER_UNAVAILABLE",
                        limiter_reason=f"limiter_error:{type(_limiter_exc).__name__}",
                    )
                    rec("BYBIT_API_SKIP",
                        ret_msg=f"limiter_error:{type(_limiter_exc).__name__}")
                    raise BybitRateLimitError(
                        f"{symbol}: {endpoint} shared rate limiter unavailable "
                        f"({type(_limiter_exc).__name__}) — not sent "
                        "(fail-closed)",
                        limiter_result="LIMITER_UNAVAILABLE",
                        limiter_reason=f"limiter_error:{type(_limiter_exc).__name__}",
                        telemetry_result="BYBIT_API_SKIP",
                    ) from _limiter_exc
                if not grant.granted:
                    queue_info.update(
                        state="DENIED",
                        wait_ms=grant.waited_ms,
                        limiter_result=grant.result.value,
                        limiter_reason=grant.reason or "",
                    )
                    rec("BYBIT_API_SKIP", ret_msg=_limiter_skip_label(grant))
                    raise BybitRateLimitError(
                        f"{symbol}: {endpoint} deferred by shared rate limiter "
                        f"({grant.result.value}"
                        + (f": {grant.reason}" if grant.reason else "")
                        + ") — not sent (fail-closed)",
                        # SCANNER_AC7 Phase A: structured copy of the exact
                        # BYBIT_API_SKIP telemetry label (result/reason/wait).
                        limiter_result=grant.result.value,
                        limiter_reason=grant.reason or None,
                        queue_wait_ms=grant.waited_ms,
                        telemetry_result="BYBIT_API_SKIP",
                    )
                # ME_RUNTIME_TELEMETRY_EXTENSION_V1: the grant is real from
                # here on — every later record of THIS attempt (including a
                # pre-send deadline denial) reports the measured queue wait.
                queue_info.update(
                    state="GRANTED",
                    wait_ms=grant.waited_ms,
                    limiter_result=grant.result.value,
                    limiter_reason=grant.reason or "",
                )
                # Codex P2 (PR #263 discussion r4479576051): re-check the
                # absolute deadline right AFTER the blocking acquire and
                # BEFORE preparing the send — an expired budget never
                # reaches prepare_send, let alone HTTP.
                if (deadline_at is not None
                        and time.monotonic() >= deadline_at):
                    _deny_expired_before_send()
                if not shared.prepare_send(grant.grant_id):
                    shared.record_result(grant.grant_id, priority, "REVOKED")
                    queue_info.update(
                        state="REVOKED",
                        wait_ms=grant.waited_ms,
                        limiter_result="REVOKED",
                        limiter_reason="grant_revoked",
                    )
                    rec("BYBIT_API_SKIP",
                        ret_msg="limiter grant revoked before send")
                    raise BybitRateLimitError(
                        f"{symbol}: {endpoint} limiter grant revoked before "
                        "send (epoch moved) — not sent (fail-closed)",
                        limiter_result="REVOKED",
                        limiter_reason="grant_revoked",
                        queue_wait_ms=grant.waited_ms,
                        telemetry_result="BYBIT_API_SKIP",
                    )
                # The queue wait is excluded from the HTTP-attempt duration.
                t_start = time.monotonic()

            # Codex P2 (PR #263 discussion r4479576051): FINAL re-check of
            # the absolute deadline immediately before the HTTP send —
            # after the blocking shared-limiter acquire + prepare_send —
            # and the transport timeout is recomputed from the ACTUALLY
            # remaining time, never the pre-acquire figure. Without this,
            # an acquire/prepare_send that consumed the caller budget
            # would still emit HTTP with the stale attempt_timeout and
            # outlive the caller's capture window.
            if deadline_at is not None:
                remaining_s = deadline_at - time.monotonic()
                if remaining_s <= 0:
                    _deny_expired_before_send()
                attempt_timeout = min(attempt_timeout, remaining_s)

            sends_made += 1          # an actual HTTP attempt is about to go out
            queue_info["sent"] = True

            def attempt_once():
                # SCANNER_AC7 Phase A: remember the retCode of the last
                # rate-limit RESPONSE (bound in _budgeted_get, see above).
                nonlocal last_rl_ret_code

                def send():
                    # Review 3.3: ``http_duration_ms`` is measured STRICTLY
                    # around the transport call — limiter wait (already
                    # spent), retry backoff (paid by the NEXT attempt) and
                    # the response processing after this call are all
                    # excluded.  The span is captured in ``finally`` so a
                    # timeout/transport failure still reports the time the
                    # transport actually consumed.
                    t_http_start = time.monotonic()
                    try:
                        if not signed:
                            return self.session.get(
                                self.BASE_URL + endpoint, params=params,
                                timeout=attempt_timeout)
                        # Private endpoint (review R4-3): every HTTP attempt is
                        # authenticated with a FRESH Bybit V5 signature computed over
                        # exactly the query string the transport transmits.
                        return self.session.get(
                            self.BASE_URL + endpoint, params=params,
                            timeout=attempt_timeout,
                            headers=self._sign_headers(urlencode(params)))
                    finally:
                        queue_info["http_ms"] = (
                            time.monotonic() - t_http_start) * 1000

                try:
                    response = _send_audited(
                        send,
                        lambda exc: rec(
                            "ERROR", ret_msg=_safe_exc_category(exc)),
                    )
                except (TimeoutError, socket.timeout) as exc:
                    rec("TIMEOUT")
                    return None, retry_budget.CLASS_TIMEOUT, exc
                except HTTPError as exc:
                    # Review R4-5: an HTTP status delivered as a raised
                    # ``urllib.HTTPError`` is classified EXACTLY like the same
                    # status on a returned response — HTTP 429 is a rate limit
                    # regardless of the delivery mechanism (retryable within the
                    # budget/caps), every other status fails closed.
                    status = _response_status(exc)
                    if status == 429:
                        rec("RATE_LIMIT", response=exc,
                            ret_msg=_http_failure_label(exc))
                        last_rl_ret_code = None  # HTTP 429 has no body retCode
                        return None, retry_budget.CLASS_RATE_LIMIT, None
                    rec("ERROR", response=exc, ret_msg=_http_failure_label(exc))
                    raise _http_status_error(status) from exc
                except URLError as exc:
                    if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                        rec("TIMEOUT")
                        return None, retry_budget.CLASS_TIMEOUT, exc
                    # Non-timeout transport failure: record the attempt and keep
                    # the fail-fast behavior (no retry).
                    rec("ERROR")
                    raise
                status = _response_status(response)
                if status == 429:
                    # HTTP 429 is a rate limit (Issue #229 classification table):
                    # retryable within the budget/caps, unlike other HTTP errors.
                    rec("RATE_LIMIT", response=response,
                        ret_msg=_http_failure_label(response))
                    last_rl_ret_code = None  # HTTP 429 has no body retCode
                    return None, retry_budget.CLASS_RATE_LIMIT, None
                try:
                    response.raise_for_status()
                except Exception:
                    # HTTP-level failure: record the attempt with a secret-free
                    # label derived from the measured response status — never
                    # str(exc) — and keep the fail-fast propagation of the
                    # identical exception (403 stays fail-closed, no retry).
                    rec("ERROR", response=response,
                        ret_msg=_http_failure_label(response))
                    raise
                try:
                    payload = response.json()
                except Exception:
                    # Any payload failure (malformed JSON body or an unexpected
                    # decode/shape exception): record the attempt once and
                    # re-raise unchanged (fail-closed, no retry).
                    rec("ERROR", response=response)
                    raise

                # Review R4-1: a body without a VALID retCode is an AMBIGUOUS
                # answer — it is never classified as OK and never retried.
                if not isinstance(payload, dict):
                    rec("ERROR", response=response,
                        ret_msg="malformed response envelope (not a JSON object)")
                    raise BybitError(
                        f"{symbol}: malformed Bybit response on {endpoint} "
                        "(body is not a result envelope)")
                ret_code = payload.get("retCode")
                ret_msg = payload.get("retMsg", "")
                if not retry_budget.is_valid_ret_code(ret_code):
                    rec("ERROR", response=response,
                        ret_msg="malformed response envelope (missing/invalid retCode)")
                    raise BybitError(
                        f"{symbol}: ambiguous Bybit response on {endpoint} "
                        "(missing/invalid retCode)")

                classification = retry_budget.classify_api_result(ret_code, ret_msg)
                if classification == retry_budget.CLASS_OK:
                    rec("OK", response=response, ret_code=ret_code)
                    return payload, retry_budget.CLASS_OK, None
                if classification == retry_budget.CLASS_RATE_LIMIT:
                    rec("RATE_LIMIT", response=response,
                        ret_msg=ret_msg, ret_code=ret_code)
                    # SCANNER_AC7 Phase A: retain the Bybit code (10006) for
                    # the terminal error — observability only.
                    last_rl_ret_code = ret_code
                    return None, retry_budget.CLASS_RATE_LIMIT, None
                # API_ERROR / ACCESS_DENIED: fail-closed, NO retry (Issue #229).
                rec("ERROR", response=response, ret_msg=ret_msg, ret_code=ret_code)
                if classification == retry_budget.CLASS_ACCESS_DENIED:
                    raise BybitAuthError(ret_msg or "access denied")
                raise BybitError(ret_msg or "Bybit request failed")

            # Exactly ONE shared-limiter record_result per acquired grant,
            # on EVERY exit (return OR raise). Disabled ⇒ grant is None ⇒
            # this block is a no-op (Issue #229 parity preserved).
            limiter_outcome = "ERROR"
            try:
                payload, cls, err = attempt_once()
                limiter_outcome = _limiter_outcome_for_class(cls)
                return payload, cls, err
            except Exception as _exc:
                limiter_outcome = _limiter_outcome_for_exception(_exc)
                raise
            finally:
                if shared is not None and grant is not None:
                    try:
                        shared.record_result(grant.grant_id, priority,
                                             limiter_outcome)
                    except Exception:  # never mask the request outcome
                        logger.warning(
                            "%s: shared limiter record_result failed on %s "
                            "(outcome=%s)", symbol, endpoint, limiter_outcome)

        def record_skip(ret_msg: str) -> None:
            """Secret-free ``BYBIT_API_SKIP`` telemetry for a pre-send denial.

            Emitted when the anchored deadline expired BEFORE the first
            HTTP attempt (request setup consumed the budget — Codex P2
            PR #263) so the skip stays observable in telemetry. Fail-open
            by contract, like every other telemetry record: it can never
            alter the request outcome.
            """
            _record_attempt(
                telemetry, response=None,
                endpoint=endpoint, caller=caller, symbol=symbol,
                interval=interval, limit=limit,
                duration_ms=(time.monotonic() - anchor_mono) * 1000,
                result="BYBIT_API_SKIP", ret_msg=ret_msg,
                logical_request_id=logical_request_id,
                attempt_index=attempt_index, total_attempts=budget,
                retry_reason=retry_reason,
                # ME_RUNTIME_TELEMETRY_EXTENSION_V1: no gate was reached —
                # explicit NOT_ATTEMPTED, never a fake zero-wait grant.
                queue_state="NOT_ATTEMPTED",
                queue_wait_ms=None,
                http_duration_ms=None,
                retry_backoff_ms=None,
                logical_total_ms=(time.monotonic() - anchor_mono) * 1000,
            )

        def deny(reason: str) -> None:
            """Fail closed: no further attempt (budget/cap/guard/deadline)."""
            if last_class == retry_budget.CLASS_RATE_LIMIT:
                raise BybitRateLimitError(
                    f"{symbol}: Rate limited on {endpoint} after "
                    f"{sends_made} attempt(s) ({reason})",
                    # SCANNER_AC7 Phase A: the terminal rate-limit denial
                    # carries the Bybit retCode (10006) seen in the last
                    # response plus the telemetry result recorded for it.
                    limiter_result="RATE_LIMIT",
                    limiter_reason=reason,
                    ret_code=last_rl_ret_code,
                    telemetry_result="RATE_LIMIT",
                )
            if reason == "attempt budget":
                # legacy concise message, preserved byte-for-bit
                raise BybitTimeoutError(
                    f"{symbol}: Bybit request timed out after {budget} attempts"
                ) from last_error
            raise BybitTimeoutError(
                f"{symbol}: Bybit request timed out on {endpoint} after "
                f"{sends_made} attempt(s) ({reason})"
            ) from last_error

        # ME_RUNTIME_TELEMETRY_EXTENSION_V1: backoff slept BEFORE the next
        # attempt (0 for the first one), reported on its queue record.
        last_backoff_ms = 0.0
        while True:
            attempt_index += 1
            is_retry = attempt_index > 1
            retry_reason = (
                "none" if not is_retry else (
                    "rate_limit" if last_class == retry_budget.CLASS_RATE_LIMIT
                    else "timeout"
                )
            )

            # Fail-closed gating BEFORE the attempt (Issue #229 storm guard):
            # deadline and the bounded global retry share govern retries.
            if is_retry:
                if deadline_at is not None and time.monotonic() >= deadline_at:
                    deny("retry deadline exceeded")
                if not storm.allow_retry():
                    deny("storm guard: retry share capped")
            # Breaker-aware gating: P3 defers while a cooldown is open,
            # P0/P1/P2 wait (bounded) and only leave after the cooldown.
            breaker.gate(priority, max_wait_s=max_wait_s, sleep=time.sleep)
            limiter.acquire()

            # Review #5709376849 (P2 — retry deadline): the deadline is
            # re-checked AFTER every blocking wait (breaker gate, limiter)
            # and before the HTTP send, and the network timeout is bounded
            # by the remaining operation time — an attempt may never outlive
            # the logical operation's deadline.
            attempt_timeout = float(self.settings.bybit_timeout)
            if deadline_at is not None:
                remaining_s = deadline_at - time.monotonic()
                if remaining_s <= 0:
                    # Codex P2 (PR #263): the budget was consumed by
                    # request SETUP after the entry anchor (telemetry,
                    # _resolve_caller, ...) — refuse BEFORE the send and
                    # keep the skip observable; no HTTP leaves.
                    record_skip("deadline exceeded before send")
                    deny("retry deadline exceeded")
                attempt_timeout = min(attempt_timeout, remaining_s)

            storm.note_attempt(is_retry=is_retry)
            payload, classification, error = send_once(
                retry_reason, attempt_timeout, last_backoff_ms)
            if classification == retry_budget.CLASS_OK:
                return payload
            last_class, last_error = classification, error
            if last_class == retry_budget.CLASS_RATE_LIMIT:
                # Open the process-local breaker cooldown: retries may only
                # leave after it (P3 defers entirely) — breaker-aware gating.
                breaker.trip(cooldown_s)

            # Unified retry decision (single place, no nested loops).
            if attempt_index >= budget:
                deny("attempt budget")
            if (last_class == retry_budget.CLASS_RATE_LIMIT
                    and rl_retries_used >= rl_retry_cap):
                deny("rate-limit retry cap")

            if last_class == retry_budget.CLASS_RATE_LIMIT:
                rl_retries_used += 1
                delay = schedule.next_delay(
                    retry_budget.CLASS_RATE_LIMIT, rl_retries_used)
                logger.warning(
                    "%s: Rate limited on %s (attempt %d/%d), retrying in %.2fs",
                    symbol, endpoint, rl_retries_used, rl_retry_cap, delay,
                )
            else:
                timeout_retries_used += 1
                delay = schedule.next_delay(
                    retry_budget.CLASS_TIMEOUT, timeout_retries_used)
                logger.warning(
                    "%s: Bybit timeout, retry %d/%d", symbol, attempt_index, budget)
            last_backoff_ms = delay * 1000.0
            time.sleep(delay)

    def get_klines(self, symbol: str, interval: str = "5", limit: int = 200) -> list[Candle]:
        payload = self._public_get("/v5/market/kline", category="linear", symbol=symbol,
                                   interval=interval, limit=limit)
        rows = payload["result"]["list"]
        rows.reverse()
        return [Candle(int(r[0]), *(float(value) for value in r[1:6])) for r in rows]

    def get_klines_range(
        self, symbol: str, interval: str = "5", *, start_ms: int, end_ms: int,
        page_size: int = 1000, max_pages: int = 200,
    ) -> list[Candle]:
        """Read historical candles with explicit inclusive millisecond bounds.

        Separate from get_klines(): trading callers retain their existing
        latest-N behavior. Bybit returns pages newest-first; this method
        paginates the requested ``[start_ms, end_ms]`` range in bounded pages
        and returns unique ascending candle opens, never fabricating gaps.

        Error contract (fail closed):

        * a transport, API or payload-shape error RAISES and no partial
          history is returned, so a transient failure can never finalize a
          historical outcome from half a window;
        * a malformed or off-grid row is explicitly rejected (counted and
          logged) and never synthesized — the caller's completeness check
          then reports the gap instead of receiving invented OHLC;
        * pagination is bounded: at most ``max_pages`` requests per call.
        """
        try:
            minutes = int(interval)
        except (TypeError, ValueError):
            raise ValueError(
                "get_klines_range supports minute intervals only, "
                f"got {interval!r}")
        if minutes <= 0 or minutes > 1440:
            raise ValueError("get_klines_range requires a positive minute interval")
        start_ms, end_ms = int(start_ms), int(end_ms)
        if end_ms < start_ms:
            return []
        # Bybit API hard cap is 1000 rows per request.
        page_size = max(1, min(int(page_size), 1000))
        step_ms = minutes * 60_000
        out: dict[int, Candle] = {}
        rejected = 0
        pages = 0
        page_start = start_ms
        while page_start <= end_ms:
            pages += 1
            if pages > max_pages:
                # Explicit request-count bound: pagination can never spin.
                raise BybitError(
                    f"{symbol}: kline range fetch exceeded {max_pages} pages")
            # Inclusive API boundaries; each page covers at most page_size bars.
            page_end = min(end_ms, page_start + page_size * step_ms - 1)
            limit = min(page_size, (page_end - page_start) // step_ms + 1)
            payload = self._public_get(
                "/v5/market/kline", category="linear", symbol=symbol,
                interval=interval, start=page_start, end=page_end, limit=limit,
            )
            result = payload.get("result")
            rows = result.get("list") if isinstance(result, dict) else None
            if not isinstance(rows, list):
                raise BybitError(
                    f"{symbol}: malformed kline payload: "
                    "result.list must be a JSON array")
            for row in rows:
                parsed = self._parse_range_row(row, step_ms=step_ms)
                if parsed is None:
                    rejected += 1
                    continue
                ts, candle = parsed
                if page_start <= ts <= page_end:
                    out[ts] = candle     # dedup on (symbol, interval, open)
            # Explicit forward progress regardless of empty/duplicate pages.
            page_start = page_end + 1
        if rejected:
            logger.warning(
                "%s: rejected %d malformed/off-grid kline rows in range fetch",
                symbol, rejected)
        return [out[ts] for ts in sorted(out)]

    @staticmethod
    def _parse_range_row(
        row: Any, *, step_ms: int,
    ) -> tuple[int, Candle] | None:
        """Validate one raw kline row; ``None`` means reject, never synthesize.

        A row must be a 6+ element sequence with an integer open timestamp on
        the interval grid and finite numeric OHLC values.
        """
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            return None
        try:
            ts = int(row[0])
            values = [float(value) for value in row[1:6]]
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if ts < 0 or ts % step_ms != 0:
            return None
        if not all(math.isfinite(value) for value in values):
            return None
        return ts, Candle(ts, *values)

    def get_open_interest(self, symbol: str, interval: str = "5min", limit: int = 200) -> list[tuple[int, float]]:
        payload = self._public_get("/v5/market/open-interest", category="linear", symbol=symbol,
                                   intervalTime=interval, limit=limit)
        rows = [(int(r["timestamp"]), float(r["openInterest"])) for r in payload["result"]["list"]]
        return sorted(rows)

    def get_funding_rate(self, symbol: str) -> float:
        payload = self._public_get("/v5/market/funding/history", category="linear", symbol=symbol, limit=1)
        rows = payload["result"]["list"]
        return float(rows[0]["fundingRate"]) * 100.0 if rows else 0.0

    def get_linear_instruments(self, quote_coin: str = "USDT") -> list[dict[str, Any]]:
        """Return all actively trading linear perpetuals for a quote coin."""
        instruments: list[dict[str, Any]] = []
        cursor = ""
        while True:
            params: dict[str, Any] = {"category": "linear", "limit": 1000}
            if cursor:
                params["cursor"] = cursor
            result = self._public_get("/v5/market/instruments-info", **params)["result"]
            instruments.extend(
                row for row in result.get("list", [])
                if row.get("status") == "Trading"
                and row.get("quoteCoin") == quote_coin
                and row.get("contractType") == "LinearPerpetual"
            )
            next_cursor = result.get("nextPageCursor", "")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return instruments

    def get_tickers_timed(
        self, category: str = "linear",
    ) -> tuple[list[dict[str, Any]], int | None, int | None]:
        """Return the category's 24h statistics rows plus the two distinct
        timestamps (ME_RUNTIME_TELEMETRY_EXTENSION_V1, review 3.4 — checked
        against the Bybit V5 unified response contract):

        * ``exchange_response_ts_ms`` — the response's ``time`` field: the
          SERVER's response-generation instant.  It is NOT the moment any
          specific quote last changed and is never presented as one.
        * ``source_event_ts_ms`` — the instant the returned quotes last
          changed.  ``/v5/market/tickers`` carries NO per-symbol quote
          timestamp in the V5 contract, so this is ALWAYS ``None`` here:
          unmeasurable stays unmeasured, never fabricated.

        No extra REST call is made: both ride the existing response.
        """
        payload = self._public_get("/v5/market/tickers", category=category)
        result = payload["result"]
        exchange_ms: int | None = None
        try:
            # V5 unified contract: ``time`` is TOP LEVEL (sibling of
            # retCode/result).  A ``result.time`` is tolerated as a variant
            # of the same EXCHANGE-RESPONSE clock — still never a source
            # event time.
            raw_time = payload.get("time")
            if raw_time is None:
                raw_time = result.get("time")
            if raw_time is not None:
                exchange_ms = int(raw_time)
        except (TypeError, ValueError):
            exchange_ms = None
        return result.get("list", []), exchange_ms, None

    def get_tickers(self, category: str = "linear") -> list[dict[str, Any]]:
        """Return the latest 24-hour market statistics for a category."""
        rows, _exchange_ts, _event_ts = self.get_tickers_timed(category)
        return rows

    def get_liquid_symbols(
        self,
        top_n: int = 50,
        min_turnover_24h: float = 10_000_000.0,
        min_volume_24h: float = 0.0,
        quote_coin: str = "USDT",
    ) -> list[str]:
        """Select active USDT perpetuals, ranked by their 24-hour turnover."""
        return [row["symbol"] for row in self.get_liquid_instruments(
            top_n=top_n,
            min_turnover_24h=min_turnover_24h,
            min_volume_24h=min_volume_24h,
            quote_coin=quote_coin,
        )]

    def get_liquid_instruments(
        self,
        top_n: int = 50,
        min_turnover_24h: float = 10_000_000.0,
        min_volume_24h: float = 0.0,
        quote_coin: str = "USDT",
    ) -> list[dict[str, str | float | int]]:
        """Return ranked liquid perpetuals together with selection metadata."""
        eligible = {row["symbol"] for row in self.get_linear_instruments(quote_coin)}
        liquid: list[tuple[str, float, float]] = []
        for ticker in self.get_tickers("linear"):
            symbol = ticker.get("symbol")
            try:
                turnover = float(ticker.get("turnover24h", 0))
                volume = float(ticker.get("volume24h", 0))
            except (TypeError, ValueError):
                continue
            if (symbol in eligible and turnover >= min_turnover_24h
                    and volume >= min_volume_24h):
                liquid.append((symbol, turnover, volume))
        liquid.sort(key=lambda item: (-item[1], item[0]))
        return [
            {
                "symbol": symbol,
                "turnover_24h": turnover,
                "volume_24h": volume,
                "rank": rank,
            }
            for rank, (symbol, turnover, volume) in enumerate(liquid[:top_n], start=1)
        ]

    def create_order(self, symbol: str, side: str, qty: float, order_type: str = "Market",
                     order_link_id: str | None = None) -> dict[str, Any]:
        """Submit one order as a SINGLE non-retryable POST attempt.

        BYBIT_RETRY_BUDGET_HARDENING_V1 (Issue #229): ``POST
        /v5/order/create`` is non-idempotent — this method NEVER retries and
        no retry layer may wrap it.

        Code review #5709376849 (P1): every submission carries a unique
        client order id (``orderLinkId``) recorded in the persistent
        order-submit journal before the send — the safe operation identity
        used for reconciliation. An identical submission whose outcome is
        indeterminate (timeout / transport failure / 5xx / unparseable body —
        the order may already exist server-side) is blocked fail-closed and
        is NEVER released by a timer: only definitive evidence (the parsed
        API result itself, an HTTP 4xx rejection, or an explicit
        reconciliation against the exchange) lifts the block.
        """
        if self.settings.trading_mode != "live" or not self.settings.live_trading_enabled:
            raise RuntimeError("live order rejected: both live mode and explicit switch are required")
        if not self.settings.bybit_api_key or not self.settings.bybit_api_secret:
            raise RuntimeError("Bybit credentials are required for live trading")

        guard = retry_budget.get_order_guard()
        guard.configure(
            retry_budget.str_setting(
                self.settings, "bybit_order_submit_journal_path", "")
            or retry_budget.ORDER_JOURNAL_DEFAULT_PATH)
        fingerprint = (str(symbol), str(side), str(qty), str(order_type))
        olink = str(order_link_id) if order_link_id else f"rb{uuid4().hex[:32]}"

        # BYBIT_API_TELEMETRY_V1 + Phase 4 request identity (hoisted above the
        # limiter gate so a shared-limiter skip can be instrumented).
        logical_request_id = _new_logical_request_id()
        telemetry = _get_telemetry()
        caller = _resolve_caller()
        t_start = time.monotonic()

        # ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.3): exactly ONE gate-level
        # queue record per order submission (this path is single-attempt and
        # never retried).  ``DISABLED`` (limiter off) is explicit and never
        # mixed with a zero-wait grant.
        order_queue_state = "DISABLED"
        order_queue_wait: float | None = None
        order_t_send: float | None = None
        # Review 3.3: the submission's HTTP duration is measured STRICTLY
        # around the transport call inside _create_order_attempt — never
        # including the limiter wait or the pre/post processing.
        order_http_span: dict[str, float] = {}

        def _emit_order_queue(http_ms: float | None) -> None:
            try:
                telemetry.record_queue_telemetry(
                    logical_request_id=logical_request_id,
                    attempt_index=1,
                    caller=caller,
                    endpoint="/v5/order/create",
                    queue_state=order_queue_state,
                    queue_wait_ms=order_queue_wait,
                    http_duration_ms=http_ms,
                    retry_backoff_ms=None,
                    logical_total_ms=(time.monotonic() - t_start) * 1000,
                    limiter_result=(
                        "" if order_queue_state == "GRANTED"
                        else order_queue_state
                    ),
                    limiter_reason="",
                )
            except Exception:  # pragma: no cover - telemetry is fail-open
                pass

        # Phase 4 (GLOBAL_BYBIT_RATE_LIMITER_V1): shared acquire at P0 BEFORE
        # the durable guard reservation. DEFAULT-OFF ⇒ shared is None and this
        # whole block is skipped (Issue #229 parity). A limiter deny/error is
        # FAIL_CLOSED: no guard entry is created and no HTTP send leaves.
        shared = None
        grant = None
        if self._limiter_enabled():
            try:
                shared = self._shared_limiter()
                grant = shared.acquire(
                    "P0", deadline=time.monotonic() + _ORDER_EXECUTION_TIMEOUT_S,
                    logical_request_id=logical_request_id)
            except Exception as _limiter_exc:
                order_queue_state = "ERROR"
                _emit_order_queue(None)
                _record_attempt(
                    telemetry, response=None, endpoint="/v5/order/create",
                    caller=caller, symbol=symbol, interval="", limit=0,
                    duration_ms=0.0, result="BYBIT_API_SKIP",
                    ret_msg=f"limiter_error:{type(_limiter_exc).__name__}",
                    logical_request_id=logical_request_id,
                    attempt_index=1, total_attempts=1, method="POST")
                raise BybitRateLimitError(
                    f"{symbol}: order create blocked — shared rate limiter "
                    f"unavailable ({type(_limiter_exc).__name__}) — not sent "
                    "(fail-closed)") from _limiter_exc
            if not grant.granted:
                order_queue_state = "DENIED"
                order_queue_wait = getattr(grant, "waited_ms", None)
                _emit_order_queue(None)
                _record_attempt(
                    telemetry, response=None, endpoint="/v5/order/create",
                    caller=caller, symbol=symbol, interval="", limit=0,
                    duration_ms=float(getattr(grant, "waited_ms", 0) or 0),
                    result="BYBIT_API_SKIP",
                    ret_msg=_limiter_skip_label(grant),
                    logical_request_id=logical_request_id,
                    attempt_index=1, total_attempts=1, method="POST")
                raise BybitRateLimitError(
                    f"{symbol}: order create deferred by shared rate limiter "
                    f"({grant.result.value}"
                    + (f": {grant.reason}" if grant.reason else "")
                    + ") — not sent (fail-closed)")
            # ME_RUNTIME_TELEMETRY_EXTENSION_V1: the grant is real from here
            # on (queue wait measured for it, denial or success alike).
            order_queue_state = "GRANTED"
            order_queue_wait = getattr(grant, "waited_ms", None)

        if not guard.begin(fingerprint, order_link_id=olink):
            # Phase 4: a guard-blocked duplicate never sends — close the (still
            # unused) grant as NOT_SENT so its slot is accounted for exactly
            # once and no token is left dangling.
            if shared is not None and grant is not None:
                shared.record_result(grant.grant_id, "P0", "NOT_SENT")
            state, blocking_link = guard.blocking_entry(fingerprint)
            _emit_order_queue(None)
            raise BybitOrderUncertainError(
                f"{symbol}: identical {side} {qty} {order_type} order submission "
                f"blocked — previous identical submission state="
                f"{state or 'unknown'}"
                + (f" (orderLinkId={blocking_link})" if blocking_link else "")
                + "; the outcome stays UNKNOWN until reconciliation confirms "
                  "the exchange state (fail-closed, no resend, no timer release)")

        body = json.dumps({"category": "linear", "symbol": symbol, "side": side,
                           "orderType": order_type, "qty": str(qty),
                           "orderLinkId": olink}, separators=(",", ":"))
        # Bybit V5 authentication contract (review R4-3): the POST body is
        # the signed payload (timestamp + api_key + recv_window + body).
        headers = self._sign_headers(body)
        headers["Content-Type"] = "application/json"

        # Phase 4: durable prepare_send fence BEFORE the single HTTP send —
        # an epoch-moved / revoked grant is never sent (fail-closed).
        if shared is not None and grant is not None:
            if not shared.prepare_send(grant.grant_id):
                shared.record_result(grant.grant_id, "P0", "REVOKED")
                order_queue_state = "REVOKED"
                _emit_order_queue(None)
                raise BybitRateLimitError(
                    f"{symbol}: order create limiter grant revoked before send "
                    "(epoch moved) — not sent (fail-closed)")

        # ONE non-idempotent HTTP attempt (never retried) wrapped with exactly
        # ONE shared-limiter record_result on EVERY exit (return OR raise).
        limiter_outcome = "ERROR"
        order_t_send = time.monotonic()
        try:
            payload = self._create_order_attempt(
                symbol=symbol, body=body, headers=headers, guard=guard,
                fingerprint=fingerprint, olink=olink, telemetry=telemetry,
                caller=caller, logical_request_id=logical_request_id,
                t_start=t_start, http_span=order_http_span)
            limiter_outcome = "OK"   # definitive accepted submission
            return payload
        except Exception as _exc:
            limiter_outcome = _limiter_outcome_for_exception(_exc)
            raise
        finally:
            if shared is not None and grant is not None:
                try:
                    shared.record_result(grant.grant_id, "P0", limiter_outcome)
                except Exception:  # never mask the POST outcome (the send
                    logger.warning(  # already happened; accounting is secondary)
                        "%s: shared limiter record_result failed (outcome=%s)",
                        symbol, limiter_outcome)
            # ME_RUNTIME_TELEMETRY_EXTENSION_V1 (4.3): the submission's ONE
            # gate-level queue record — queue wait vs HTTP vs logical total
            # stay strictly apart (review 3.3: the HTTP duration is the
            # transport span, never the whole attempt).
            _emit_order_queue(order_http_span.get("ms"))

    def _create_order_attempt(self, *, symbol: str, body: str,
                              headers: dict[str, str], guard: Any,
                              fingerprint: tuple, olink: str, telemetry: Any,
                              caller: str, logical_request_id: str,
                              t_start: float,
                              http_span: dict[str, float] | None = None,
                              ) -> dict[str, Any]:
        """ONE non-idempotent POST /v5/order/create HTTP attempt (never retried).

        Phase 4 extraction: the Issue #229 single-attempt send + durable-guard
        state machine, moved verbatim into its own method so
        :meth:`create_order` can wrap it with the shared-limiter
        acquire / prepare_send / record_result gate while preserving the exact
        single-POST, no-double-send semantics byte-for-byte.
        """

        try:
            def _timed_post():
                # Review 3.3: the HTTP duration is measured STRICTLY around
                # the transport call (span recorded even when the POST
                # raises a timeout/transport failure).
                t_http_start = time.monotonic()
                try:
                    return self.session.post(
                        self.BASE_URL + "/v5/order/create", data=body,
                        headers=headers, timeout=_ORDER_EXECUTION_TIMEOUT_S,
                    )
                finally:
                    if http_span is not None:
                        http_span["ms"] = (
                            time.monotonic() - t_http_start) * 1000

            response = _send_audited(
                _timed_post,
                lambda exc: _record_attempt(
                    telemetry, response=None,
                    endpoint="/v5/order/create", caller=caller, symbol=symbol,
                    interval="", limit=0,
                    duration_ms=(time.monotonic() - t_start) * 1000,
                    result="ERROR",
                    ret_msg=_safe_exc_category(exc),
                    logical_request_id=logical_request_id,
                    attempt_index=1, total_attempts=1, method="POST",
                ),
            )
        except (TimeoutError, socket.timeout):
            _record_attempt(
                telemetry, response=None,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=(time.monotonic() - t_start) * 1000,
                result="TIMEOUT",
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            guard.mark_unknown(
                fingerprint, order_link_id=olink,
                reason="timeout sending POST /v5/order/create — outcome UNKNOWN")
            raise
        except HTTPError as exc:
            # Review R4-5: an HTTP status delivered as a raised
            # ``urllib.HTTPError`` is handled EXACTLY like the same status on
            # a returned response. The POST is NEVER retried (it is
            # non-idempotent) and HTTP 429 is an INDETERMINATE outcome:
            # a throttled request may or may not have been processed, so the
            # durable block is kept (fail-closed) instead of risking a
            # double fill.
            status = _response_status(exc)
            _record_attempt(
                telemetry, response=exc,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=(time.monotonic() - t_start) * 1000,
                result="RATE_LIMIT" if status == 429 else "ERROR",
                ret_msg=_http_failure_label(exc),
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            if status == 429 or status is None or status >= 500:
                guard.mark_unknown(
                    fingerprint, order_link_id=olink,
                    reason=f"HTTP {status} on POST /v5/order/create — "
                           "outcome UNKNOWN")
                if status == 429:
                    raise BybitRateLimitError(
                        f"{symbol}: order submission rate limited (HTTP 429) "
                        "on POST /v5/order/create — never retried, outcome "
                        "UNKNOWN until reconciliation (fail-closed)") from exc
                raise _http_status_error(status) from exc
            # Definitive HTTP rejection (4xx): no order was created.
            guard.mark_resolved(
                fingerprint, order_link_id=olink,
                evidence=f"definitive HTTP rejection (status={status}) — no order created")
            raise _http_status_error(status) from exc
        except URLError as exc:
            _record_attempt(
                telemetry, response=None,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=(time.monotonic() - t_start) * 1000,
                result="TIMEOUT" if isinstance(exc.reason, (TimeoutError, socket.timeout)) else "ERROR",
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            guard.mark_unknown(
                fingerprint, order_link_id=olink,
                reason="transport failure sending POST /v5/order/create — outcome UNKNOWN")
            raise
        except Exception:
            # Unhandled transport failure: recorded exactly once by
            # _send_audited. The submission outcome is UNKNOWN — the order
            # may exist server-side — so block identical resends (fail-closed).
            guard.mark_unknown(
                fingerprint, order_link_id=olink,
                reason="unhandled transport failure sending POST /v5/order/create — outcome UNKNOWN")
            raise
        try:
            response.raise_for_status()
        except Exception as exc:
            status = _response_status(response)
            _record_attempt(
                telemetry, response=response,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=(time.monotonic() - t_start) * 1000,
                result="RATE_LIMIT" if status == 429 else "ERROR",
                ret_msg=_http_failure_label(response),
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            if status == 429:
                # Review R4-5 (delivery-independent): a throttled submission
                # has an INDETERMINATE outcome — keep the durable block and
                # NEVER retry the POST (fail-closed, no double fill).
                guard.mark_unknown(
                    fingerprint, order_link_id=olink,
                    reason="HTTP 429 on POST /v5/order/create — throttled, "
                           "outcome UNKNOWN")
                raise BybitRateLimitError(
                    f"{symbol}: order submission rate limited (HTTP 429) "
                    "on POST /v5/order/create — never retried, outcome "
                    "UNKNOWN until reconciliation (fail-closed)") from exc
            if status is None or status >= 500:
                guard.mark_unknown(
                    fingerprint, order_link_id=olink,
                    reason=f"HTTP {status} on POST /v5/order/create — outcome UNKNOWN")
            else:
                # Definitive HTTP rejection (4xx): no order was created.
                guard.mark_resolved(
                    fingerprint, order_link_id=olink,
                    evidence=f"definitive HTTP rejection (status={status}) — no order created")
            raise _http_status_error(status) from exc
        try:
            payload = response.json()
        except Exception:
            _record_attempt(
                telemetry, response=response,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=(time.monotonic() - t_start) * 1000,
                result="ERROR",
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            guard.mark_unknown(
                fingerprint, order_link_id=olink,
                reason="unparseable response body on POST /v5/order/create — outcome UNKNOWN")
            raise
        duration_ms = (time.monotonic() - t_start) * 1000

        # Review R4-1: strict retCode contract. A well-formed JSON body
        # without a VALID retCode ({}, {"retCode": null}, wrong type) is an
        # AMBIGUOUS answer — it is NOT a definitive rejection and must never
        # release the block: the outcome is UNKNOWN (durable blocker until a
        # reliable reconciliation) and an identical re-submission is refused,
        # so at most ONE POST can ever reach the exchange.
        if not isinstance(payload, dict) or \
                not retry_budget.is_valid_ret_code(payload.get("retCode")):
            _record_attempt(
                telemetry, response=response,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=duration_ms, result="ERROR",
                ret_msg="malformed response envelope (missing/invalid retCode)",
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            guard.mark_unknown(
                fingerprint, order_link_id=olink,
                reason="malformed POST /v5/order/create response "
                       "(missing/invalid retCode) — outcome UNKNOWN")
            raise BybitOrderUncertainError(
                f"{symbol}: POST /v5/order/create answered without a valid "
                "retCode — outcome UNKNOWN; the identical submission stays "
                "blocked until reconciliation (fail-closed, no resend)")
        ret_code = payload.get("retCode")
        if ret_code != 0:
            _record_attempt(
                telemetry, response=response,
                endpoint="/v5/order/create", caller=caller, symbol=symbol,
                interval="", limit=0,
                duration_ms=duration_ms, result="ERROR",
                ret_msg=payload.get("retMsg", ""), ret_code=ret_code,
                logical_request_id=logical_request_id,
                attempt_index=1, total_attempts=1, method="POST",
            )
            # Definitive API rejection: the order was NOT created, so a later
            # identical submission is a fresh decision, not a blind retry.
            guard.mark_resolved(
                fingerprint, order_link_id=olink,
                evidence=f"definitive API rejection (retCode={ret_code}) — no order created")
            if (retry_budget.is_auth_error_result(ret_code)
                    or retry_budget.is_access_denied_result(
                        payload.get("retMsg", ""))):
                raise BybitAuthError(payload.get("retMsg", "order rejected"))
            raise BybitError(payload.get("retMsg", "order rejected"))
        _record_attempt(
            telemetry, response=response,
            endpoint="/v5/order/create", caller=caller, symbol=symbol,
            interval="", limit=0,
            duration_ms=duration_ms, result="OK", ret_code=ret_code,
            logical_request_id=logical_request_id,
            attempt_index=1, total_attempts=1, method="POST",
        )
        guard.mark_resolved(
            fingerprint, order_link_id=olink,
            evidence="order accepted by exchange "
                     f"(retCode=0, orderId={payload.get('result', {}).get('orderId', '')})")
        return payload

    # ------------------------------------------------- order reconciliation
    #: Order statuses that constitute a verifiable confirmation of the
    #: submission outcome (review #5709889450): any KNOWN status proves the
    #: order exists server-side and the pending submission is decided.
    #: An unknown/missing status is NEVER a confirmation (stays blocked).
    ORDER_CONFIRMING_STATUSES = ("New", "PartiallyFilled", "Filled",
                                 "Cancelled", "Rejected")

    #: The only order category this client trades and queries (review R4-4):
    #: validated on the response ENVELOPE (``result.category``), never on
    #: individual order rows (which carry no category in Bybit V5).
    ORDER_QUERY_CATEGORY = "linear"

    @staticmethod
    def _extract_order_rows(endpoint: str, payload: Any) -> list[dict[str, Any]]:
        """Strict structure + category validation of an order query response.

        Review R4-4: the category is validated on the RESPONSE ENVELOPE
        (``result.category``) exactly as Bybit V5 returns it — a missing,
        empty or different ``result.category`` means the answer is not for
        this query (foreign category or malformed envelope) and is rejected
        fail-closed (never used to lift a block).
        """
        if not isinstance(payload, dict):
            raise BybitError(f"malformed order query response from {endpoint}")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise BybitError(f"malformed order query response from {endpoint}")
        category = result.get("category")
        if not isinstance(category, str) or not category or \
                category != BybitClient.ORDER_QUERY_CATEGORY:
            raise BybitError(
                f"order query response from {endpoint} has no valid "
                "result.category — not accepted as a confirmation")
        rows = result.get("list")
        if not isinstance(rows, list) or any(
                not isinstance(row, dict) for row in rows):
            raise BybitError(f"malformed order query response from {endpoint}")
        return rows

    @staticmethod
    def _is_strict_order_match(row: dict[str, Any], *, symbol: str,
                               order_link_id: str) -> bool:
        """Exact operation-identity match (review #5709889450 + R4-4).

        A row is the SAME operation only when the ``orderLinkId`` is a
        non-empty EXACT match AND the ``symbol`` is the expected one. Foreign
        rows returned by the endpoint (other symbols, other orderLinkId) are
        NEVER used to lift a block. When a row additionally carries its own
        ``category`` contradicting the expected one it is rejected as well
        (defense-in-depth; the authoritative category gate is the response
        envelope, see :meth:`_extract_order_rows`).
        """
        recorded = row.get("orderLinkId")
        if not isinstance(recorded, str) or not recorded:
            return False
        if recorded != str(order_link_id):
            return False
        if str(row.get("symbol", "")) != str(symbol):
            return False
        row_category = row.get("category")
        if row_category is not None and \
                str(row_category) != BybitClient.ORDER_QUERY_CATEGORY:
            return False
        return True

    @staticmethod
    def _is_confirming_row(row: dict[str, Any]) -> bool:
        """True only for a row with an ACCEPTED order status (review R4-4).

        An unknown / missing / empty ``orderStatus`` is never a confirmation.
        """
        status = row.get("orderStatus")
        return isinstance(status, str) and status in BybitClient.ORDER_CONFIRMING_STATUSES

    def _strict_order_rows(self, symbol: str, order_link_id: str) -> list[dict[str, Any]]:
        """Collect rows that strictly match the expected operation identity.

        Two budgeted read-only SIGNED logical GETs (review R4-3 — the same
        retry budget, telemetry and deadlines as every other request, never
        nested retries): ``/v5/order/realtime`` first and, when it did not
        confirm the operation, ``/v5/order/history``. Responses without a
        valid ``result.category`` (review R4-4) or any other malformed shape
        fail closed.
        """
        if not str(order_link_id):
            raise BybitError("reconciliation requires a non-empty orderLinkId")
        matched: list[dict[str, Any]] = []
        for endpoint in ("/v5/order/realtime", "/v5/order/history"):
            params: dict[str, Any] = {
                "category": self.ORDER_QUERY_CATEGORY, "symbol": symbol,
                "orderLinkId": order_link_id, "limit": 1,
            }
            if endpoint == "/v5/order/realtime":
                params["openOnly"] = 0
            payload = self._private_get(endpoint, **params)
            rows = self._extract_order_rows(endpoint, payload)
            for row in rows:
                if self._is_strict_order_match(
                        row, symbol=symbol, order_link_id=order_link_id):
                    matched.append(row)
            if any(self._is_confirming_row(row) for row in matched):
                # realtime already confirmed the operation — history is
                # only consulted when it did not
                break
        return matched

    def get_order_by_link_id(self, symbol: str, order_link_id: str) -> dict[str, Any] | None:
        """Read-only STRICT reconciliation query (review #5709889450, P1).

        Returns an order row ONLY when the exchange confirmed the expected
        operation identity EXACTLY (non-empty ``orderLinkId`` equal to the
        expected value + expected ``symbol``; the category is verified on the
        response envelope) AND the row carries an accepted confirmation
        status (:attr:`ORDER_CONFIRMING_STATUSES`). Empty / missing /
        differing ``orderLinkId``, foreign symbols, foreign categories,
        unknown statuses and foreign rows are NEVER confirmation — those
        return ``None`` (stays ``UNRESOLVED_BLOCKER``).
        """
        for row in self._strict_order_rows(symbol, order_link_id):
            if self._is_confirming_row(row):
                return row
        return None

    def reconcile_order_submissions(self) -> list[dict[str, Any]]:
        """Explicit reconciliation procedure for UNKNOWN submissions (P1/P3).

        For every journal entry awaiting reconciliation this queries the
        EXCHANGE (read-only, SIGNED private GET — review R4-3) with STRICT
        identity verification (review #5709889450 + R4-4): the category on
        the response envelope + exact ``orderLinkId`` + symbol + accepted
        order status. A verified confirmation resolves the block and stores
        a verifiable confirmation record as evidence; EVERYTHING else
        (no record, foreign rows, empty/other orderLinkId, unknown status,
        missing/wrong envelope category, malformed response, API error/
        timeout, order not found) is an EXPLICIT UNRESOLVED BLOCKER: the
        submission stays fail-closed. A timer may never substitute for
        order-state verification. Authentication failures (review R4-3) are
        fail-closed blockers too: they never resolve anything and never
        release the block.

        Review #5710398920 (R3): the procedure FIRST runs the durable
        crash-recovery transaction (``LOCK → RELOAD → VALIDATE → RECOVERY
        TRANSITION → DURABLE WRITE → UNLOCK``) so orphaned ``in_flight``
        submissions of a PROVABLY DEAD owner become reconciliation-visible
        ``unknown`` entries. Owner-liveness verdicts are reported explicitly
        and can never unlock anything by themselves:

        * ``OWNER_UNVERIFIED_BLOCKER`` — the owner's liveness cannot be
          established (no usable witness): the record stays blocking, no
          recovery transition, no POST (fail-closed);
        * ``OWNER_ALIVE_BLOCKER`` — the owner is provably alive: the
          operation is NOT orphaned, its state is untouched and any repeat
          POST stays blocked.

        Recovery is idempotent and never resolves, releases or rewrites
        foreign records; a resolved block requires exchange confirmation.
        """
        guard = retry_budget.get_order_guard()
        report = guard.recover_orphaned_in_flight()
        results: list[dict[str, Any]] = []
        for entry in report.get("owner_unverified", []):
            olink = str(entry.get("order_link_id", ""))
            symbol = (entry.get("fingerprint") or [""])[0]
            results.append({
                "order_link_id": olink, "symbol": symbol,
                "resolution": retry_budget.ORDER_RESOLUTION_OWNER_UNVERIFIED,
                "detail": "in-flight submission owner liveness cannot be "
                          "verified (no usable owner witness) — kept "
                          "blocking, no recovery transition, no POST "
                          "(fail-closed)"})
        for entry in report.get("owner_alive", []):
            olink = str(entry.get("order_link_id", ""))
            symbol = (entry.get("fingerprint") or [""])[0]
            results.append({
                "order_link_id": olink, "symbol": symbol,
                "resolution": retry_budget.ORDER_RESOLUTION_OWNER_ALIVE,
                "detail": "in-flight submission owner is alive (witness lock "
                          "held) — NOT orphaned, state untouched, repeat POST "
                          "stays blocked"})
        for entry in guard.pending_unknown():
            olink = str(entry.get("order_link_id", ""))
            symbol = (entry.get("fingerprint") or [""])[0]
            base = {"order_link_id": olink, "symbol": symbol}
            if not olink:
                results.append({**base, "resolution": "UNRESOLVED_BLOCKER",
                                "detail": "journal entry has no orderLinkId "
                                          "(legacy) — blocked (fail-closed)"})
                continue
            try:
                rows = self._strict_order_rows(symbol, olink)
            except Exception as exc:  # noqa: BLE001 — ANY query failure is a blocker
                # Fail-closed (review R4-3/R4-5): a timeout, an API error, an
                # authentication failure, an unexpected transport error —
                # each is an explicit UNRESOLVED BLOCKER. The label is a
                # secret-free TYPE/category name, never exception text.
                results.append({**base, "resolution": "UNRESOLVED_BLOCKER",
                                "detail": f"reconciliation query failed "
                                          f"({_reconciliation_failure_label(exc)}) — "
                                          "blocked (fail-closed)"})
                continue
            confirming = [row for row in rows if self._is_confirming_row(row)]
            if confirming:
                row = confirming[0]
                verified_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                evidence = (
                    f"exchange-confirmed orderLinkId={olink} symbol={symbol} "
                    f"category={self.ORDER_QUERY_CATEGORY} "
                    f"orderStatus={row.get('orderStatus')} "
                    f"orderId={row.get('orderId', '')} verified_at={verified_at}")
                guard.resolve_reconciled(olink, evidence=evidence)
                results.append({**base, "resolution": "resolved",
                                "detail": evidence})
            elif rows:
                statuses = sorted({str(row.get("orderStatus", ""))
                                   for row in rows})
                results.append({**base, "resolution": "UNRESOLVED_BLOCKER",
                                "detail": "order record found but orderStatus "
                                          f"{statuses} is not an accepted "
                                          "confirmation status — blocked "
                                          "until the status is verified"})
            else:
                results.append({**base, "resolution": "UNRESOLVED_BLOCKER",
                                "detail": "no exchange record with exact "
                                          "orderLinkId — blocked until an "
                                          "exchange-side confirmation exists"})
        return results
