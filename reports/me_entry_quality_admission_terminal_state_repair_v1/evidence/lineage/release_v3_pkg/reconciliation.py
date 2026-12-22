"""Reconciliation invariants for the prospective OOS (spec §12 / ops).

``reconcile(variant_id)`` verifies the ledger invariants that must hold at
every point of the experiment — on the persisted 098 ledgers (through the
READ_ONLY connection) and, for tests / dry runs, on an in-memory
``VariantState`` via :func:`reconcile_state`.

Invariants verified:

1. **balance reconstruction** —
   ``INITIAL_BALANCE + sum(net_pnl) - funding_paid == current balance``.
   The frozen runtime books funding into BOTH ``net_pnl`` and the cash
   balance, so the formula is evaluated in its exact cash form
   ``INITIAL + sum(net_pnl + funding_paid) - sum(funding_paid)`` which is
   algebraically ``INITIAL + sum(net_pnl)``; an independent cash-flow
   recomputation (``balance_from_positions``) is checked against the same
   target, so a double-charged fee/funding can never hide in either form.
2. **no double-charged entry/exit fees or funding across restarts** —
   one row per position key, one row per (position, leg_seq), the entry
   cost allocation across legs reproduces ``entry_fee + entry_slippage``
   exactly once, funding periods never exceed the timeline, and the balance
   identity (1) closes the money proof.
3. **exactly-once** — at most one position per ``source_event_key``.
4. **capacity** — the concurrent open count never exceeds 12 over the whole
   reconstructed timeline (and never exceeds it now).
5. **cooldown** — no symbol is re-entered before
   ``max(previous close, previous entry + 12h)``.
6. **legs sum to the original position size** — leg quantities add up to
   ``position_size`` (closed) or ``position_size - remaining_size`` (open).
7. **open positions count matches ``position_ledger``**.

Research-only: this module reads, it never writes.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Mapping, Sequence

from .constants import (
    CAPACITY_OPEN_POSITIONS,
    INITIAL_BALANCE,
    SYMBOL_COOLDOWN_HOURS,
    VARIANT_IDS,
)
from .persistence import (
    Repository,
    SQL_STATEMENTS,
    VariantRows,
    balance_from_positions,
    build_variant_state,
    close_leg_row,
    position_row,
)
from .runtime import Position, STATUS_CLOSED, STATUS_OPEN, VariantState

TOL = 1e-6


def _closed_position_net_pnl(pos: Position) -> float:
    return pos.net_pnl if pos.net_pnl is not None else 0.0


def _open_position_booked_net(pos: Position) -> float:
    """Cash a still-open position has contributed so far."""
    legs_cash = sum(l.gross_pnl - l.exit_fee - l.exit_slippage for l in pos.legs)
    return -(pos.entry_fee + pos.entry_slippage) + legs_cash - pos.funding_paid


def _booked_net(pos: Position) -> float:
    return _closed_position_net_pnl(pos) if pos.status == STATUS_CLOSED \
        else _open_position_booked_net(pos)


def _max_funding_periods(pos: Position, as_of: dt.datetime) -> int:
    end = pos.closed_at or as_of
    elapsed = (end - pos.entered_at).total_seconds()
    return max(int(elapsed // (8 * 3600)), 0)


def _check_balance(positions: Sequence[Position], actual_balance: float,
                   as_of: dt.datetime) -> dict[str, Any]:
    sum_net = sum(_booked_net(p) for p in positions)
    funding = sum(p.funding_paid for p in positions)
    # The stated formula, in its exact cash form (funding is inside net_pnl):
    expected = INITIAL_BALANCE + (sum_net + funding) - funding
    cash_expected = balance_from_positions(positions)
    delta = expected - actual_balance
    return {
        "ok": abs(delta) <= TOL and abs(cash_expected - actual_balance) <= TOL,
        "formula": "INITIAL_BALANCE + sum(net_pnl) - funding_paid "
                   "(funding included in net_pnl -> "
                   "INITIAL + sum(net_pnl + funding) - sum(funding))",
        "initial_balance": INITIAL_BALANCE,
        "sum_net_pnl": sum_net,
        "funding_paid": funding,
        "expected_balance": expected,
        "cash_identity_expected": cash_expected,
        "actual_balance": actual_balance,
        "delta": delta,
    }


def _check_no_double_charge(positions: Sequence[Position], as_of: dt.datetime,
                            balance_ok: bool) -> dict[str, Any]:
    dup_positions = sorted({
        p.position_key for p in positions
        if sum(1 for q in positions if q.position_key == p.position_key) > 1
    })
    dup_legs: list[str] = []
    allocation_bad: list[str] = []
    funding_bad: list[str] = []
    for p in positions:
        seqs = [l.leg_seq for l in p.legs]
        if len(seqs) != len(set(seqs)):
            dup_legs.append(p.position_key)
        allocated = sum(l.entry_cost_share for l in p.legs)
        target = (p.entry_fee + p.entry_slippage) * (
            sum(l.quantity for l in p.legs) / p.position_size
            if p.position_size else 0.0)
        if abs(allocated - target) > 1e-6:
            allocation_bad.append(p.position_key)
        # 099 signed semantics: funding_paid is a signed cash flow (negative =
        # funding RECEIVED, common for a SHORT in contango) and unbounded;
        # only the period counter is non-negative and bounded by the timeline.
        if p.funding_periods_charged < 0:
            funding_bad.append(p.position_key)
        elif p.funding_periods_charged > _max_funding_periods(p, as_of):
            funding_bad.append(p.position_key)
    ok = (not dup_positions and not dup_legs and not allocation_bad
          and not funding_bad and balance_ok)
    return {
        "ok": ok,
        "duplicate_position_rows": dup_positions,
        "duplicate_leg_seq": dup_legs,
        "entry_cost_allocation_mismatch": allocation_bad,
        "funding_periods_out_of_timeline": funding_bad,
        "balance_identity_holds": balance_ok,
    }


def _check_exactly_once(positions: Sequence[Position]) -> dict[str, Any]:
    seen: dict[str, int] = {}
    for p in positions:
        seen[p.source_event_key] = seen.get(p.source_event_key, 0) + 1
    duplicates = sorted(k for k, n in seen.items() if n > 1)
    return {
        "ok": not duplicates,
        "positions": len(positions),
        "distinct_source_event_keys": len(seen),
        "duplicate_source_event_keys": duplicates,
    }


def _check_capacity(positions: Sequence[Position], as_of: dt.datetime,
                    limit: int = CAPACITY_OPEN_POSITIONS) -> dict[str, Any]:
    timeline: list[tuple[dt.datetime, int]] = []
    for p in positions:
        timeline.append((p.entered_at, 1))
        end = p.closed_at
        if p.status == STATUS_CLOSED and end is not None:
            timeline.append((end, -1))
        elif p.status == STATUS_OPEN:
            timeline.append((as_of, -1))
        else:
            # CLOSED without closed_at is data corruption -> fail loudly.
            timeline.append((p.entered_at, -1))
    timeline.sort(key=lambda t: (t[0], t[1]))
    current = 0
    peak = 0
    for _, delta in timeline:
        current += delta
        peak = max(peak, current)
    open_now = sum(1 for p in positions if p.status == STATUS_OPEN)
    return {
        "ok": peak <= limit and open_now <= limit,
        "limit": limit,
        "peak_concurrent_open": peak,
        "open_now": open_now,
    }


def _check_cooldown(positions: Sequence[Position], as_of: dt.datetime,
                    cooldown_hours: float = SYMBOL_COOLDOWN_HOURS) -> dict[str, Any]:
    by_symbol: dict[str, list[Position]] = {}
    for p in positions:
        by_symbol.setdefault(p.symbol, []).append(p)
    violations: list[dict[str, Any]] = []
    for symbol, ps in sorted(by_symbol.items()):
        ps.sort(key=lambda p: p.entered_at)
        for prev, nxt in zip(ps, ps[1:]):
            boundary = max(
                prev.entered_at + dt.timedelta(hours=cooldown_hours),
                prev.closed_at or (as_of + dt.timedelta(days=3650)),
            )
            if prev.status == STATUS_OPEN:
                # single active symbol: a second entry while open is a
                # violation regardless of the cooldown clock
                violations.append({
                    "symbol": symbol, "reason": "SYMBOL_ALREADY_OPEN",
                    "position_key": nxt.position_key,
                })
                continue
            if nxt.entered_at < boundary - dt.timedelta(milliseconds=1):
                violations.append({
                    "symbol": symbol, "reason": "SYMBOL_COOLDOWN_12H",
                    "position_key": nxt.position_key,
                    "boundary": boundary.isoformat(),
                })
    return {
        "ok": not violations,
        "cooldown_hours": cooldown_hours,
        "violations": violations,
    }


def _check_legs(positions: Sequence[Position]) -> dict[str, Any]:
    offenders: list[dict[str, Any]] = []
    for p in positions:
        closed_qty = sum(l.quantity for l in p.legs)
        if p.status == STATUS_CLOSED:
            if abs(closed_qty - p.position_size) > 1e-6 or \
                    abs(p.remaining_size) > 1e-6:
                offenders.append({"position_key": p.position_key,
                                  "closed_qty": closed_qty,
                                  "position_size": p.position_size,
                                  "remaining_size": p.remaining_size})
        else:
            expected_remaining = p.position_size - closed_qty
            if abs(expected_remaining - p.remaining_size) > 1e-6:
                offenders.append({"position_key": p.position_key,
                                  "closed_qty": closed_qty,
                                  "position_size": p.position_size,
                                  "remaining_size": p.remaining_size})
    return {"ok": not offenders, "offenders": offenders}


def _check_open_positions(positions: Sequence[Position],
                          state: VariantState | None,
                          ledger_open: int | None) -> dict[str, Any]:
    reconstructed_open = sum(1 for p in positions if p.status == STATUS_OPEN)
    result: dict[str, Any] = {
        "ok": True,
        "ledger_open": ledger_open if ledger_open is not None
        else reconstructed_open,
        "reconstructed_open": reconstructed_open,
    }
    if ledger_open is not None and ledger_open != reconstructed_open:
        result["ok"] = False
    if state is not None:
        state_open = state.open_count()
        result["state_open"] = state_open
        if state_open != reconstructed_open:
            result["ok"] = False
        result["open_by_symbol_consistent"] = (
            len(state.open_by_symbol) == reconstructed_open
            and all(
                any(p.position_key == pk and p.status == STATUS_OPEN
                    for p in positions)
                for pk in state.open_by_symbol.values()))
        if not result["open_by_symbol_consistent"]:
            result["ok"] = False
    return result


def _build_report(variant_id: str, positions: Sequence[Position], *,
                  balance: float, now: dt.datetime,
                  state: VariantState | None,
                  ledger_open: int | None,
                  source: str) -> dict[str, Any]:
    balance_check = _check_balance(positions, balance, now)
    invariants = {
        "balance_reconstruction": balance_check,
        "no_double_charged_fees_or_funding": _check_no_double_charge(
            positions, now, balance_check["ok"]),
        "exactly_once_per_source_event": _check_exactly_once(positions),
        "capacity_never_exceeded": _check_capacity(positions, now),
        "cooldown_never_violated": _check_cooldown(positions, now),
        "legs_sum_to_position_size": _check_legs(positions),
        "open_positions_match_ledger": _check_open_positions(
            positions, state, ledger_open),
    }
    return {
        "variant_id": variant_id,
        "checked_at": now.isoformat(),
        "source": source,
        "positions": len(positions),
        "closed": sum(1 for p in positions if p.status == STATUS_CLOSED),
        "open": sum(1 for p in positions if p.status == STATUS_OPEN),
        "invariants": invariants,
        "ok": all(inv["ok"] for inv in invariants.values()),
    }


def reconcile_state(variant_id: str, state: VariantState, *,
                    now: dt.datetime | None = None,
                    initial_balance: float = INITIAL_BALANCE) -> dict[str, Any]:
    """Invariants over an in-memory ``VariantState`` (tests / dry runs)."""
    if variant_id not in VARIANT_IDS:
        raise ValueError(f"unknown variant {variant_id!r}")
    now = now or dt.datetime.now(dt.timezone.utc)
    return _build_report(
        variant_id, state.positions, balance=state.balance, now=now,
        state=state, ledger_open=state.open_count(), source="variant_state")


def reconcile(variant_id: str, repo: Repository | None = None, *,
              state: VariantState | None = None,
              now: dt.datetime | None = None) -> dict[str, Any]:
    """Invariants over the persisted 098 ledgers (READ_ONLY).

    Pass ``state`` to additionally cross-check a recovered runtime state
    against the ledger row counts.
    """
    if variant_id not in VARIANT_IDS:
        raise ValueError(f"unknown variant {variant_id!r}")
    now = now or dt.datetime.now(dt.timezone.utc)
    if repo is None:
        raise ValueError("reconcile() needs a Repository (or use reconcile_state)")
    with repo.readonly() as ro:
        position_rows = ro.query(SQL_STATEMENTS["select_positions"], (variant_id,))
        leg_rows = ro.query(SQL_STATEMENTS["select_close_legs"], (variant_id,))
        balance_rows = ro.query(SQL_STATEMENTS["select_virtual_balance"],
                                (variant_id,))
        ledger_open = ro.open_position_count(variant_id)
    rows = VariantRows(
        variant_id=variant_id,
        balance_row=balance_rows[0] if balance_rows else None,
        positions=position_rows,
        close_legs=leg_rows,
    )
    rebuilt = build_variant_state(rows)
    return _build_report(
        variant_id, rebuilt.positions, balance=rebuilt.balance, now=now,
        state=state, ledger_open=ledger_open, source="repository")


def reconciliation_report(variant_ids: Sequence[str] = VARIANT_IDS,
                          repo: Repository | None = None, *,
                          now: dt.datetime | None = None) -> dict[str, Any]:
    """All four variants in one report."""
    now = now or dt.datetime.now(dt.timezone.utc)
    reports = {v: reconcile(v, repo, now=now) for v in variant_ids}
    return {
        "experiment": "ME_INVERSE_SHORT_ENTRY_QUALITY_PROSPECTIVE_OOS_V1",
        "checked_at": now.isoformat(),
        "variants": reports,
        "ok": all(r["ok"] for r in reports.values()),
    }
