"""Issue #373 — funding accounting engine (Phase 05.1 REM-04).

Implements the funding identity resolution of
``reports/me_inverse_short_non_crypto_prospective_oos_v1/phase05_1_remediation/05_funding_identity_resolution.md``
§2-§3 EXACTLY, for the research contour
``me_inverse_short_non_crypto_prospective_oos_v1`` (PAPER / RESEARCH only —
no trading, no exchange API, no production connections).

Identity (§1)
-------------
The business key of a funding event is ``(position_key, funding_timestamp)``:

* one obligation per funding period of a position — UNIQUE business key
  (``identity.funding_obligation_key``);
* exactly ONE primary financial posting per obligation
  (``identity.funding_settlement_key``);
* the legacy EQ-contour identity — ``(execution_cycle_id, observed_at)`` —
  and the legacy backlog period counter are NOT carried over.

Mandatory fields (§2)
---------------------
``instrument_id`` (rename-safe instrument identity), ``funding_timestamp``
(the period), ``rate`` + provenance (``rate_observed_at``, ``rate_source``),
``processed_at`` (processing timestamp, Point-in-Time separated from the
economic period), ``amount`` SIGNED (``entry_notional × rate``; for SHORT a
positive amount is RECEIVED), ``notional_basis`` (fixed entry notional,
R16-parity), ``status`` (``PENDING | SETTLED | UNRESOLVED``) and
``accounting_model_version`` (``R16_PARITY_v1``).

Mandatory properties (§3)
-------------------------
1. one obligation per funding period — enforced by the business key;
2. one primary posting per obligation — corrections exist ONLY as signed
   adjustment rows in ``funding_settlement_audit``;
3. atomicity — one settlement is ONE transaction (obligation status +
   signed balance delta + audit row) behind the ``FundingStore``
   abstraction;
4. idempotent recovery — a restart re-run is a no-op (UNIQUE key +
   ``ON CONFLICT DO NOTHING`` semantics in the store);
5. no double charging — follows from 1 + 2 + 4;
6. no missing-period aggregation — one rate is never applied to several
   periods and several periods are never merged into one charge;
7. no default zero — an unknown rate leaves the obligation ``UNRESOLVED``
   FOREVER (``amount`` stays ``None`` — never ``0``);
8. audit trail — every conflict/correction is durable evidence.

FORBIDDEN behaviours, each guarded by an explicit assertion
-----------------------------------------------------------
* applying one rate to multiple missed periods -> :class:`RateReuseError`
  (a ``RateObservation`` belongs to exactly one ``funding_timestamp``);
* zero-rate substitution -> :class:`UnresolvedFundingError` (an unknown
  rate is ``UNRESOLVED`` with ``None`` amount, never ``0``);
* future rate use (``rate_observed_at`` later than the settlement
  timestamp) -> :class:`FutureRateError`;
* re-charging on restart -> idempotent business keys in the store
  (:class:`DuplicateObligationError` on a conflicting re-insert; the
  settlement posting is ``ON CONFLICT DO NOTHING``);
* a universal 8h funding grid -> schedules come from
  ``protocol.FUNDING_INTERVAL_MINUTES`` PER INSTRUMENT CLASS
  (60 / 240 / 480 minutes, Issue #373 §15) and an unknown class raises.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, replace
from typing import Callable, Optional, Protocol

from . import identity, protocol

# ---------------------------------------------------------------------------
# Module-local constants (not present in protocol.py — listed in the
# implementation report of Issue #373)
# ---------------------------------------------------------------------------

#: Accounting model tag stored on every obligation / posting (05 §2).
ACCOUNTING_MODEL_VERSION = "R16_PARITY_v1"
ALLOWED_ACCOUNTING_MODEL_VERSIONS = frozenset({ACCOUNTING_MODEL_VERSION, "EXCHANGE_PARITY_v1"})

#: Obligation / settlement lifecycle states (05 §2).
OBLIGATION_STATUS_PENDING = "PENDING"
OBLIGATION_STATUS_SETTLED = "SETTLED"
OBLIGATION_STATUS_UNRESOLVED = "UNRESOLVED"
OBLIGATION_STATUSES = frozenset(
    {OBLIGATION_STATUS_PENDING, OBLIGATION_STATUS_SETTLED, OBLIGATION_STATUS_UNRESOLVED}
)

#: Trade directions accepted by :func:`compute_signed_amount`.
DIRECTION_SHORT = "SHORT"
DIRECTION_LONG = "LONG"
DIRECTIONS = frozenset({DIRECTION_SHORT, DIRECTION_LONG})

#: Milliseconds per minute (funding intervals are specified in minutes).
MS_PER_MINUTE = 60_000

#: Honest outcomes of one atomic settlement posting.
POSTED = "POSTED"
ALREADY_POSTED = "ALREADY_POSTED"
SETTLEMENT_OUTCOMES = frozenset({POSTED, ALREADY_POSTED})

#: Honest outcomes of obligation persistence.
SAVE_SAVED = "SAVED"
SAVE_DUPLICATE = "DUPLICATE"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class FundingError(RuntimeError):
    """Base class of every funding contract violation."""


class DuplicateObligationError(FundingError):
    """A different obligation already owns the (position_key, funding_timestamp) key."""


class FutureRateError(FundingError):
    """A rate observed AFTER the settlement/processing timestamp was offered."""


class RateReuseError(FundingError):
    """One rate observation was offered for a different funding period."""


class UnresolvedFundingError(FundingError):
    """Settlement of an UNRESOLVED obligation was attempted (never zero-filled)."""


# ---------------------------------------------------------------------------
# Rate observation + obligation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RateObservation:
    """A historical funding rate observed FOR ONE funding period.

    ``funding_timestamp_ms`` is mandatory: an observation belongs to its
    own period and can never be reused for another one (property 6).
    """

    rate: float
    observed_at_ms: int
    source: str
    funding_timestamp_ms: int

    def __post_init__(self) -> None:
        _require_finite(self.rate, "rate")
        _require_ms(self.observed_at_ms, "observed_at_ms")
        _require_ms(self.funding_timestamp_ms, "funding_timestamp_ms")
        if not str(self.source or "").strip():
            raise ValueError("rate_source must not be empty (provenance is mandatory)")


class RateProvider(Protocol):
    """Interface of the funding-rate source.

    Returns the observation of the instrument for EXACTLY the requested
    funding period, or ``None`` when that period's rate is unknown.  A
    ``None`` result is NEVER converted into a zero.
    """

    def get_rate(self, instrument_id: str, funding_timestamp_ms: int) -> Optional[RateObservation]:
        ...


@dataclass(frozen=True)
class FundingObligation:
    """One funding obligation of one position for one funding period.

    Field set per 05 §2.  ``amount`` is SIGNED (``entry_notional × rate``;
    for a SHORT position a positive amount is RECEIVED) and is ``None``
    exactly when the rate is unknown (status ``UNRESOLVED``) — an unknown
    amount is NEVER stored as ``0``.
    """

    position_key: str
    instrument_id: str
    funding_timestamp: int  # ms — the period, NOT the processing moment
    rate: Optional[float]
    rate_observed_at: Optional[int]  # ms — provenance of the rate
    rate_source: Optional[str]
    processed_at: int  # ms — processing timestamp (Point-in-Time)
    amount: Optional[float]  # signed; None = unknown (never 0)
    notional_basis: float  # entry_notional (R16-parity fixed basis)
    status: str
    accounting_model_version: str = ACCOUNTING_MODEL_VERSION

    def __post_init__(self) -> None:
        if not str(self.position_key or "").strip():
            raise ValueError("position_key must not be empty")
        if not str(self.instrument_id or "").strip():
            raise ValueError("instrument_id must not be empty")
        _require_ms(self.funding_timestamp, "funding_timestamp")
        _require_ms(self.processed_at, "processed_at")
        if self.status not in OBLIGATION_STATUSES:
            raise ValueError(f"status must be one of {sorted(OBLIGATION_STATUSES)}, got {self.status!r}")
        if self.accounting_model_version not in ALLOWED_ACCOUNTING_MODEL_VERSIONS:
            raise ValueError(
                "accounting_model_version must be one of "
                f"{sorted(ALLOWED_ACCOUNTING_MODEL_VERSIONS)}, got {self.accounting_model_version!r}"
            )
        _require_finite(self.notional_basis, "notional_basis")
        if self.notional_basis <= 0:
            raise ValueError("notional_basis must be > 0")

        if self.status == OBLIGATION_STATUS_UNRESOLVED:
            # Property 7: unknown rate -> UNRESOLVED with NULL rate/amount
            # FOREVER — never a zero, never a default.
            if self.rate is not None or self.amount is not None:
                raise ValueError("an UNRESOLVED obligation carries no rate and no amount (never 0)")
            if self.rate_observed_at is not None or self.rate_source:
                raise ValueError("an UNRESOLVED obligation carries no rate provenance")
        else:
            if self.rate is None or self.amount is None:
                raise ValueError(f"a {self.status} obligation requires a rate and a signed amount")
            _require_finite(self.rate, "rate")
            _require_finite(self.amount, "amount")
            if self.rate_observed_at is None:
                raise ValueError(f"a {self.status} obligation requires rate_observed_at (provenance)")
            _require_ms(self.rate_observed_at, "rate_observed_at")
            if not str(self.rate_source or "").strip():
                raise ValueError(f"a {self.status} obligation requires rate_source (provenance)")
            # No future rate use: the rate must already be observed when the
            # obligation is processed.
            if self.rate_observed_at > self.processed_at:
                raise FutureRateError(
                    "funding rate observed after the processing timestamp "
                    f"(rate_observed_at={self.rate_observed_at} > processed_at={self.processed_at})"
                )

    # -- deterministic identity (I-1) ------------------------------------
    @property
    def obligation_key(self) -> str:
        return identity.funding_obligation_key(self.position_key, self.funding_timestamp)

    @property
    def settlement_key(self) -> str:
        return identity.funding_settlement_key(self.position_key, self.funding_timestamp)

    @property
    def is_unresolved(self) -> bool:
        return self.status == OBLIGATION_STATUS_UNRESOLVED

    def settled(self) -> "FundingObligation":
        """The same obligation after the atomic posting (PENDING -> SETTLED)."""
        if self.status != OBLIGATION_STATUS_PENDING:
            raise FundingError(f"only a PENDING obligation can be settled, got {self.status!r}")
        return replace(self, status=OBLIGATION_STATUS_SETTLED)


# ---------------------------------------------------------------------------
# Schedule + signed amount
# ---------------------------------------------------------------------------


def plan_funding_schedule(
    opened_at_ms: int,
    closed_at_ms: Optional[int],
    instrument_class: str,
) -> list[int]:
    """Funding timestamps of ONE position, in ms.

    The grid is anchored at the position entry (``opened_at_ms``) and uses
    the PER-INSTRUMENT interval of ``protocol.FUNDING_INTERVAL_MINUTES``
    (60 / 240 / 480 minutes — Issue #373 §15).  A universal grid (e.g. a
    fixed 8h schedule) is forbidden and not implemented: an unknown
    ``instrument_class`` raises instead of falling back to any default.

    Semantics: one obligation exists for every grid point strictly after
    entry and at-or-before close (an open position uses "now" as the
    horizon).  Exactly one timestamp per funding period — periods are never
    merged (property 6).
    """
    interval_min = protocol.FUNDING_INTERVAL_MINUTES.get(instrument_class)
    if interval_min is None:
        raise ValueError(
            f"unknown instrument_class {instrument_class!r}: no per-instrument funding "
            "interval — a universal funding grid is forbidden (Issue #373 §15)"
        )
    interval_min = int(interval_min)
    if interval_min <= 0:
        raise ValueError(f"funding interval must be > 0 minutes, got {interval_min}")

    opened = _require_ms(opened_at_ms, "opened_at_ms")
    if closed_at_ms is None:
        end_ms = _now_ms()
    else:
        end_ms = _require_ms(closed_at_ms, "closed_at_ms")
        if end_ms < opened:
            raise ValueError("closed_at_ms must be >= opened_at_ms")

    step_ms = interval_min * MS_PER_MINUTE
    schedule: list[int] = []
    current = opened + step_ms
    while current <= end_ms:
        schedule.append(current)
        current += step_ms
    return schedule


def compute_signed_amount(rate: float, entry_notional: float, direction: str = DIRECTION_SHORT) -> float:
    """Signed funding amount of ONE period (05 §2).

    ``amount = entry_notional × rate`` for a SHORT — a positive rate is
    RECEIVED (positive).  For a LONG the sign flips (a positive rate is
    PAID).  ``rate`` must be a real observation — an unknown rate is never
    passed here (it stays ``UNRESOLVED``) and is never substituted as 0.
    """
    _require_finite(rate, "rate")
    _require_finite(entry_notional, "entry_notional")
    if entry_notional < 0:
        raise ValueError("entry_notional must be >= 0")
    if direction == DIRECTION_SHORT:
        return float(entry_notional) * float(rate)
    if direction == DIRECTION_LONG:
        return -float(entry_notional) * float(rate)
    raise ValueError(f"direction must be one of {sorted(DIRECTIONS)}, got {direction!r}")


# ---------------------------------------------------------------------------
# Store abstraction (implemented by store.py — InMemory + PostgreSQL)
# ---------------------------------------------------------------------------


class FundingStore(Protocol):
    """Persistence contract used by :class:`FundingEngine`.

    ``post_funding_settlement`` MUST be ONE atomic transaction:
    settlement row + obligation status + signed balance delta + audit row
    (property 3), idempotent on the settlement business key (property 4 —
    a restart re-run returns ``ALREADY_POSTED`` and changes nothing).
    """

    def save_obligation(self, obligation: FundingObligation) -> str:
        """Persist one obligation; raises DuplicateObligationError on a key conflict."""
        ...

    def get_obligation(self, position_key: str, funding_timestamp: int) -> Optional[FundingObligation]:
        ...

    def post_funding_settlement(self, obligation: FundingObligation) -> str:
        """One atomic, idempotent primary posting; returns POSTED / ALREADY_POSTED."""
        ...


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class FundingEngine:
    """Plans obligations and posts settlements — never anything else.

    The engine never writes a rate, never zero-fills a missing rate and
    never aggregates periods; the store never double-posts.  Everything
    unproven stays UNRESOLVED and visible (property 7).
    """

    def __init__(
        self,
        rate_provider: RateProvider,
        store: FundingStore,
        *,
        now_ms: Optional[Callable[[], int]] = None,
    ) -> None:
        self._provider = rate_provider
        self._store = store
        self._now = now_ms or _now_ms

    # -- planning --------------------------------------------------------
    def plan_obligations(
        self,
        *,
        position_key: str,
        instrument_id: str,
        opened_at_ms: int,
        closed_at_ms: Optional[int],
        instrument_class: str,
        entry_notional: float,
        direction: str = DIRECTION_SHORT,
    ) -> list[FundingObligation]:
        """One obligation per funding period of the position.

        * the period's rate is known and coherent -> ``PENDING`` with the
          signed amount of THAT period;
        * the period's rate is unknown -> ``UNRESOLVED`` with ``None``
          amount FOREVER (never 0, never a neighbour's rate).

        Re-planning after a restart is idempotent: a period whose
        obligation already exists reuses the stored row and never creates
        or re-charges anything (properties 4/5).
        """
        if not str(position_key or "").strip():
            raise ValueError("position_key must not be empty")
        if not str(instrument_id or "").strip():
            raise ValueError("instrument_id must not be empty")
        _require_finite(entry_notional, "entry_notional")
        if entry_notional <= 0:
            raise ValueError("entry_notional must be > 0")

        schedule = plan_funding_schedule(opened_at_ms, closed_at_ms, instrument_class)
        obligations: list[FundingObligation] = []
        for funding_timestamp in schedule:
            obligation = self._plan_one(
                position_key=position_key,
                instrument_id=instrument_id,
                funding_timestamp=funding_timestamp,
                entry_notional=entry_notional,
                direction=direction,
            )
            obligations.append(obligation)
        return obligations

    def _plan_one(
        self,
        *,
        position_key: str,
        instrument_id: str,
        funding_timestamp: int,
        entry_notional: float,
        direction: str,
    ) -> FundingObligation:
        processed_at = _require_ms(self._now(), "now_ms")
        observation = self._provider.get_rate(instrument_id, funding_timestamp)

        if observation is None:
            # Property 7: unknown rate — the obligation stays UNRESOLVED
            # forever.  No zero, no default, no neighbour's rate.
            obligation: FundingObligation = FundingObligation(
                position_key=position_key,
                instrument_id=instrument_id,
                funding_timestamp=funding_timestamp,
                rate=None,
                rate_observed_at=None,
                rate_source=None,
                processed_at=processed_at,
                amount=None,
                notional_basis=float(entry_notional),
                status=OBLIGATION_STATUS_UNRESOLVED,
            )
        else:
            self._validate_observation(observation, funding_timestamp, processed_at)
            obligation = FundingObligation(
                position_key=position_key,
                instrument_id=instrument_id,
                funding_timestamp=funding_timestamp,
                rate=float(observation.rate),
                rate_observed_at=int(observation.observed_at_ms),
                rate_source=str(observation.source),
                processed_at=processed_at,
                amount=compute_signed_amount(observation.rate, entry_notional, direction),
                notional_basis=float(entry_notional),
                status=OBLIGATION_STATUS_PENDING,
            )

        try:
            self._store.save_obligation(obligation)
        except DuplicateObligationError:
            # Restart idempotency: the period already has its ONE
            # obligation — reuse it verbatim, never re-create, never
            # re-charge (properties 1/4/5).
            existing = self._store.get_obligation(position_key, funding_timestamp)
            if existing is None:  # pragma: no cover - store contract violation
                raise FundingError(
                    "store reported a duplicate obligation but cannot return it "
                    f"({position_key}, {funding_timestamp})"
                )
            return existing
        return obligation

    def _validate_observation(
        self,
        observation: RateObservation,
        funding_timestamp: int,
        processed_at: int,
    ) -> None:
        if not isinstance(observation, RateObservation):
            raise FundingError(
                "rate_provider must return RateObservation or None, "
                f"got {type(observation).__name__}"
            )
        if observation.funding_timestamp_ms != funding_timestamp:
            # Property 6: one rate never covers several periods.
            raise RateReuseError(
                "a rate observation belongs to exactly one funding period: "
                f"observation for {observation.funding_timestamp_ms} offered for "
                f"{funding_timestamp}"
            )
        if observation.observed_at_ms > processed_at:
            raise FutureRateError(
                "funding rate observed after the processing timestamp: "
                f"rate_observed_at={observation.observed_at_ms} > processed_at={processed_at}"
            )

    # -- settlement ------------------------------------------------------
    def settle(
        self,
        obligation: FundingObligation,
        *,
        settled_at_ms: Optional[int] = None,
    ) -> str:
        """Post ONE obligation — exactly once, atomically, idempotently.

        The posting transaction (property 3) is delegated to the store:
        settlement row + ``PENDING -> SETTLED`` + signed balance delta +
        audit row, all-or-nothing.  A repeated call after a restart returns
        ``ALREADY_POSTED`` and changes nothing (properties 4/5).

        Guards: an ``UNRESOLVED`` obligation is NEVER settled (no zero
        substitution) and a rate observed after the settlement timestamp
        is rejected (no future rate use).
        """
        if not isinstance(obligation, FundingObligation):
            raise FundingError(f"settle() requires a FundingObligation, got {type(obligation).__name__}")
        if obligation.status == OBLIGATION_STATUS_UNRESOLVED:
            raise UnresolvedFundingError(
                "an obligation with an unknown rate stays UNRESOLVED forever "
                f"({obligation.position_key}, {obligation.funding_timestamp}); "
                "it is never settled and never zero-filled"
            )
        if obligation.status not in (
            OBLIGATION_STATUS_PENDING,
            OBLIGATION_STATUS_SETTLED,
        ):  # pragma: no cover - dataclass validation covers this
            raise FundingError(f"obligation status {obligation.status!r} is not settleable")

        settled_at = _require_ms(self._now() if settled_at_ms is None else settled_at_ms, "settled_at_ms")
        if obligation.rate_observed_at is not None and obligation.rate_observed_at > settled_at:
            raise FutureRateError(
                "funding rate observed after the settlement timestamp: "
                f"rate_observed_at={obligation.rate_observed_at} > settled_at={settled_at}"
            )
        if obligation.amount is None or not math.isfinite(float(obligation.amount)):
            raise FundingError("a settleable obligation carries a finite signed amount")

        outcome = self._store.post_funding_settlement(obligation)
        if outcome not in SETTLEMENT_OUTCOMES:
            raise FundingError(f"store returned unknown settlement outcome {outcome!r}")
        return outcome


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _now_ms() -> int:
    return int(time.time() * 1000)


def _require_ms(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an int of milliseconds, got {value!r}")
    if value < 0:
        raise ValueError(f"{name} must be >= 0, got {value!r}")
    return int(value)


def _require_finite(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return number
