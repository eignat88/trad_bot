"""Issue #373 — NON_CRYPTO trading-session models (23 §3-§7, rev. REM-05).

Research-only module.  No production PostgreSQL, no Bybit API, no network.

THREE INDEPENDENT MODELS (phase05_1_remediation/06 §1 — never conflated):

1. :class:`InstrumentLifecycle`  — launchTime / delisting / rename /
   isPreListing of the exchange instrument identity.
2. :class:`ContractSessionAvailability` — does THIS CONTRACT trade in THIS
   INTERVAL (TRADING_AVAILABLE / VERIFIED_NON_TRADING / UNKNOWN).
3. :class:`CandleCoverage` — completeness of the minute grid (a DATA gap is
   never a session).

Candles != session; status != session; the base-asset calendar is NEVER the
contract's session (23 §2).

VERIFIED_NON_TRADING rules (23 §4 п.1, rev. REM-05 §2 — normative):
positive confirmation of non-trading for a concrete contract and interval
requires credibility and interval coverage, NOT source count:

  (i)   a confirmed exchange halt/announcement (source F) with provenance
        covering the whole interval, or
  (ii)  TWO PIT status snapshots bracketing the whole interval
        (Break/Closed before and after) AND no contradicting trading
        observations inside the interval, or
  (iii) pre-launch: ``launchTime`` in the future covering the interval.

A single ``instruments-info.status`` snapshot is NECESSARY BUT NOT
SUFFICIENT.  Any gap / contradiction / stale last price / missing candles
never proves a pause and forces fail-closed ``UNKNOWN`` when no sufficient
independent evidence exists.  Missing candles are NEVER evidence of a
trading pause; zero-volume candles are valid for touch but never for fill;
a stale last price is never a session observation (23 §4 п.5-6).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Sequence

from . import protocol
from .classification import instrument_identity

# ---------------------------------------------------------------------------
# Module-local constants (not present in protocol.py — listed in the report)
# ---------------------------------------------------------------------------

#: 23 §4 п.6 / source C: price observations older than this are NOT session
#: observations (proposal 120 s — TBD_MARK_AGE_LIMIT_S is unratified).
MARK_AGE_LIMIT_S = 120

#: 23 §4 source A / TS-1: status snapshot freshness TTL (proposal 24 h).
STATUS_FRESHNESS_MAX_S = 24 * 3600

#: Evidence source identifiers (23 §4 table A..F).
EVIDENCE_SOURCE_STATUS_SNAPSHOT = "A_STATUS_SNAPSHOT"
EVIDENCE_SOURCE_PRE_LAUNCH = "B_PRE_LAUNCH"
EVIDENCE_SOURCE_TICKER = "C_TICKER"
EVIDENCE_SOURCE_CANDLE = "D_CANDLE"
EVIDENCE_SOURCE_CALENDAR_HINT = "E_CALENDAR_HINT"
EVIDENCE_SOURCE_HALT_ANNOUNCEMENT = "F_HALT_ANNOUNCEMENT"

#: Snapshot statuses that positively state non-trading (23 §4 rule (ii)).
NON_TRADING_STATUSES = frozenset({"Break", "Closed"})

#: Snapshot status that positively states trading (23 §4 rule 2).
TRADING_STATUS = "Trading"

#: Decision rule tags (durable evidence rows, 23 §4 Documented Evidence
#: Requirements).
RULE_HALT = "23§4.1(i)"
RULE_BRACKETING = "23§4.1(ii)"
RULE_PRE_LAUNCH = "23§4.1(iii)"
RULE_TRADING = "23§4.2"
RULE_FAIL_CLOSED = "23§4.1/§4.6-fail-closed"

#: Instrument lifecycle states (23 §6).
LIFECYCLE_PRE_LISTING = "PRE_LISTING"
LIFECYCLE_ACTIVE = "ACTIVE"
LIFECYCLE_DELISTED = "DELISTED"
LIFECYCLE_UNKNOWN = "UNKNOWN"

#: Bar width fallback when the expected grid cannot be inspected.
DEFAULT_BAR_WIDTH_S = 60


# ---------------------------------------------------------------------------
# Point-in-time evidence (23 §4 Documented Evidence Requirements)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Evidence:
    """Durable evidence record with point-in-time semantics.

    Mandatory fields per 23 §4: (contract, interval_start, interval_end,
    evidence_source, evidence_ref, captured_at, observed_at, decision_rule).
    PIT availability: ``observed_at <= decision_time``.
    """

    contract: str
    interval_start: int
    interval_end: int
    evidence_source: str
    evidence_ref: str
    captured_at: int
    observed_at: int
    decision_rule: str
    status: str | None = None
    price: float | None = None
    volume: float | None = None
    launch_time: int | None = None
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def is_pit(self, decision_time: int) -> bool:
        """PIT availability: observed at or before the decision moment."""
        return self.observed_at <= decision_time

    def has_provenance(self) -> bool:
        """Credible provenance = non-empty evidence_ref + captured_at."""
        return bool((self.evidence_ref or "").strip()) and self.captured_at > 0

    def covers(self, interval: "Interval") -> bool:
        """The evidence row covers the whole target interval."""
        return self.interval_start <= interval.start and self.interval_end >= interval.end

    def as_dict(self) -> dict[str, Any]:
        return {
            "contract": self.contract,
            "interval_start": self.interval_start,
            "interval_end": self.interval_end,
            "evidence_source": self.evidence_source,
            "evidence_ref": self.evidence_ref,
            "captured_at": self.captured_at,
            "observed_at": self.observed_at,
            "decision_rule": self.decision_rule,
            "status": self.status,
            "price": self.price,
            "volume": self.volume,
            "launch_time": self.launch_time,
            "provenance": dict(self.provenance),
        }


@dataclass(frozen=True)
class Interval:
    """Half-open-ish time interval [start, end] in epoch seconds."""

    start: int
    end: int

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("Interval: end < start")

    def contains(self, at: int) -> bool:
        return self.start <= at <= self.end


def _coerce_interval(interval: "Interval | tuple[int, int]") -> Interval:
    if isinstance(interval, Interval):
        return interval
    start, end = interval
    return Interval(int(start), int(end))


@dataclass(frozen=True)
class SessionDecision:
    """Detailed session decision incl. the durable evidence used."""

    state: str
    decision_rule: str
    evidence: tuple[Evidence, ...]
    reason: str


# ---------------------------------------------------------------------------
# Model 1 — Instrument lifecycle (independent of session and coverage)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LifecycleSnapshot:
    """PIT snapshot of the instrument lifecycle facts (23 §6)."""

    instrument_id: str
    symbol: str
    observed_at: int
    launch_time: int | None = None
    is_pre_listing: bool = False
    delisted: bool = False
    status: str | None = None


@dataclass(frozen=True)
class LifecycleRename:
    """A rename is a NEW instrument identity — never a merge (23 §6)."""

    old_symbol: str
    new_symbol: str
    old_instrument_id: str
    new_instrument_id: str
    effective_from: int
    same_contract: bool = False  # never
    merged: bool = False  # never


class InstrumentLifecycle:
    """Model 1: launchTime / delisting / rename / isPreListing."""

    @staticmethod
    def launch_time(snapshot: LifecycleSnapshot) -> int | None:
        return snapshot.launch_time

    @staticmethod
    def is_pre_listing(snapshot: LifecycleSnapshot, at_time: int) -> bool:
        if snapshot.is_pre_listing:
            return True
        lt = snapshot.launch_time
        return lt is not None and at_time < lt

    @staticmethod
    def is_delisted(snapshot: LifecycleSnapshot) -> bool:
        return bool(snapshot.delisted) or snapshot.status == "Closed"

    @staticmethod
    def rename(
        old_symbol: str,
        new_symbol: str,
        *,
        at_time: int,
    ) -> LifecycleRename:
        """Rename => NEW instrument identity (23 §6, SKHYNIX/SKHY precedent)."""
        if not (old_symbol or "").strip() or not (new_symbol or "").strip():
            raise ValueError("rename: symbols must be non-empty")
        if old_symbol == new_symbol:
            raise ValueError("rename: old and new symbols are identical")
        old_id = instrument_identity(old_symbol)
        new_id = instrument_identity(new_symbol)
        return LifecycleRename(
            old_symbol=old_symbol,
            new_symbol=new_symbol,
            old_instrument_id=old_id,
            new_instrument_id=new_id,
            effective_from=int(at_time),
        )

    @staticmethod
    def state_at(snapshot: LifecycleSnapshot, at_time: int) -> str:
        if InstrumentLifecycle.is_delisted(snapshot):
            return LIFECYCLE_DELISTED
        if InstrumentLifecycle.is_pre_listing(snapshot, at_time):
            return LIFECYCLE_PRE_LISTING
        if snapshot.launch_time is not None and at_time >= snapshot.launch_time:
            return LIFECYCLE_ACTIVE
        if snapshot.status == TRADING_STATUS:
            return LIFECYCLE_ACTIVE
        return LIFECYCLE_UNKNOWN


# ---------------------------------------------------------------------------
# Model 2 — Contract session availability (23 §4 rules 1-7)
# ---------------------------------------------------------------------------


def is_session_observation(
    *,
    observed_at: int,
    price: float | None,
    decision_time: int,
    age_limit_s: int = MARK_AGE_LIMIT_S,
) -> bool:
    """A price observation counts for session rules 1/2 only when fresh.

    Rule 6 (23 §4): a stale last price is NEVER a session observation —
    neither proof of a pause nor proof of availability.
    """
    if price is None or price <= 0:
        return False
    age = decision_time - observed_at
    return 0 <= age <= age_limit_s


class ContractSessionAvailability:
    """Model 2: does the contract trade in the interval (rules 1-7)."""

    @staticmethod
    def decide(
        interval: Interval | tuple[int, int],
        evidence: Iterable[Evidence],
        *,
        decision_time: int | None = None,
        contract: str | None = None,
    ) -> str:
        """Return one of ``protocol.SESSION_STATES`` (fail-closed)."""
        return ContractSessionAvailability.decide_detailed(
            interval,
            evidence,
            decision_time=decision_time,
            contract=contract,
        ).state

    @staticmethod
    def decide_detailed(
        interval: Interval | tuple[int, int],
        evidence: Iterable[Evidence],
        *,
        decision_time: int | None = None,
        contract: str | None = None,
    ) -> SessionDecision:
        iv = _coerce_interval(interval)
        dt = int(decision_time) if decision_time is not None else iv.end
        rows = tuple(evidence)

        # PIT gate (Documented Evidence Requirements): rows observed after
        # the decision are unavailable and cannot contribute.
        usable = tuple(row for row in rows if row.is_pit(dt))
        if contract is not None:
            usable = tuple(row for row in usable if row.contract == contract)
        elif rows:
            contracts = {row.contract for row in rows}
            if len(contracts) > 1:
                # ambiguous identity -> fail-closed
                return SessionDecision(
                    state="UNKNOWN",
                    decision_rule=RULE_FAIL_CLOSED,
                    evidence=(),
                    reason="AMBIGUOUS_EVIDENCE_CONTRACT",
                )
        credible = tuple(
            row
            for row in usable
            if row.evidence_source
            in (
                EVIDENCE_SOURCE_STATUS_SNAPSHOT,
                EVIDENCE_SOURCE_PRE_LAUNCH,
                EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            )
            and row.has_provenance()
        )

        # Contradicting trading observations INSIDE the interval:
        # fresh valid ticker quotes or non-zero-volume candles.  Zero-volume
        # candles are NOT contradictions (rule 5) and missing candles are
        # NEVER observations at all.
        contradictions = tuple(
            row
            for row in usable
            if iv.contains(row.observed_at)
            and (
                (
                    row.evidence_source == EVIDENCE_SOURCE_TICKER
                    and is_session_observation(
                        observed_at=row.observed_at,
                        price=row.price,
                        decision_time=dt,
                    )
                )
                or (
                    row.evidence_source == EVIDENCE_SOURCE_CANDLE
                    and row.volume is not None
                    and row.volume > 0
                )
            )
        )

        def _verified(rule: str, used: Sequence[Evidence], label: str) -> SessionDecision:
            if contradictions:
                return SessionDecision(
                    state="UNKNOWN",
                    decision_rule=RULE_FAIL_CLOSED,
                    evidence=tuple(used),
                    reason=(
                        "CONTRADICTING_TRADING_OBSERVATION_INSIDE_INTERVAL: "
                        f"{label} not trusted"
                    ),
                )
            return SessionDecision(
                state="VERIFIED_NON_TRADING",
                decision_rule=rule,
                evidence=tuple(used),
                reason=label,
            )

        # --- (i) exchange halt / announcement covering the whole interval --
        for row in credible:
            if (
                row.evidence_source == EVIDENCE_SOURCE_HALT_ANNOUNCEMENT
                and row.covers(iv)
            ):
                return _verified(RULE_HALT, (row,), "HALT_ANNOUNCEMENT_COVERS_INTERVAL")

        # --- (iii) pre-launch: launchTime in the future over the interval --
        for row in credible:
            if (
                row.evidence_source == EVIDENCE_SOURCE_PRE_LAUNCH
                and row.launch_time is not None
                and row.launch_time >= iv.end
            ):
                return _verified(
                    RULE_PRE_LAUNCH, (row,), "PRE_LAUNCH_BEFORE_LAUNCH_TIME"
                )

        # --- (ii) two PIT status snapshots bracketing the interval --------
        pre = tuple(
            row
            for row in credible
            if row.evidence_source == EVIDENCE_SOURCE_STATUS_SNAPSHOT
            and row.status in NON_TRADING_STATUSES
            and row.observed_at <= iv.start
        )
        post = tuple(
            row
            for row in credible
            if row.evidence_source == EVIDENCE_SOURCE_STATUS_SNAPSHOT
            and row.status in NON_TRADING_STATUSES
            and row.observed_at >= iv.end
        )
        if pre and post:
            return _verified(
                RULE_BRACKETING,
                (pre[0], post[-1]),
                "TWO_PIT_STATUS_SNAPSHOTS_BRACKET_INTERVAL",
            )

        # --- rule 2: TRADING_AVAILABLE = fresh A='Trading' + fresh price --
        fresh_status = tuple(
            row
            for row in credible
            if row.evidence_source == EVIDENCE_SOURCE_STATUS_SNAPSHOT
            and row.status == TRADING_STATUS
            and 0 <= dt - row.observed_at <= STATUS_FRESHNESS_MAX_S
        )
        fresh_price = tuple(
            row
            for row in usable
            if row.evidence_source == EVIDENCE_SOURCE_TICKER
            and is_session_observation(
                observed_at=row.observed_at, price=row.price, decision_time=dt
            )
        )
        if fresh_status and fresh_price:
            return SessionDecision(
                state="TRADING_AVAILABLE",
                decision_rule=RULE_TRADING,
                evidence=(fresh_status[0], fresh_price[0]),
                reason="FRESH_STATUS_TRADING_AND_FRESH_PRICE_OBSERVATION",
            )

        # --- fail-closed (rules 4/6): never infer a pause from data gaps --
        return SessionDecision(
            state="UNKNOWN",
            decision_rule=RULE_FAIL_CLOSED,
            evidence=tuple(usable),
            reason="INSUFFICIENT_CREDIBLE_EVIDENCE_FAIL_CLOSED",
        )


# ---------------------------------------------------------------------------
# Model 3 — Candle coverage (a data gap is never a session)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candle:
    """One bar on the expected grid (zero-volume bars are still bars)."""

    open_time: int
    volume: float = 0.0
    close: float | None = None


@dataclass(frozen=True)
class CoverageGap:
    """One contiguous missing run on the expected grid."""

    start: int  # first missing bar open_time
    end: int  # exclusive end = last missing open_time + bar width
    missing_bars: int
    duration_s: int
    state: str  # TEMPORARY | UNRESOLVED


def touch_eligible(candle: Candle) -> bool:
    """Rule 5: any present bar (incl. zero-volume) is a valid touch bar."""
    return candle is not None


def fill_eligible(candle: Candle) -> bool:
    """Rule 5: zero-volume bars are NEVER fill-eligible."""
    return bool(candle) and candle.volume > 0


def _coerce_candle(raw: Any) -> Candle:
    if isinstance(raw, Candle):
        return raw
    if isinstance(raw, Mapping):
        return Candle(
            open_time=int(raw["open_time"]),
            volume=float(raw.get("volume", 0.0)),
            close=raw.get("close"),
        )
    open_time, volume = raw[0], raw[1]
    return Candle(open_time=int(open_time), volume=float(volume))


def _bar_width(grid: Sequence[int]) -> int:
    diffs = [
        b - a
        for a, b in zip(sorted(grid), sorted(grid)[1:])
        if b > a
    ]
    return min(diffs) if diffs else DEFAULT_BAR_WIDTH_S


class CandleCoverage:
    """Model 3: minute-grid completeness (COMPLETE/TEMPORARY/UNRESOLVED/RECOVERED).

    Missing candles are NEVER evidence of a trading pause (23 §2, REM-05 §3).
    A gap up to ``protocol.GAP_TEMPORARY_THRESHOLD_S`` (30 min) is
    ``TEMPORARY``; longer is ``UNRESOLVED``; a previously open gap whose bars
    arrive later is ``RECOVERED`` (rule 7 — re-evaluation by the same rules;
    settled fills are never rewritten).
    """

    @staticmethod
    def gaps(
        candles: Iterable[Any],
        expected_grid: Iterable[int],
    ) -> tuple[CoverageGap, ...]:
        grid = sorted({int(t) for t in expected_grid})
        if not grid:
            return ()
        width = _bar_width(grid)
        present = {_coerce_candle(c).open_time for c in candles}
        runs: list[tuple[int, int]] = []
        current: list[int] = []
        for ts in grid:
            if ts in present:
                if current:
                    runs.append((current[0], current[-1]))
                    current = []
            else:
                current.append(ts)
        if current:
            runs.append((current[0], current[-1]))

        out: list[CoverageGap] = []
        for first, last in runs:
            missing = sum(1 for ts in grid if first <= ts <= last)
            duration = (last - first) + width
            state = (
                "TEMPORARY"
                if duration <= protocol.GAP_TEMPORARY_THRESHOLD_S
                else "UNRESOLVED"
            )
            out.append(
                CoverageGap(
                    start=first,
                    end=last + width,
                    missing_bars=missing,
                    duration_s=duration,
                    state=state,
                )
            )
        return tuple(out)

    @staticmethod
    def classify(
        candles: Iterable[Any],
        expected_grid: Iterable[int],
        *,
        previous: str | None = None,
    ) -> str:
        """Classify coverage of ``expected_grid`` by ``candles``.

        ``previous`` is the earlier classification of the same range; when
        the grid is complete again after a TEMPORARY/UNRESOLVED gap the
        resolution is ``RECOVERED`` (rule 7).
        """
        gaps = CandleCoverage.gaps(candles, expected_grid)
        if not gaps:
            if previous in (
                protocol.COVERAGE_STATES[1],  # TEMPORARY
                protocol.COVERAGE_STATES[2],  # UNRESOLVED
                protocol.COVERAGE_STATES[3],  # RECOVERED
            ):
                return protocol.COVERAGE_STATES[3]  # RECOVERED
            return protocol.COVERAGE_STATES[0]  # COMPLETE
        states = {gap.state for gap in gaps}
        if "UNRESOLVED" in states:
            return protocol.COVERAGE_STATES[2]  # UNRESOLVED
        return protocol.COVERAGE_STATES[1]  # TEMPORARY

    @staticmethod
    def resolve(
        gap_state: str,
        *,
        recovered: bool = False,
        verified_non_trading: bool = False,
    ) -> str:
        """Rule 7 resolution guard.

        An open gap may resolve ONLY to ``RECOVERED`` (late bars arrived) or
        ``VERIFIED_NON_TRADING`` (pause confirmed by 23 §4 п.1); anything else
        keeps the gap state.  Settled fill decisions are never rewritten here
        (append-only audit elsewhere).
        """
        if verified_non_trading:
            return "VERIFIED_NON_TRADING"
        if recovered:
            return protocol.COVERAGE_STATES[3]  # RECOVERED
        return gap_state
