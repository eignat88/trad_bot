"""Reconciliation tests — the ledger invariants of the OOS experiment.

Every invariant is exercised twice: once on a clean lifecycle (must pass)
and once with a deliberate corruption (must fail).  The signed-funding
semantics of migration 099 are part of the contract: a NEGATIVE
``funding_paid`` (funding RECEIVED) is legitimate and must never be flagged.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import replace
import sys, os

import pytest

sys.path.insert(0, os.getcwd())

from app.research.me_entry_quality_prospective_oos_v1.constants import (
    CAPACITY_OPEN_POSITIONS, INITIAL_BALANCE, MAX_HOLD_MINUTES, VARIANT_IDS,
)
from app.research.me_entry_quality_prospective_oos_v1.persistence import (
    SQL_STATEMENTS, Repository,
)
from app.research.me_entry_quality_prospective_oos_v1.reconciliation import (
    reconcile, reconcile_state, reconciliation_report,
)
from app.research.me_entry_quality_prospective_oos_v1.runtime import (
    STATUS_CLOSED, STATUS_OPEN,
)
from app.research.me_entry_quality_prospective_oos_v1.testing import (
    BASE, at, build_runtime, flat_1m_rows, make_event,
)
from tests.me_pqo_v1_fixtures import (
    PG_AVAILABLE, PG_SKIP_REASON, requires_pg, scratch_database,
)


def _close_by_stop(rt, pos, minutes: float):
    leg = rt.evaluate_exits(pos, at(minutes), 120.0)   # quote above the stop
    assert leg is not None and pos.status == STATUS_CLOSED
    return pos


def _clean_closed_state(*, funding_rate: float = 0.02,
                        variant: str = "A"):
    """One fully closed position with a clean ledger identity.

    The close happens after the first 8h funding boundary, so funding is
    actually settled (negative for the SHORT with a positive rate).
    """
    rt, _, _ = build_runtime(variant, as_of_minutes=20000,
                            funding_rate=funding_rate)
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="rec1")
    rec = rt.admit(ev, at(0.1))
    assert rec.status == "ENTERED"
    pos = rt.state.positions[0]
    _close_by_stop(rt, pos, 500.0)
    return rt, pos


def _clean_open_state():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.0)
    ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="open1")
    assert rt.admit(ev, at(0.1)).status == "ENTERED"
    return rt, rt.state.positions[0]


# ==========================================================================
# clean states satisfy every invariant
# ==========================================================================
def test_clean_lifecycle_satisfies_every_invariant():
    rt, pos = _clean_closed_state()
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    assert report["ok"] is True
    for name, inv in report["invariants"].items():
        assert inv["ok"] is True, (name, inv)
    assert report["variant_id"] == "A"
    assert report["positions"] == 1 and report["closed"] == 1
    assert set(report["invariants"]) == {
        "balance_reconstruction", "no_double_charged_fees_or_funding",
        "exactly_once_per_source_event", "capacity_never_exceeded",
        "cooldown_never_violated", "legs_sum_to_position_size",
        "open_positions_match_ledger",
    }


def test_signed_negative_funding_is_never_flagged():
    """099: funding RECEIVED (negative funding_paid) is legitimate."""
    rt, pos = _clean_closed_state(funding_rate=0.02)
    assert pos.funding_paid < 0.0
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    no_double = report["invariants"]["no_double_charged_fees_or_funding"]
    assert no_double["ok"] is True
    assert no_double["funding_periods_out_of_timeline"] == []
    assert report["invariants"]["balance_reconstruction"]["ok"] is True


def test_clean_open_position_satisfies_every_invariant():
    rt, pos = _clean_open_state()
    report = reconcile_state("A", rt.state, now=at(10.0))
    assert report["ok"] is True
    assert report["open"] == 1 and report["closed"] == 0


# ==========================================================================
# balance_reconstruction
# ==========================================================================
def test_balance_reconstruction_detects_a_tampered_balance():
    rt, _ = _clean_closed_state()
    rt.state.balance += 1.0
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["balance_reconstruction"]
    assert inv["ok"] is False
    assert report["ok"] is False
    assert abs(inv["delta"]) > 0.5


def test_balance_reconstruction_detects_a_tampered_net_pnl():
    rt, pos = _clean_closed_state()
    pos.net_pnl = (pos.net_pnl or 0.0) + 2.0
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    assert report["invariants"]["balance_reconstruction"]["ok"] is False


# ==========================================================================
# no_double_charged_fees_or_funding
# ==========================================================================
def test_no_double_charge_detects_a_duplicate_leg():
    rt, pos = _clean_closed_state()
    pos.legs.append(pos.legs[0])                # same leg_seq twice
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["no_double_charged_fees_or_funding"]
    assert inv["ok"] is False
    assert inv["duplicate_leg_seq"] == [pos.position_key]


def test_no_double_charge_detects_funding_beyond_the_timeline():
    rt, pos = _clean_closed_state()
    pos.funding_periods_charged += 1            # one period too many
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["no_double_charged_fees_or_funding"]
    assert inv["ok"] is False
    assert inv["funding_periods_out_of_timeline"] == [pos.position_key]


def test_no_double_charge_detects_a_negative_period_counter():
    rt, pos = _clean_closed_state()
    pos.funding_periods_charged = -1
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["no_double_charged_fees_or_funding"]
    assert inv["ok"] is False


def test_no_double_charge_detects_a_mis_allocated_entry_cost():
    rt, pos = _clean_closed_state()
    pos.legs[0] = replace(pos.legs[0],
                          entry_cost_share=pos.legs[0].entry_cost_share + 1.0)
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["no_double_charged_fees_or_funding"]
    assert inv["ok"] is False
    assert inv["entry_cost_allocation_mismatch"] == [pos.position_key]


# ==========================================================================
# exactly_once_per_source_event
# ==========================================================================
def test_exactly_once_detects_two_positions_for_one_source_event():
    rt, pos = _clean_closed_state()
    rt.state.positions.append(
        replace(pos, position_key=pos.position_key + ":dup"))
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["exactly_once_per_source_event"]
    assert inv["ok"] is False
    assert inv["duplicate_source_event_keys"] == [pos.source_event_key]


# ==========================================================================
# capacity_never_exceeded
# ==========================================================================
def test_capacity_never_exceeded_detects_a_thirteenth_concurrent_open():
    symbols = [f"S{i:02d}USDT" for i in range(CAPACITY_OPEN_POSITIONS + 1)]
    candles = {s: flat_1m_rows(BASE - dt.timedelta(minutes=240), 2400)
               for s in symbols}
    rt, _, _ = build_runtime("A", candles=candles, as_of_minutes=20000,
                             max_open=20)      # runtime allows the corruption
    for i, symbol in enumerate(symbols):
        ev = make_event(symbol, signal_minutes=0.0, event_key=f"cap{i}")
        assert rt.admit(ev, at(0.1)).status == "ENTERED", symbol
    report = reconcile_state("A", rt.state, now=at(1.0))
    inv = report["invariants"]["capacity_never_exceeded"]
    assert inv["peak_concurrent_open"] == CAPACITY_OPEN_POSITIONS + 1
    assert inv["ok"] is False
    assert report["ok"] is False


# ==========================================================================
# cooldown_never_violated
# ==========================================================================
def test_cooldown_detects_two_entries_within_the_cooldown_window():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.0)
    rt.cooldown_hours = 0.0                    # runtime allows the corruption
    ev1 = make_event("BTCUSDT", signal_minutes=0.0, event_key="cd1")
    assert rt.admit(ev1, at(0.1)).status == "ENTERED"
    _close_by_stop(rt, rt.state.positions[0], 5.0)
    ev2 = make_event("BTCUSDT", signal_minutes=10.0, event_key="cd2")
    assert rt.admit(ev2, at(10.1)).status == "ENTERED"
    report = reconcile_state("A", rt.state, now=at(20.0))
    inv = report["invariants"]["cooldown_never_violated"]
    assert inv["ok"] is False
    assert inv["violations"][0]["reason"] == "SYMBOL_COOLDOWN_12H"


def test_cooldown_detects_a_second_entry_while_the_first_is_still_open():
    rt, pos = _clean_open_state()
    rt.state.positions.append(replace(
        pos, position_key=pos.position_key + ":dup",
        source_event_key=pos.source_event_key + ":dup",
        entered_at=pos.entered_at + dt.timedelta(minutes=1)))
    report = reconcile_state("A", rt.state, now=at(10.0))
    inv = report["invariants"]["cooldown_never_violated"]
    assert inv["ok"] is False
    assert inv["violations"][0]["reason"] == "SYMBOL_ALREADY_OPEN"


def test_cooldown_accepts_a_later_entry_after_the_window():
    rt, _, _ = build_runtime("A", as_of_minutes=20000, funding_rate=0.0)
    rt.cooldown_hours = 0.0
    ev1 = make_event("BTCUSDT", signal_minutes=0.0, event_key="ok1")
    rt.admit(ev1, at(0.1))
    _close_by_stop(rt, rt.state.positions[0], 5.0)
    ev2 = make_event("BTCUSDT", signal_minutes=800.0, event_key="ok2")
    assert rt.admit(ev2, at(800.1)).status == "ENTERED"   # > 12h later
    report = reconcile_state("A", rt.state, now=at(900.0))
    assert report["invariants"]["cooldown_never_violated"]["ok"] is True


# ==========================================================================
# legs_sum_to_position_size / open_positions_match_ledger
# ==========================================================================
def test_legs_sum_detects_a_closed_position_with_a_missing_leg():
    rt, pos = _clean_closed_state()
    pos.legs.pop()
    report = reconcile_state("A", rt.state, now=at(MAX_HOLD_MINUTES + 1.0))
    inv = report["invariants"]["legs_sum_to_position_size"]
    assert inv["ok"] is False
    assert inv["offenders"][0]["position_key"] == pos.position_key


def test_legs_sum_detects_a_stale_remaining_size():
    rt, pos = _clean_open_state()
    pos.remaining_size = 0.0                   # legs say otherwise
    report = reconcile_state("A", rt.state, now=at(10.0))
    assert report["invariants"]["legs_sum_to_position_size"]["ok"] is False


def test_open_positions_detects_an_inconsistent_symbol_index():
    rt, _ = _clean_open_state()
    rt.state.open_by_symbol["GHOSTUSDT"] = "A:ghost"
    report = reconcile_state("A", rt.state, now=at(10.0))
    inv = report["invariants"]["open_positions_match_ledger"]
    assert inv["ok"] is False
    assert inv["open_by_symbol_consistent"] is False


# ==========================================================================
# the repository (DB) path
# ==========================================================================
@requires_pg
def test_reconcile_over_the_repository_and_its_corruption_detection():
    with scratch_database() as dsn:
        repo = Repository(dsn).connect()
        try:
            rt, _, _ = build_runtime("A", as_of_minutes=20000,
                                     funding_rate=0.02)
            ev = make_event("BTCUSDT", signal_minutes=0.0, event_key="dbrec")
            rec = rt.admit(ev, at(0.1))
            pos = rt.state.positions[0]
            _close_by_stop(rt, pos, 500.0)
            with repo.transaction():
                repo.upsert_source_event(ev)
                repo.insert_admission_decision(rec)
                repo.insert_position(pos)
                for leg in pos.legs:
                    repo.insert_close_leg(pos.position_key, leg)
                repo.update_position(pos)
                repo.upsert_virtual_balance("A", rt.state.balance, at(10.0))
                repo.upsert_event_state(
                    "A", ev.source_event_key,
                    "TERMINAL_ENTERED", 1)

            report = reconcile("A", repo, now=at(MAX_HOLD_MINUTES + 1.0))
            assert report["source"] == "repository"
            assert report["ok"] is True, report["invariants"]

            # deliberate DB corruption: a wrong virtual balance
            with repo.transaction():
                repo.upsert_virtual_balance("A", 12345.0, at(10.0))
            bad = reconcile("A", repo, now=at(MAX_HOLD_MINUTES + 1.0))
            assert bad["ok"] is False
            assert bad["invariants"]["balance_reconstruction"]["ok"] is False
        finally:
            repo.close()


@requires_pg
def test_reconciliation_report_covers_all_four_variants():
    with scratch_database() as dsn:
        repo = Repository(dsn).connect()
        try:
            report = reconciliation_report(repo=repo, now=at(1.0))
            assert set(report["variants"]) == set(VARIANT_IDS)
            assert report["ok"] is True
            for vid in VARIANT_IDS:
                assert report["variants"][vid]["ok"] is True
        finally:
            repo.close()
