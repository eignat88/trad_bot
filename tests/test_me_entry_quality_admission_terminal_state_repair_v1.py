"""Phase 01/03/04/05 defect reproduction + repair acceptance tests.

ME_ENTRY_QUALITY_ADMISSION_TERMINAL_STATE_REPAIR_V1 (issue #359).

Baseline defects covered:

* **RC1** — ``_enter()`` never registers terminal ``ENTERED``: the entered
  event stays in the pending queue and the next retry records a
  contradictory ``SYMBOL_REJECTED`` / ``SYMBOL_ALREADY_OPEN`` decision
  (production: 58/70 events, 82.9%).
* **RC2** — restart recovery lets contradictory historical admission rows
  overwrite the authoritative durable ``TERMINAL_ENTERED`` state.
* **RC3** — terminal redelivery / restart replay can re-record the
  economic entry observation (``execution_observation`` has no unique
  constraint) and must never create a second economic entry.

Every test asserts the POST-REPAIR contract, so on the unfixed baseline the
RC1/RC2/RC3 tests fail — that failure IS the deterministic reproduction.
Existing terminal outcomes, frozen protocol parameters and the fingerprint
are asserted as regression guards (Phase 08).

Research-only.  PostgreSQL tests use the isolated ``scratch_database()``
fixture — never a production database.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from contextlib import contextmanager
from dataclasses import replace

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1 import persistence
from app.research.me_entry_quality_prospective_oos_v1.constants import (
    CAPACITY_OPEN_POSITIONS,
    EXIT_ORDER,
    INITIAL_BALANCE,
    MAX_HOLD_MINUTES,
    SL_MULTIPLIER,
    SYMBOL_COOLDOWN_HOURS,
    TP1_MULTIPLIER,
    TP2_MULTIPLIER,
    TP3_MULTIPLIER,
    VARIANTS,
    VARIANT_IDS,
    STATUS_CAPACITY_PENDING,
    STATUS_ENTERED,
    STATUS_FILTER_REJECTED,
    STATUS_SOURCE_BLOCKED,
    STATUS_SYMBOL_REJECTED,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    VariantRows,
    admission_decision_row,
    build_variant_state,
    event_state_for_decision,
    is_cursor_key,
    position_row,
    source_event_row,
)
from app.research.me_entry_quality_prospective_oos_v1.protocol import (
    protocol_fingerprint,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    STATUS_CLOSED,
    STATUS_OPEN,
    AdmissionRecord,
    EXIT_TAKE_PROFIT_1,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE,
    at,
    at_ms,
    build_runtime,
    flat_1m_rows,
    make_event,
    rising_1m_rows,
)
from tests.me_pqo_v1_fixtures import (
    PG_AVAILABLE,
    PG_SKIP_REASON,
    InMemoryRepository,
    requires_pg,
    scratch_database,
)
from tests.test_me_entry_quality_prospective_oos_v1_runtime_service import (
    feed_event,
    flat_candles,
    make_service,
)

FROZEN_FINGERPRINT = \
    "9c918fd85c0587c8985865ddb3c92107975a2b559304b4c9a5c7dca235725357"

# The repair introduces an explicit reconciliation failure type; on the
# unfixed baseline it does not exist yet and the tests that require it fail.
RecoveryConflictError = getattr(persistence, "RecoveryConflictError", None)

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "AVAXUSDT", "LINKUSDT")


def _require_repair_symbol() -> None:
    if RecoveryConflictError is None:
        pytest.fail(
            "persistence.RecoveryConflictError is missing: restart recovery "
            "has no explicit reconciliation-failure path (unfixed baseline)")


def entry_observations(repo) -> list[dict]:
    return [r for r in repo.observation_rows
            if (r.get("source_coverage") or {}).get("kind") == "ENTRY_DECISION"]


def admission_rows_for(repo, key: str) -> list[dict]:
    return [r for r in repo.admission_rows if r["source_event_key"] == key]


def repo_snapshot(repo) -> dict:
    """Everything an economic entry may touch — must be stable on redelivery."""
    return {
        "positions": dict(repo.position_rows),
        "legs": list(repo.leg_rows),
        "entry_obs": len(entry_observations(repo)),
        "admissions": [dict(r) for r in repo.admission_rows],
        "balance": dict(repo.balance_rows),
        # cursor sentinel rows are re-acked on every delivery — pipeline
        # bookkeeping, not admission state
        "event_state": {k: v for k, v in repo.event_state_rows.items()
                        if not is_cursor_key(k[1])},
    }


# ==========================================================================
# RC1 — Phase 01: SOURCE_BLOCKED / CAPACITY_PENDING / immediate entry
# ==========================================================================
def test_source_blocked_recovery_enters_once_and_never_contradicts():
    """Phase 01.5.1 — SOURCE_BLOCKED -> ENTERED -> (baseline) SYMBOL_REJECTED.

    After the repair the entered event is terminal, leaves the pending
    queue, and subsequent cycles record nothing new.
    """
    candles = {s: flat_1m_rows(BASE - dt.timedelta(minutes=240), 300)
               for s in SYMBOLS if s != "BTCUSDT"}   # BTC data is MISSING
    service, repo, transport = make_service(variant_ids=("C",),
                                            funding_rate=0.0, candles=candles)
    feed_event(transport, "e1", "BTCUSDT", 0.0)
    service.cycle(at(1.0))
    rt = service.runtimes["C"]
    assert len(rt.state.pending) == 1, "missing market data must PEND"
    key = next(iter(rt.state.pending))
    assert rt.state.terminal.get(key) != "ENTERED"

    # market data arrives: a full rising 120-minute window passes the gate
    service.market_feed.candle_source.rows["BTCUSDT"] = rising_1m_rows(
        BASE - dt.timedelta(minutes=240), 240)
    service.cycle(at(2.0))
    assert len(rt.state.positions) == 1, "exactly one position"
    assert rt.state.terminal.get(key) == "ENTERED", \
        "RC1: a successful entry must be terminal ENTERED"
    assert key not in rt.state.pending, \
        "RC1: an entered event must leave the pending queue"
    balance_after_entry = rt.state.balance
    entry_rows = [r for r in admission_rows_for(repo, key)
                  if r["status"] == STATUS_ENTERED]
    assert len(entry_rows) == 1

    # subsequent runtime cycles must be completely silent
    service.cycle(at(3.0))
    service.cycle(at(4.0))
    rejects = [r for r in admission_rows_for(repo, key)
               if r["status"] == STATUS_SYMBOL_REJECTED]
    assert rejects == [], "RC1: no contradictory post-ENTERED rejection"
    assert rt.state.terminal.get(key) == "ENTERED"
    assert key not in rt.state.pending
    assert len(rt.state.positions) == 1
    assert rt.state.balance == balance_after_entry, "no rebbooking"
    assert len(admission_rows_for(repo, key)) == len(
        [r for r in admission_rows_for(repo, key)
         if r["status"] != STATUS_SYMBOL_REJECTED])


def test_capacity_pending_recovery_enters_once_and_never_contradicts():
    """Phase 01.5.2 — CAPACITY_PENDING -> slot frees -> ENTERED (once)."""
    service, repo, transport = make_service(variant_ids=("A",),
                                            funding_rate=0.0, max_open=1)
    feed_event(transport, "e1", "BTCUSDT", 0.0)
    feed_event(transport, "e2", "ETHUSDT", 1.0)
    service.cycle(at(2.0))
    rt = service.runtimes["A"]
    assert len(rt.state.positions) == 1
    assert len(rt.state.pending) == 1, "capacity must PEND the second event"
    key2 = next(iter(rt.state.pending))

    # free the slot: the BTC position runs its full TP ladder to terminal
    feed = service.market_feed
    feed.prices["BTCUSDT"] = [(at_ms(-240), 100.0), (at_ms(3), 80.0),
                              (at_ms(4), 80.0), (at_ms(5), 80.0)]
    service.cycle(at(3.0))
    service.cycle(at(4.0))
    service.cycle(at(5.0))
    assert rt.state.positions[0].status == STATUS_CLOSED

    # the capacity-pending event enters when the slot frees (before TTL)
    service.cycle(at(6.0))
    eth = [p for p in rt.state.positions if p.symbol == "ETHUSDT"]
    assert len(eth) == 1 and eth[0].status == STATUS_OPEN
    assert rt.state.terminal.get(key2) == "ENTERED", \
        "RC1: capacity recovery entry must be terminal"
    assert key2 not in rt.state.pending, "RC1: entered event leaves pending"
    balance_after = rt.state.balance

    service.cycle(at(7.0))
    service.cycle(at(8.0))
    rejects = [r for r in admission_rows_for(repo, key2)
               if r["status"] == STATUS_SYMBOL_REJECTED]
    assert rejects == [], "RC1: no contradictory post-ENTERED rejection"
    assert len([p for p in rt.state.positions
                if p.symbol == "ETHUSDT"]) == 1, "exactly one position"
    assert rt.state.balance == balance_after, "no rebbooking"
    assert rt.state.terminal.get(key2) == "ENTERED"
    assert key2 not in rt.state.pending


def test_immediate_entry_is_terminal_and_redelivery_is_diagnostic():
    """Phase 01.5.3 — immediate entry (no prior pending) + redelivery."""
    rt, _src, _feed = build_runtime("A", as_of_minutes=10, funding_rate=0.0)
    ev = make_event("BTCUSDT", signal_minutes=0.0)
    rec = rt.admit(ev, at(10))
    assert rec.status == STATUS_ENTERED
    key = ev.source_event_key
    assert rt.state.terminal.get(key) == "ENTERED", \
        "RC1: immediate entry must be terminal"
    assert key not in rt.state.pending
    balance = rt.state.balance
    n_positions = len(rt.state.positions)

    rec2 = rt.admit(ev, at(11))
    assert rec2.status == STATUS_ENTERED, \
        "RC1/RC3: redelivery of a terminal event keeps the terminal status"
    assert rec2.status_reason == "ALREADY_TERMINAL"
    assert len(rt.state.positions) == n_positions, "no second position"
    assert rt.state.balance == balance, "no second fee/slippage deduction"
    assert rt.state.terminal.get(key) == "ENTERED"
    assert key not in rt.state.pending
    assert len(rt.state.open_by_symbol) == 1


# ==========================================================================
# RC3 — Phase 04: exactly-once / redelivery
# ==========================================================================
def test_same_process_duplicate_delivery_is_suppressed():
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    assert len(rt.state.positions) == 1
    before = repo_snapshot(repo)

    feed_event(transport, "e1")            # the SAME raw event again
    service.cycle(at(2.0))
    after = repo_snapshot(repo)
    assert after["positions"] == before["positions"]
    assert after["entry_obs"] == before["entry_obs"]
    assert after["admissions"] == before["admissions"]
    assert after["balance"] == before["balance"]
    assert after["event_state"] == before["event_state"]


def test_restart_does_not_duplicate_entry_observations():
    """RC3 core: a restart must not replay historical economic entries."""
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    assert len(entry_observations(repo)) == 1, "one economic entry observed"

    # RESTART: brand-new service over the same durable repository
    service2, _repo2, _t2 = make_service(repo=repo, funding_rate=0.0,
                                         transport=transport)
    assert _repo2 is repo
    service2.cycle(at(5.0))
    service2.cycle(at(6.0))
    assert len(entry_observations(repo)) == 1, \
        "RC3: restart replay must not duplicate the entry observation"
    rt2 = service2.runtimes["A"]
    assert len(rt2.state.positions) == 1


def test_terminal_redelivery_persists_no_new_economic_entry():
    """A direct redelivery of a terminal ENTERED event is diagnostic only."""
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    key = pos.source_event_key
    ev = service.capture.get(key)
    assert ev is not None, "the captured source event is retrievable"

    pos_before = dict(repo.position_rows)
    obs_before = len(entry_observations(repo))
    adm_before = len(admission_rows_for(repo, key))
    balance_before = repo.balance_rows["A"][0]

    rec = rt.admit(ev, at(5.0))
    assert rec.status == STATUS_ENTERED, \
        "RC1: redelivery of a terminal ENTERED event must not be rejected"
    assert rec.status_reason == "ALREADY_TERMINAL"
    service._persist_decision(rt, rec, at(5.0))

    assert dict(repo.position_rows) == pos_before, "no second position"
    assert len(entry_observations(repo)) == obs_before, \
        "RC3: no duplicate entry observation"
    assert repo.balance_rows["A"][0] == balance_before, "balance untouched"
    rows = admission_rows_for(repo, key)
    assert len(rows) == adm_before + 1, "the diagnostic row IS recorded"
    assert rows[-1]["status"] == STATUS_ENTERED
    assert rows[-1]["status_reason"] == "ALREADY_TERMINAL"


def test_redelivery_after_position_closure_creates_nothing_new():
    service, repo, transport = make_service(funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    rt = service.runtimes["A"]
    pos = rt.state.positions[0]
    feed = service.market_feed
    feed.prices["BTCUSDT"] = [(at_ms(-240), 100.0), (at_ms(2), 94.0),
                              (at_ms(3), 92.0), (at_ms(4), 89.0)]
    service.cycle(at(2.0))
    service.cycle(at(3.0))
    service.cycle(at(4.0))
    assert pos.status == STATUS_CLOSED
    key = pos.source_event_key
    before = repo_snapshot(repo)
    assert rt.state.terminal.get(key) == "ENTERED", \
        "RC1: closure must not erase the terminal ENTERED marker"

    feed_event(transport, "e1")            # replay after closure
    service.cycle(at(5.0))
    after = repo_snapshot(repo)
    assert after["positions"] == before["positions"]
    assert after["entry_obs"] == before["entry_obs"]
    assert after["balance"] == before["balance"]
    assert after["event_state"] == before["event_state"]
    assert rt.state.terminal.get(key) == "ENTERED"
    assert len(rt.state.positions) == 1


# ==========================================================================
# RC2 — Phase 01.5.4 / Phase 03: restart recovery with contradictions
# ==========================================================================
def _position_and_event(*, closed: bool):
    """One ENTERED position (OPEN or CLOSED) + its SourceEvent."""
    rt, _src, _feed = build_runtime("A", as_of_minutes=20000, funding_rate=0.0)
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="rc2")
    rec = rt.admit(ev, at(0.1))
    assert rec.status == STATUS_ENTERED
    pos = rt.state.positions[0]
    if closed:
        leg = rt.evaluate_exits(pos, at(10.0), 94.0)
        assert leg is not None and leg.exit_reason == EXIT_TAKE_PROFIT_1
        rt.close_at_deadline(pos, at(7200.0), 90.0)
        assert pos.status == STATUS_CLOSED
    return rt, ev, rec, pos


def _contradictory_rows(*, closed: bool) -> VariantRows:
    """attempt 1 = SOURCE_BLOCKED, 2 = ENTERED, 3 = SYMBOL_REJECTED.

    The durable event_state is TERMINAL_ENTERED and the position ledger
    holds the committed position — the exact production contradiction.
    """
    rt, ev, rec, pos = _position_and_event(closed=closed)
    key = ev.source_event_key
    # close-leg ROWS (build_variant_state consumes row dicts)
    leg_repo = InMemoryRepository()
    if pos.legs:
        leg_repo.insert_position(pos)
        for leg in pos.legs:
            leg_repo.insert_close_leg(pos.position_key, leg)
    leg_rows = [dict(r) for r in leg_repo.leg_rows]
    rec1 = AdmissionRecord(
        source_event_key=key, variant_id="A", attempt_no=1,
        decided_at=at(0.0), decision_time_ms=at_ms(0.0),
        status=STATUS_SOURCE_BLOCKED, status_reason="SOURCE:INCOMPLETE_WINDOW",
        guards={"order": 5}, feature_snapshot=None)
    rec2 = replace(rec, attempt_no=2)
    rec3 = AdmissionRecord(
        source_event_key=key, variant_id="A", attempt_no=3,
        decided_at=at(12.0), decision_time_ms=at_ms(12.0),
        status=STATUS_SYMBOL_REJECTED, status_reason="SYMBOL_ALREADY_OPEN",
        guards={"order": 2}, feature_snapshot=None)
    return VariantRows(
        variant_id="A",
        balance_row={"balance": rt.state.balance, "updated_at": at(12.0)},
        positions=[position_row(pos)],
        close_legs=leg_rows,
        admissions=[admission_decision_row(r) for r in (rec1, rec2, rec3)],
        event_states=[{
            "variant_id": "A", "source_event_key": key,
            "state": "TERMINAL_ENTERED", "last_attempt_no": 3,
            "updated_at": at(12.0),
        }],
        source_events=[],
        funding_settlements=[],
    )


@pytest.mark.parametrize("closed", [False, True],
                         ids=["position_OPEN", "position_CLOSED"])
def test_recovery_preserves_entered_despite_contradictory_history(closed):
    """Phase 03 — authoritative TERMINAL_ENTERED is never downgraded."""
    rows = _contradictory_rows(closed=closed)
    key = rows.event_states[0]["source_event_key"]
    state = build_variant_state(rows)

    assert state.terminal.get(key) == "ENTERED", \
        "RC2: contradictory historical rejects must not overwrite ENTERED"
    assert key not in state.pending, "a terminal event is never pending"
    assert state.attempts[key] == 3, "attempt counter stays monotonic"
    assert len(state.positions) == 1
    assert [d.attempt_no for d in state.decisions] == [1, 2, 3]
    # the historical anomaly stays VISIBLE for monitoring
    conflicts = (state.recovery_state or {}).get("terminal_conflicts")
    assert conflicts, "RC2: the contradiction must be surfaced, not hidden"
    assert conflicts[0]["attempt_no"] == 3
    assert conflicts[0]["status"] == STATUS_SYMBOL_REJECTED
    assert conflicts[0]["status_reason"] == "SYMBOL_ALREADY_OPEN"


def test_recovery_fails_loudly_on_contradictory_authoritative_records():
    """Phase 03 rule 7 — explicit reconciliation failure, never a fabrication."""
    _require_repair_symbol()
    rt, ev, rec, pos = _position_and_event(closed=False)
    key = ev.source_event_key
    base = dict(
        variant_id="A",
        balance_row={"balance": rt.state.balance, "updated_at": at(12.0)},
        close_legs=[], source_events=[], funding_settlements=[],
    )

    # (a) durable TERMINAL_ENTERED WITHOUT a committed position
    rows_a = VariantRows(
        positions=[],
        admissions=[admission_decision_row(rec)],
        event_states=[{"variant_id": "A", "source_event_key": key,
                       "state": "TERMINAL_ENTERED", "last_attempt_no": 1,
                       "updated_at": at(12.0)}],
        **base)
    with pytest.raises(RecoveryConflictError):
        build_variant_state(rows_a)

    # (b) a committed position WITHOUT durable TERMINAL_ENTERED
    rows_b = VariantRows(
        positions=[position_row(pos)],
        admissions=[],
        event_states=[{"variant_id": "A", "source_event_key": key,
                       "state": "PENDING", "last_attempt_no": 0,
                       "updated_at": at(12.0)}],
        **base)
    with pytest.raises(RecoveryConflictError):
        build_variant_state(rows_b)

    # (c) an ENTERED admission WITHOUT a committed position
    rows_c = VariantRows(
        positions=[],
        admissions=[admission_decision_row(rec)],
        event_states=[],
        **base)
    with pytest.raises(RecoveryConflictError):
        build_variant_state(rows_c)


def test_other_terminal_outcomes_retain_their_semantics():
    """Phase 03 rule 8 — non-ENTERED terminal outcomes are unchanged."""
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="sem")
    key = ev.source_event_key
    src_row = source_event_row(ev)

    def state_for(event_state: str, statuses: tuple[str, ...],
                  *, last_attempt: int, with_source: bool = False):
        admissions = [
            admission_decision_row(AdmissionRecord(
                source_event_key=key, variant_id="A", attempt_no=i + 1,
                decided_at=at(i), decision_time_ms=at_ms(i),
                status=status, status_reason="", guards={},
                feature_snapshot=None))
            for i, status in enumerate(statuses)]
        return build_variant_state(VariantRows(
            variant_id="A",
            balance_row={"balance": INITIAL_BALANCE, "updated_at": at(5.0)},
            positions=[], close_legs=[], admissions=admissions,
            event_states=[{"variant_id": "A", "source_event_key": key,
                           "state": event_state,
                           "last_attempt_no": last_attempt,
                           "updated_at": at(5.0)}],
            source_events=[src_row] if with_source else [],
            funding_settlements=[]))

    # FILTER_REJECTED (event_state + admission agree)
    s = state_for("TERMINAL_FILTER_REJECTED",
                  (STATUS_SOURCE_BLOCKED, STATUS_FILTER_REJECTED),
                  last_attempt=2)
    assert s.terminal.get(key) == STATUS_FILTER_REJECTED
    assert key not in s.pending

    # EXPIRED
    s = state_for("TERMINAL_EXPIRED", (STATUS_SOURCE_BLOCKED, "EXPIRED"),
                  last_attempt=2)
    assert s.terminal.get(key) == "EXPIRED"
    assert key not in s.pending

    # SOURCE_BLOCKED at the TTL boundary is terminal
    s = state_for("TERMINAL_SOURCE_BLOCKED", (STATUS_SOURCE_BLOCKED,),
                  last_attempt=1)
    assert s.terminal.get(key) == STATUS_SOURCE_BLOCKED
    assert key not in s.pending

    # a PENDING event is restored into the retry queue (with its event row)
    s = state_for("PENDING", (STATUS_SOURCE_BLOCKED, STATUS_CAPACITY_PENDING),
                  last_attempt=2, with_source=True)
    assert key in s.pending
    assert key not in s.terminal

    # a plain SYMBOL_REJECTED stays terminal
    s = state_for("TERMINAL_REJECTED", (STATUS_SYMBOL_REJECTED,),
                  last_attempt=1)
    assert s.terminal.get(key) == STATUS_SYMBOL_REJECTED

    # cursor sentinel rows are invisible to the reconstructed state
    s = build_variant_state(VariantRows(
        variant_id="A",
        balance_row=None, positions=[], close_legs=[], admissions=[],
        event_states=[
            {"variant_id": "A", "source_event_key": key,
             "state": "PENDING", "last_attempt_no": 1,
             "updated_at": at(5.0)},
            {"variant_id": "A", "source_event_key": "__CURSOR__:c1",
             "state": "PENDING", "last_attempt_no": 9,
             "updated_at": at(5.0)},
        ],
        source_events=[src_row], funding_settlements=[]))
    assert key in s.pending
    assert all(not is_cursor_key(k) for k in s.pending)
    assert all(not is_cursor_key(k) for k in s.terminal)
    assert all(not is_cursor_key(k) for k in s.attempts)


def test_recovery_rebuilds_cooldown_and_capacity_from_positions():
    """Cooldown / capacity reconstruction (regression guard)."""
    rt, ev, rec, pos = _position_and_event(closed=False)
    key = ev.source_event_key
    state = build_variant_state(VariantRows(
        variant_id="A",
        balance_row={"balance": rt.state.balance, "updated_at": at(12.0)},
        positions=[position_row(pos)], close_legs=[],
        admissions=[admission_decision_row(rec)],
        event_states=[{"variant_id": "A", "source_event_key": key,
                       "state": "TERMINAL_ENTERED", "last_attempt_no": 1,
                       "updated_at": at(12.0)}],
        source_events=[], funding_settlements=[]))
    assert state.last_committed_entry[pos.symbol] == pos.entered_at
    assert state.open_by_symbol[pos.symbol] == pos.position_key
    assert state.open_count() == 1
    assert state.open_count() < CAPACITY_OPEN_POSITIONS   # capacity=12
    assert CAPACITY_OPEN_POSITIONS == 12


# ==========================================================================
# Phase 05 — persistence failure / crash consistency (in-memory repo)
# ==========================================================================
class InjectedFailureRepository(InMemoryRepository):
    """Rolls back the whole transaction when a named write is reached."""

    def __init__(self, fail_method: str):
        super().__init__()
        self.fail_method = fail_method
        self.failed_once = False

    def _maybe_fail(self, name: str) -> None:
        if name == self.fail_method and not self.failed_once:
            self.failed_once = True
            raise RuntimeError(f"injected failure in {name}")

    def insert_admission_decision(self, rec):
        self._maybe_fail("insert_admission_decision")
        return super().insert_admission_decision(rec)

    def upsert_event_state(self, *a, **kw):
        self._maybe_fail("upsert_event_state")
        return super().upsert_event_state(*a, **kw)

    def insert_position(self, *a, **kw):
        self._maybe_fail("insert_position")
        return super().insert_position(*a, **kw)

    def insert_execution_observation(self, *a, **kw):
        self._maybe_fail("insert_execution_observation")
        return super().insert_execution_observation(*a, **kw)

    def upsert_virtual_balance(self, *a, **kw):
        self._maybe_fail("upsert_virtual_balance")
        return super().upsert_virtual_balance(*a, **kw)


@pytest.mark.parametrize("method", [
    "insert_admission_decision",
    "upsert_event_state",
    "insert_position",
    "insert_execution_observation",
    "upsert_virtual_balance",
])
def test_persistence_failure_at_each_boundary_rolls_back_the_whole_entry(
        method):
    """Phase 05 — no partially valid economic entry, then exactly-once."""
    repo = InjectedFailureRepository(method)
    service, repo, transport = make_service(repo=repo, funding_rate=0.0)
    feed_event(transport, "e1")

    with pytest.raises(RuntimeError, match=f"injected failure in {method}"):
        service.cycle(at(1.0))            # original error stays observable

    # nothing durable: the entry never partially commits
    assert repo.admission_rows == [], f"{method}: admission rolled back"
    assert repo.position_rows == {}, f"{method}: position rolled back"
    assert entry_observations(repo) == [], f"{method}: observation rolled back"
    assert not any(r["state"] == "TERMINAL_ENTERED"
                   for r in repo.event_state_rows.values()), \
        f"{method}: event_state rolled back"

    # recovery converges to exactly-once
    service.cycle(at(2.0))
    rt = service.runtimes["A"]
    assert len(rt.state.positions) == 1
    assert len(repo.position_rows) == 1
    assert len(entry_observations(repo)) == 1, "exactly one entry observation"
    entered = [r for r in repo.admission_rows if r["status"] == STATUS_ENTERED]
    assert len(entered) == 1
    assert sum(1 for r in repo.event_state_rows.values()
               if r["state"] == "TERMINAL_ENTERED") == 1
    entered_key = rt.state.positions[0].source_event_key
    assert rt.state.terminal.get(entered_key) == STATUS_ENTERED
    # and a further cycle changes nothing
    service.cycle(at(3.0))
    assert len(entry_observations(repo)) == 1
    assert len(repo.position_rows) == 1


def test_cursor_ack_failure_redelivers_idempotently():
    """Phase 05 — interrupted source-cursor acknowledgement: no loss, no dup."""
    class AckFailRepository(InMemoryRepository):
        def __init__(self):
            super().__init__()
            self.fail_once = True

        def save_pipeline_cursor(self, variant_id, cursor):
            if self.fail_once:
                self.fail_once = False
                raise RuntimeError("injected cursor ack failure")
            return super().save_pipeline_cursor(variant_id, cursor)

    repo = AckFailRepository()
    service, repo, transport = make_service(repo=repo, funding_rate=0.0)
    feed_event(transport, "e1")
    report = service.cycle(at(1.0))
    # the capture succeeded; only the ack failed -> the event is redelivered
    assert len(entry_observations(repo)) == 1
    assert len(repo.position_rows) == 1

    report2 = service.cycle(at(2.0))      # redelivery after the failed ack
    assert len(repo.position_rows) == 1, "redelivery must not rebook"
    assert len(entry_observations(repo)) == 1, \
        "redelivery must not duplicate the entry observation"
    rt = service.runtimes["A"]
    ack_key = rt.state.positions[0].source_event_key
    assert rt.state.terminal.get(ack_key) == STATUS_ENTERED


# ==========================================================================
# Phase 05 — crash consistency against REAL PostgreSQL (isolated scratch DB)
# ==========================================================================
@pytest.fixture()
def db_repo():
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)
    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        Repository,
    )
    with scratch_database() as dsn:
        repo = Repository(dsn).connect()
        try:
            yield repo
        finally:
            repo.close()


def _activate_pg(repo) -> None:
    """Insert the activation row the administrative contour owns."""
    from app.research.me_entry_quality_prospective_oos_v1.constants import (
        EXPERIMENT_ID, PROTOCOL_VERSION, SCHEMA,
    )
    with repo.transaction():
        repo.connect()
        with repo._conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO {SCHEMA}.activation "
                "(experiment_id, status, freeze_ts, protocol_version, "
                " protocol_fingerprint) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (experiment_id) DO NOTHING",
                # freeze STRICTLY BEFORE the prospective events (098 guard:
                # signal_time <= freeze_ts is refused) — mirrors production
                # where the freeze precedes the first captured signal.
                (EXPERIMENT_ID, "ACTIVE", at(-60.0), PROTOCOL_VERSION,
                 FROZEN_FINGERPRINT))


@requires_pg
def test_pg_restart_recovery_preserves_entered_with_contradictory_history(
        db_repo):
    """Phase 01.5.4 on real PostgreSQL — OPEN and CLOSED positions."""
    _activate_pg(db_repo)
    dsn = db_repo._dsn
    for closed in (False, True):
        suffix = "c" if closed else "o"
        service, _repo, transport = make_service(
            repo=db_repo, funding_rate=0.0, transport=None)
        feed_event(transport, f"e_{suffix}")
        service.cycle(at(1.0))
        rt = service.runtimes["A"]
        assert len(rt.state.positions) == 1
        pos = rt.state.positions[0]
        key = pos.source_event_key
        if closed:
            feed = service.market_feed
            feed.prices[pos.symbol] = [(at_ms(-240), 100.0), (at_ms(2), 94.0),
                                       (at_ms(3), 92.0), (at_ms(4), 89.0)]
            service.cycle(at(2.0))
            service.cycle(at(3.0))
            service.cycle(at(4.0))
            assert pos.status == STATUS_CLOSED

        # inject the historical contradiction EXACTLY as production has it:
        # attempt 3 = SYMBOL_REJECTED / SYMBOL_ALREADY_OPEN after the entry
        with db_repo.transaction():
            db_repo.connect()
            with db_repo._conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO research_me_entry_quality_prospective_oos."
                    "admission_decision (source_event_key, variant_id, "
                    "attempt_no, decided_at, decision_time, status, "
                    "status_reason, guards) "
                    "VALUES (%s, 'A', 3, %s, %s, 'SYMBOL_REJECTED', "
                    "'SYMBOL_ALREADY_OPEN', '{}'::jsonb)",
                    (key, at(12.0), at(12.0)))

        # RESTART over the same durable database
        service2, _r2, _t2 = make_service(repo=db_repo, funding_rate=0.0)
        rt2 = service2.runtimes["A"]
        state_key = key
        assert rt2.state.terminal.get(state_key) == "ENTERED", \
            "RC2: durable TERMINAL_ENTERED survives contradictory history"
        assert state_key not in rt2.state.pending
        assert rt2.state.attempts[state_key] == 3, "monotonic attempts"
        assert len(rt2.state.positions) == 1
        conflicts = (rt2.state.recovery_state or {}).get("terminal_conflicts")
        assert conflicts and conflicts[0]["attempt_no"] == 3

        # no repeated entry / financial operation on subsequent cycles
        service2.cycle(at(30.0))
        service2.cycle(at(31.0))
        with db_repo.readonly() as ro:
            positions = ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos.position_ledger "
                "WHERE source_event_key = %s", (key,))
            obs = ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos."
                "execution_observation "
                "WHERE source_event_key = %s AND "
                "source_coverage->>'kind' = 'ENTRY_DECISION'", (key,))
            states = ro.query(
                "SELECT state FROM research_me_entry_quality_prospective_oos."
                "event_state WHERE source_event_key = %s AND variant_id='A'",
                (key,))
        assert positions[0]["n"] == 1, "exactly one position"
        assert obs[0]["n"] == 1, "exactly one entry observation"
        assert states[0]["state"] == "TERMINAL_ENTERED"

        # cleanup between parametrized scenarios (same scratch database)
        with db_repo.transaction():
            db_repo.connect()
            with db_repo._conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM research_me_entry_quality_prospective_oos."
                    "execution_observation")
                cur.execute(
                    "DELETE FROM research_me_entry_quality_prospective_oos."
                    "close_leg_ledger")
                cur.execute(
                    "DELETE FROM research_me_entry_quality_prospective_oos."
                    "position_ledger")
                cur.execute(
                    "DELETE FROM research_me_entry_quality_prospective_oos."
                    "admission_decision")
                cur.execute(
                    "DELETE FROM research_me_entry_quality_prospective_oos."
                    "event_state WHERE left(source_event_key,10) <> "
                    "'__CURSOR__:'")
                cur.execute(
                    "DELETE FROM research_me_entry_quality_prospective_oos."
                    "source_event")


@requires_pg
def test_pg_restart_never_duplicates_entry_observations(db_repo):
    """RC3 on real PostgreSQL — restart cycles add zero economic rows."""
    _activate_pg(db_repo)
    service, _repo, transport = make_service(repo=db_repo, funding_rate=0.0)
    feed_event(transport, "e1")
    service.cycle(at(1.0))
    with db_repo.readonly() as ro:
        n0 = ro.query(
            "SELECT count(*) AS n FROM "
            "research_me_entry_quality_prospective_oos.execution_observation "
            "WHERE source_coverage->>'kind' = 'ENTRY_DECISION'")[0]["n"]
    assert n0 == 1

    for i in range(3):                      # three restarts + idle cycles
        service2, _r2, _t2 = make_service(repo=db_repo, funding_rate=0.0)
        service2.cycle(at(10.0 + i))
        service2.cycle(at(20.0 + i))
    with db_repo.readonly() as ro:
        n1 = ro.query(
            "SELECT count(*) AS n FROM "
            "research_me_entry_quality_prospective_oos.execution_observation "
            "WHERE source_coverage->>'kind' = 'ENTRY_DECISION'")[0]["n"]
        pos = ro.query(
            "SELECT count(*) AS n FROM "
            "research_me_entry_quality_prospective_oos.position_ledger")[0]["n"]
        adm = ro.query(
            "SELECT count(*) AS n FROM "
            "research_me_entry_quality_prospective_oos.admission_decision "
            "WHERE status = 'ENTERED'")[0]["n"]
    assert n1 == 1, "RC3: restarts must not duplicate entry observations"
    assert pos == 1, "exactly one position"
    assert adm == 1, "exactly one ENTERED admission"


@requires_pg
def test_pg_ambiguous_commit_acknowledgement_is_idempotent(db_repo):
    """Phase 05 — the commit LANDS but the acknowledgement raises."""
    _activate_pg(db_repo)
    from app.research.me_entry_quality_prospective_oos_v1.persistence import (
        Repository,
    )

    class AmbiguousCommitRepository(Repository):
        def __init__(self, dsn):
            super().__init__(dsn)
            self._tx_names: list[str] = []
            self.ambiguous_fired = False

        def _execute(self, name, params):
            self._tx_names.append(name)
            return super()._execute(name, params)

        @contextmanager
        def transaction(self):
            self.connect()
            self._tx_depth += 1
            start = len(self._tx_names)
            try:
                yield self
            except BaseException:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    self._conn.rollback()
                raise
            else:
                self._tx_depth -= 1
                if self._tx_depth == 0:
                    names = self._tx_names[start:]
                    self._tx_names = self._tx_names[:start]
                    self._conn.commit()          # the write REALLY lands
                    # insert_position writes through a direct cursor and
                    # bypasses _execute — the admission row marks the
                    # entry transaction either way.
                    if ("insert_admission_decision" in names
                            and not self.ambiguous_fired):
                        self.ambiguous_fired = True
                        raise RuntimeError("AMBIGUOUS_COMMIT_ACK")

    repo = AmbiguousCommitRepository(db_repo._dsn).connect()
    try:
        service, _r, transport = make_service(repo=repo, funding_rate=0.0)
        feed_event(transport, "e1")
        with pytest.raises(RuntimeError, match="AMBIGUOUS_COMMIT_ACK"):
            service.cycle(at(1.0))

        # the entry IS durable (the commit landed) ...
        with repo.readonly() as ro:
            pos = ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos."
                "position_ledger")[0]["n"]
        assert pos == 1

        # ... and the retry adds NOTHING (exactly-once under an ambiguous ack)
        service.cycle(at(2.0))
        service.cycle(at(3.0))
        with repo.readonly() as ro:
            assert ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos."
                "position_ledger")[0]["n"] == 1
            assert ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos."
                "execution_observation WHERE "
                "source_coverage->>'kind' = 'ENTRY_DECISION'")[0]["n"] == 1
            assert ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos."
                "admission_decision WHERE status = 'ENTERED'")[0]["n"] == 1
            assert ro.query(
                "SELECT count(*) AS n FROM "
                "research_me_entry_quality_prospective_oos."
                "event_state WHERE state = 'TERMINAL_ENTERED'")[0]["n"] == 1
    finally:
        repo.close()


# ==========================================================================
# Phase 08 — frozen protocol protection (regression guards)
# ==========================================================================
def test_frozen_fingerprint_and_parameters_are_unchanged():
    assert protocol_fingerprint() == FROZEN_FINGERPRINT, \
        "AC14: the frozen protocol fingerprint must not change"
    by_id = {v.variant_id: v for v in VARIANTS}
    assert tuple(v.variant_id for v in VARIANTS) == ("A", "C", "J", "K")
    assert by_id["A"].control is True
    assert by_id["A"].entry_ttl_minutes == 120
    assert by_id["A"].vwap120_distance_min_pct is None
    assert by_id["C"].vwap120_distance_min_pct == pytest.approx(0.1)
    assert by_id["C"].upper_wick_ratio_min is None
    assert by_id["J"].vwap120_distance_min_pct == pytest.approx(0.1)
    assert by_id["J"].upper_wick_ratio_min == pytest.approx(1.0 / 3.0)
    assert by_id["K"].entry_ttl_minutes == 15
    assert by_id["K"].vwap120_distance_min_pct == pytest.approx(0.1)
    assert CAPACITY_OPEN_POSITIONS == 12
    assert SYMBOL_COOLDOWN_HOURS == 12
    assert SL_MULTIPLIER == pytest.approx(1.10)
    assert TP1_MULTIPLIER == pytest.approx(0.95)
    assert TP2_MULTIPLIER == pytest.approx(0.93)
    assert TP3_MULTIPLIER == pytest.approx(0.90)
    assert MAX_HOLD_MINUTES == 7200          # 5 days
    assert INITIAL_BALANCE == 10000.0
    assert EXIT_ORDER == "STOP_FIRST"
    assert VARIANT_IDS == ("A", "C", "J", "K")
