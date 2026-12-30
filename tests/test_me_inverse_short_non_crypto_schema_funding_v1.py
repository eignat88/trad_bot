"""Issue #373 — funding engine + financial accounting + schema policy tests.

PAPER / RESEARCH only.  Covers the mandatory properties of
``phase05_1_remediation/05_funding_identity_resolution.md`` §2-§3 and the
cost semantics of ``10_evaluation_criteria.md`` §4/§5.3 for the
``me_inverse_short_non_crypto_prospective_oos_v1`` contour.

PostgreSQL-backed tests are OPT-IN: they are decorated to skip unless the
``TEST_PG_DSN`` environment variable points at an ISOLATED LOCAL test
database (never production).  Without it the whole file runs pure/unit.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import accounting
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.funding import (
    ALREADY_POSTED,
    POSTED,
    DuplicateObligationError,
    FutureRateError,
    FundingEngine,
    FundingObligation,
    OBLIGATION_STATUS_PENDING,
    OBLIGATION_STATUS_SETTLED,
    OBLIGATION_STATUS_UNRESOLVED,
    RateObservation,
    RateReuseError,
    UnresolvedFundingError,
    compute_signed_amount,
    plan_funding_schedule,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.funding import (
    ACCOUNTING_MODEL_VERSION,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
    InMemoryResearchStore,
    StoreIntegrityError,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = REPO_ROOT / "sql" / "migrations"
MIGRATION_104 = MIGRATIONS_DIR / "104_me_inverse_short_non_crypto_prospective_oos_v1.sql"

MS = 60_000
HOUR_MS = 3_600_000
OPENED_AT_MS = 1_700_000_000_000
NOW_MS = OPENED_AT_MS + 4 * HOUR_MS  # fixed "now" — no wall-clock in unit tests

TEST_PG_DSN = os.environ.get("TEST_PG_DSN")

PG_REASON = "TEST_PG_DSN not set - PostgreSQL-backed test skipped (isolated test DB only)"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


class StaticRateProvider:
    """Test provider: a fixed observation per (instrument, funding period)."""

    def __init__(self, observations=None):
        self._observations = dict(observations or {})
        self.calls = []

    def get_rate(self, instrument_id, funding_timestamp_ms):
        self.calls.append((instrument_id, funding_timestamp_ms))
        return self._observations.get((instrument_id, funding_timestamp_ms))


def _observation(funding_timestamp_ms: int, rate: float = 0.0001, *, observed_at_ms=None,
                 source: str = "TEST_RATE_SOURCE") -> RateObservation:
    return RateObservation(
        rate=rate,
        observed_at_ms=observed_at_ms if observed_at_ms is not None else funding_timestamp_ms - 1000,
        source=source,
        funding_timestamp_ms=funding_timestamp_ms,
    )


def _seed_store(variant: str = "A", entry_notional: float = 1000.0) -> InMemoryResearchStore:
    store = InMemoryResearchStore()
    store.save_position(
        position_key="pk1",
        variant_id=variant,
        source_event_key="se1",
        symbol="TESTSYM",
        instrument_id="TESTSYM",
        entered_at=OPENED_AT_MS,
        deadline_at=OPENED_AT_MS + 4 * HOUR_MS,
        status="OPEN",
        entry_market_price=100.0,
        entry_price=100.0,
        position_size=10.0,
        remaining_size=10.0,
        entry_notional=entry_notional,
        risk_usdt=100.0,
        balance_before=10_000.0,
        entry_fee=0.55,
        entry_slippage=0.5,
        entry_price_source="OBSERVED",
    )
    store.upsert_balance(variant, 10_000.0)
    return store


def _engine(provider, store) -> FundingEngine:
    return FundingEngine(provider, store, now_ms=lambda: NOW_MS)


def _closed_fills() -> accounting.TradeFills:
    return accounting.TradeFills(
        entry_fill=100.0,
        exit_fill=90.0,
        qty=10.0,
        entry_fee=0.55,
        exit_fee=0.495,
        slippage_usd=1.0,
        funding_signed=0.25,
    )


def _open_fills() -> accounting.TradeFills:
    return accounting.TradeFills(
        entry_fill=50.0,
        exit_fill=None,
        qty=4.0,
        entry_fee=0.275,
        exit_fee=None,
        slippage_usd=0.5,
        funding_signed=-0.1,
    )


# ---------------------------------------------------------------------------
# schedule + signed amount
# ---------------------------------------------------------------------------


def test_plan_funding_schedule_is_per_instrument_not_universal():
    """Per-instrument intervals 60/240/480 — never one universal 8h grid."""
    horizon = OPENED_AT_MS + 24 * HOUR_MS
    equity = plan_funding_schedule(OPENED_AT_MS, horizon, "EQUITY")
    etf = plan_funding_schedule(OPENED_AT_MS, horizon, "ETF")
    commodity = plan_funding_schedule(OPENED_AT_MS, horizon, "COMMODITY")
    crypto_proxy = plan_funding_schedule(OPENED_AT_MS, horizon, "CRYPTO_PROXY")

    assert len(equity) == 24  # 60-minute grid
    assert len(etf) == 24
    assert len(commodity) == 6  # 240-minute grid
    assert len(crypto_proxy) == 3  # 480-minute grid

    # each grid is anchored at entry with its OWN interval
    assert equity == [OPENED_AT_MS + k * 60 * MS for k in range(1, 25)]
    assert commodity == [OPENED_AT_MS + k * 240 * MS for k in range(1, 7)]
    assert crypto_proxy == [OPENED_AT_MS + k * 480 * MS for k in range(1, 4)]
    # a universal 8h grid would collapse these three — it does not
    assert equity != commodity != crypto_proxy


def test_plan_funding_schedule_rejects_unknown_class_and_bad_bounds():
    with pytest.raises(ValueError):
        plan_funding_schedule(OPENED_AT_MS, None, "UNKNOWN")
    with pytest.raises(ValueError):
        plan_funding_schedule(OPENED_AT_MS, None, "CRYPTO")
    with pytest.raises(ValueError):
        plan_funding_schedule(OPENED_AT_MS, OPENED_AT_MS - 1, "EQUITY")
    with pytest.raises(ValueError):
        plan_funding_schedule(-1, None, "EQUITY")


def test_plan_funding_schedule_window_boundaries():
    # closed exactly on a grid point -> that period is included
    exactly = plan_funding_schedule(OPENED_AT_MS, OPENED_AT_MS + 2 * 60 * MS, "EQUITY")
    assert exactly == [OPENED_AT_MS + 60 * MS, OPENED_AT_MS + 2 * 60 * MS]
    # closed between grid points -> stops at the last period at-or-before close
    between = plan_funding_schedule(OPENED_AT_MS, OPENED_AT_MS + 2 * 60 * MS - 1, "EQUITY")
    assert between == [OPENED_AT_MS + 60 * MS]


def test_compute_signed_amount_short_received_positive():
    assert compute_signed_amount(0.0001, 10_000.0) == pytest.approx(1.0)  # RECEIVED
    assert compute_signed_amount(-0.0001, 10_000.0) == pytest.approx(-1.0)  # paid
    # LONG flips the sign of the same basis
    assert compute_signed_amount(0.0001, 10_000.0, "LONG") == pytest.approx(-1.0)
    with pytest.raises(ValueError):
        compute_signed_amount(0.0001, 10_000.0, "SIDEWAYS")
    with pytest.raises(ValueError):
        compute_signed_amount(float("nan"), 10_000.0)


# ---------------------------------------------------------------------------
# obligation business key + posting semantics
# ---------------------------------------------------------------------------


def test_obligation_business_key_uniqueness_duplicate_insert_rejected():
    store = _seed_store()
    obligation = FundingObligation(
        position_key="pk1",
        instrument_id="TESTSYM",
        funding_timestamp=OPENED_AT_MS + 60 * MS,
        rate=0.0001,
        rate_observed_at=OPENED_AT_MS + 60 * MS - 1000,
        rate_source="TEST_RATE_SOURCE",
        processed_at=NOW_MS,
        amount=0.1,
        notional_basis=1000.0,
        status=OBLIGATION_STATUS_PENDING,
    )
    assert store.save_obligation(obligation) == "SAVED"
    with pytest.raises(DuplicateObligationError):
        store.save_obligation(obligation)  # SAME business key -> rejected
    with pytest.raises(DuplicateObligationError):
        store.save_obligation(
            FundingObligation(
                position_key="pk1",
                instrument_id="TESTSYM",
                funding_timestamp=OPENED_AT_MS + 60 * MS,  # same period, different payload
                rate=0.0002,
                rate_observed_at=OPENED_AT_MS + 60 * MS - 1000,
                rate_source="TEST_RATE_SOURCE",
                processed_at=NOW_MS,
                amount=0.2,
                notional_basis=1000.0,
                status=OBLIGATION_STATUS_PENDING,
            )
        )
    # a DIFFERENT period of the same position is a different obligation
    other = FundingObligation(
        position_key="pk1",
        instrument_id="TESTSYM",
        funding_timestamp=OPENED_AT_MS + 120 * MS,
        rate=0.0001,
        rate_observed_at=OPENED_AT_MS + 120 * MS - 1000,
        rate_source="TEST_RATE_SOURCE",
        processed_at=NOW_MS,
        amount=0.1,
        notional_basis=1000.0,
        status=OBLIGATION_STATUS_PENDING,
    )
    assert store.save_obligation(other) == "SAVED"


def test_one_primary_posting_per_obligation():
    store = _seed_store()
    obligation = FundingObligation(
        position_key="pk1",
        instrument_id="TESTSYM",
        funding_timestamp=OPENED_AT_MS + 60 * MS,
        rate=0.001,
        rate_observed_at=OPENED_AT_MS + 60 * MS - 1000,
        rate_source="TEST_RATE_SOURCE",
        processed_at=NOW_MS,
        amount=1.0,
        notional_basis=1000.0,
        status=OBLIGATION_STATUS_PENDING,
    )
    store.save_obligation(obligation)

    engine = _engine(StaticRateProvider(), store)
    assert engine.settle(obligation) == POSTED
    # a second primary posting is impossible: no side effect at all
    assert engine.settle(obligation) == ALREADY_POSTED

    assert len(store.settlements) == 1  # exactly ONE primary posting
    engine_rows = [a for a in store.audit_rows if a["source"] == "ENGINE"]
    assert len(engine_rows) == 1  # one audit row in the ONE posting transaction
    assert store.balances["A"] == pytest.approx(10_000.0 + 1.0)  # delta applied ONCE
    assert store.get_obligation("pk1", OPENED_AT_MS + 60 * MS).status == OBLIGATION_STATUS_SETTLED


def test_idempotent_settle_after_restart_no_double_charge():
    store = _seed_store()
    ts = [OPENED_AT_MS + k * 60 * MS for k in range(1, 5)]  # 4h @ EQUITY = 4 periods
    provider = StaticRateProvider(
        {("TESTSYM", ts[0]): _observation(ts[0]), ("TESTSYM", ts[1]): _observation(ts[1])}
    )
    engine = _engine(provider, store)
    obligations = engine.plan_obligations(
        position_key="pk1",
        instrument_id="TESTSYM",
        opened_at_ms=OPENED_AT_MS,
        closed_at_ms=NOW_MS,
        instrument_class="EQUITY",
        entry_notional=1000.0,
    )
    assert len(obligations) == 4
    pending = [o for o in obligations if o.status == OBLIGATION_STATUS_PENDING]
    assert len(pending) == 2  # 2 known rates, 2 UNRESOLVED (never zero-filled)
    for obligation in pending:
        assert engine.settle(obligation) == POSTED
    balance_after_first_run = store.balances["A"]
    assert balance_after_first_run == pytest.approx(10_000.0 + 2 * 0.1)  # rate 0.0001 x 1000

    # ---- restart: a fresh engine over the SAME store ----
    restarted = _engine(provider, store)
    replanned = restarted.plan_obligations(
        position_key="pk1",
        instrument_id="TESTSYM",
        opened_at_ms=OPENED_AT_MS,
        closed_at_ms=NOW_MS,
        instrument_class="EQUITY",
        entry_notional=1000.0,
    )
    assert [o.obligation_key for o in replanned] == [o.obligation_key for o in obligations]
    for obligation in replanned:
        if obligation.status == OBLIGATION_STATUS_UNRESOLVED:
            # unresolved obligations are NEVER settled — and never zero-filled
            with pytest.raises(UnresolvedFundingError):
                restarted.settle(obligation)
            continue
        assert restarted.settle(obligation) == ALREADY_POSTED

    assert store.balances["A"] == pytest.approx(balance_after_first_run)  # no re-charge
    assert len(store.settlements) == sum(
        1 for o in obligations if o.status == OBLIGATION_STATUS_PENDING
    )


# ---------------------------------------------------------------------------
# unknown rate / rate reuse / future rate guards
# ---------------------------------------------------------------------------


def test_unknown_rate_stays_unresolved_forever_never_zero():
    store = _seed_store()
    provider = StaticRateProvider()  # knows nothing
    engine = _engine(provider, store)
    obligations = engine.plan_obligations(
        position_key="pk1",
        instrument_id="TESTSYM",
        opened_at_ms=OPENED_AT_MS,
        closed_at_ms=OPENED_AT_MS + 3 * 60 * MS,
        instrument_class="EQUITY",
        entry_notional=1000.0,
    )
    assert len(obligations) == 3
    for obligation in obligations:
        assert obligation.status == OBLIGATION_STATUS_UNRESOLVED
        assert obligation.amount is None  # NEVER 0
        assert obligation.rate is None
        assert obligation.rate_observed_at is None

    # settling is refused — no zero substitution, no silent posting
    with pytest.raises(UnresolvedFundingError):
        engine.settle(obligations[0])
    assert store.settlements == {}
    assert store.balances["A"] == pytest.approx(10_000.0)

    # even if the rate becomes visible LATER, the obligation stays
    # UNRESOLVED forever (it is never re-derived into a zero or a posting)
    late_ts = obligations[0].funding_timestamp
    provider._observations[("TESTSYM", late_ts)] = _observation(late_ts)
    replanned = engine.plan_obligations(
        position_key="pk1",
        instrument_id="TESTSYM",
        opened_at_ms=OPENED_AT_MS,
        closed_at_ms=OPENED_AT_MS + 3 * 60 * MS,
        instrument_class="EQUITY",
        entry_notional=1000.0,
    )
    assert replanned[0].status == OBLIGATION_STATUS_UNRESOLVED
    assert replanned[0].amount is None


def test_one_rate_never_covers_multiple_periods():
    store = _seed_store()
    ts1 = OPENED_AT_MS + 60 * MS
    ts2 = OPENED_AT_MS + 120 * MS
    ts3 = OPENED_AT_MS + 180 * MS
    provider = StaticRateProvider({("TESTSYM", ts1): _observation(ts1)})
    engine = _engine(provider, store)
    obligations = engine.plan_obligations(
        position_key="pk1",
        instrument_id="TESTSYM",
        opened_at_ms=OPENED_AT_MS,
        closed_at_ms=ts3,
        instrument_class="EQUITY",
        entry_notional=1000.0,
    )
    # the provider is consulted PER period and the rate of ts1 is NOT
    # propagated to the missed periods ts2/ts3 (no missing-period
    # aggregation, no rate reuse)
    assert provider.calls == [("TESTSYM", ts1), ("TESTSYM", ts2), ("TESTSYM", ts3)]
    assert obligations[0].status == OBLIGATION_STATUS_PENDING
    assert obligations[1].status == OBLIGATION_STATUS_UNRESOLVED
    assert obligations[2].status == OBLIGATION_STATUS_UNRESOLVED

    # an observation offered for a DIFFERENT period is a hard error
    lying = StaticRateProvider({("TESTSYM", ts2): _observation(ts1)})  # bound to ts1!
    with pytest.raises(RateReuseError):
        _engine(lying, store).plan_obligations(
            position_key="pk1",
            instrument_id="TESTSYM",
            opened_at_ms=ts1,
            closed_at_ms=ts2,
            instrument_class="EQUITY",
            entry_notional=1000.0,
        )


def test_future_rate_use_rejected_at_planning_and_settlement():
    store = _seed_store()
    ts1 = OPENED_AT_MS + 60 * MS
    # the rate was observed AFTER the processing timestamp -> refused
    future_obs = _observation(ts1, observed_at_ms=NOW_MS + 1000)
    with pytest.raises(FutureRateError):
        _engine(StaticRateProvider({("TESTSYM", ts1): future_obs}), store).plan_obligations(
            position_key="pk1",
            instrument_id="TESTSYM",
            opened_at_ms=OPENED_AT_MS,
            closed_at_ms=ts1,
            instrument_class="EQUITY",
            entry_notional=1000.0,
        )

    # at settlement: a rate observed after the settlement timestamp is refused
    obligation = FundingObligation(
        position_key="pk1",
        instrument_id="TESTSYM",
        funding_timestamp=ts1,
        rate=0.001,
        rate_observed_at=NOW_MS - 1000,
        rate_source="TEST_RATE_SOURCE",
        processed_at=NOW_MS,
        amount=1.0,
        notional_basis=1000.0,
        status=OBLIGATION_STATUS_PENDING,
    )
    store.save_obligation(obligation)
    with pytest.raises(FutureRateError):
        _engine(StaticRateProvider(), store).settle(obligation, settled_at_ms=NOW_MS - 5000)
    assert store.settlements == {}  # rejected BEFORE any posting
    assert store.balances["A"] == pytest.approx(10_000.0)


def test_obligation_dataclass_rejects_incoherent_states():
    common = dict(
        position_key="pk1",
        instrument_id="TESTSYM",
        funding_timestamp=OPENED_AT_MS + 60 * MS,
        processed_at=NOW_MS,
        notional_basis=1000.0,
    )
    # UNRESOLVED with a zero amount would BE zero-rate substitution — forbidden
    with pytest.raises(ValueError):
        FundingObligation(rate=None, rate_observed_at=None, rate_source=None,
                          amount=0.0, status=OBLIGATION_STATUS_UNRESOLVED, **common)
    # PENDING without provenance is not an obligation
    with pytest.raises(ValueError):
        FundingObligation(rate=0.001, rate_observed_at=None, rate_source=None,
                          amount=1.0, status=OBLIGATION_STATUS_PENDING, **common)
    # a rate observed after processing is a future rate
    with pytest.raises(FutureRateError):
        FundingObligation(rate=0.001, rate_observed_at=NOW_MS + 1, rate_source="S",
                          amount=1.0, status=OBLIGATION_STATUS_PENDING, **common)
    # canonical UNRESOLVED form is accepted
    obligation = FundingObligation(rate=None, rate_observed_at=None, rate_source=None,
                                   amount=None, status=OBLIGATION_STATUS_UNRESOLVED, **common)
    assert obligation.is_unresolved
    assert obligation.accounting_model_version == ACCOUNTING_MODEL_VERSION
    assert obligation.obligation_key and obligation.settlement_key


# ---------------------------------------------------------------------------
# accounting math
# ---------------------------------------------------------------------------


def test_accounting_math_vs_known_values():
    fills = _closed_fills()
    # gross = (100 - 90) * 10 = 100
    assert accounting.gross_pnl(fills) == pytest.approx(100.0)
    assert accounting.entry_fees(fills) == pytest.approx(0.55)
    assert accounting.exit_fees(fills) == pytest.approx(0.495)
    # net = gross - entry_fee - exit_fee - slippage + funding_signed
    expected = 100.0 - 0.55 - 0.495 - 1.0 + 0.25
    assert expected == pytest.approx(98.205)
    assert accounting.closed_net_pnl(fills) == pytest.approx(expected)


def test_accounting_open_position_and_unknown_never_zero():
    open_fills = _open_fills()
    # no realized figures while open — never a silent 0
    with pytest.raises(ValueError):
        accounting.gross_pnl(open_fills)
    with pytest.raises(ValueError):
        accounting.exit_fees(open_fills)
    with pytest.raises(ValueError):
        accounting.closed_net_pnl(open_fills)
    # unrealized (SHORT): (entry - mark) * qty = (50 - 52) * 4 = -8
    assert accounting.open_pnl(open_fills, 52.0) == pytest.approx(-8.0)
    # no admissible valuation price -> unknown, never zero-filled
    with pytest.raises(ValueError):
        accounting.open_pnl(open_fills, 0.0)
    with pytest.raises(ValueError):
        accounting.open_pnl(open_fills, float("nan"))
    # TradeFills refuses unknown-as-zero shapes at construction
    with pytest.raises(ValueError):
        accounting.TradeFills(50.0, None, 4.0, 0.275, 0.0, 0.5, -0.1)  # exit_fee on open
    with pytest.raises(ValueError):
        accounting.TradeFills(50.0, 48.0, 4.0, 0.275, None, 0.5, -0.1)  # closed w/o exit_fee


def test_cash_balance_equity_exposure_rollups():
    closed = accounting.PositionValuation(position_key="pk_closed", fills=_closed_fills())
    open_position = accounting.PositionValuation(
        position_key="pk_open", fills=_open_fills(), mark_price=52.0
    )
    positions = [closed, open_position]

    # cash = initial + closed_net + open cash effects
    expected_cash = 10_000.0 + 98.205 + (-0.275 - 0.5 - 0.1)
    assert accounting.cash_balance([p.fills for p in positions]) == pytest.approx(expected_cash)
    # equity = cash + unrealized(-8)
    assert accounting.equity(positions) == pytest.approx(expected_cash - 8.0)
    # exposure = entry_fill * qty of the OPEN position only
    assert accounting.exposure(positions) == pytest.approx(200.0)

    # equity is UNKNOWN without a valuation price — never silently zero
    unmarked = accounting.PositionValuation(position_key="pk_open", fills=_open_fills())
    with pytest.raises(ValueError):
        accounting.equity([closed, unmarked])


def test_drawdowns_match_formula():
    # metric 7: max((peak - equity)/peak); peak 120, trough 60 -> 0.5
    assert accounting.equity_drawdown([100.0, 120.0, 60.0, 90.0]) == pytest.approx(0.5)
    assert accounting.balance_drawdown([10.0, 10.0, 10.0]) == pytest.approx(0.0)
    with pytest.raises(ValueError):
        accounting.equity_drawdown([])
    with pytest.raises(ValueError):
        accounting.equity_drawdown([0.0, 1.0])  # non-positive peak -> undefined


def test_portfolio_rollup_flags_incomplete_valuation():
    resolved = FundingObligation(
        position_key="pk_open",
        instrument_id="TESTSYM",
        funding_timestamp=OPENED_AT_MS + 60 * MS,
        rate=0.001,
        rate_observed_at=NOW_MS - 1000,
        rate_source="TEST_RATE_SOURCE",
        processed_at=NOW_MS,
        amount=1.0,
        notional_basis=1000.0,
        status=OBLIGATION_STATUS_PENDING,
    )
    unresolved = FundingObligation(
        position_key="pk_open",
        instrument_id="TESTSYM",
        funding_timestamp=OPENED_AT_MS + 120 * MS,
        rate=None,
        rate_observed_at=None,
        rate_source=None,
        processed_at=NOW_MS,
        amount=None,
        notional_basis=1000.0,
        status=OBLIGATION_STATUS_UNRESOLVED,
    )

    # complete: every open position marked, every obligation resolved
    complete = accounting.portfolio_rollup(
        [
            accounting.PositionValuation(
                position_key="pk_closed", fills=_closed_fills()
            ),
            accounting.PositionValuation(
                position_key="pk_open", fills=_open_fills(), mark_price=52.0,
                funding_obligations=(resolved,),
            ),
        ],
        as_of_ms=NOW_MS,
    )
    assert complete["valuation_complete"] is True
    assert complete["marked_positions"] == 1
    assert complete["unmarked_positions"] == 0
    assert complete["unresolved_funding_obligations"] == 0

    # incomplete: an UNRESOLVED funding obligation (unknown amount)
    with_unresolved = accounting.portfolio_rollup(
        [
            accounting.PositionValuation(
                position_key="pk_open", fills=_open_fills(), mark_price=52.0,
                funding_obligations=(resolved, unresolved),
            ),
        ],
        as_of_ms=NOW_MS,
    )
    assert with_unresolved["valuation_complete"] is False
    assert with_unresolved["unresolved_funding_obligations"] == 1
    assert with_unresolved["valuation_incomplete_reasons"]

    # incomplete: an open position WITHOUT an admissible valuation price —
    # counted as unmarked, never silently valued at 0
    unmarked = accounting.portfolio_rollup(
        [
            accounting.PositionValuation(
                position_key="pk_open", fills=_open_fills(), mark_price=None,
                funding_obligations=(resolved,),
            ),
        ],
        as_of_ms=NOW_MS,
    )
    assert unmarked["valuation_complete"] is False
    assert unmarked["unmarked_positions"] == 1
    assert unmarked["marked_positions"] == 0
    assert unmarked["unrealized_pnl"] == pytest.approx(0.0)  # nothing marked
    assert unmarked["valuation_incomplete_reasons"]


def test_portfolio_rollup_accounting_totals():
    rollup = accounting.portfolio_rollup(
        [
            accounting.PositionValuation(position_key="pk_closed", fills=_closed_fills()),
            accounting.PositionValuation(
                position_key="pk_open", fills=_open_fills(), mark_price=52.0
            ),
        ],
        as_of_ms=NOW_MS,
    )
    expected_cash = 10_000.0 + 98.205 + (-0.275 - 0.5 - 0.1)
    assert rollup["cash_balance"] == pytest.approx(expected_cash)
    assert rollup["realized_pnl"] == pytest.approx(98.205)
    assert rollup["unrealized_pnl"] == pytest.approx(-8.0)
    assert rollup["equity"] == pytest.approx(expected_cash - 8.0)
    assert rollup["gross_exposure_usdt"] == pytest.approx(200.0)
    assert rollup["as_of_ms"] == NOW_MS
    assert rollup["valuation_complete"] is True


# ---------------------------------------------------------------------------
# schema policy (static, file-level)
# ---------------------------------------------------------------------------


def test_migration_104_contains_no_legacy_period_counter_column():
    sql = MIGRATION_104.read_text(encoding="utf-8").lower()
    assert "periods_charged" not in sql  # legacy backlog semantics NOT copied
    assert "execution_cycle_id, observed_at" not in sql  # legacy identity NOT copied


def test_migrations_and_rollbacks_contain_no_production_dsn():
    pattern = re.compile(
        r"(postgresql://|postgres://|password\s*=|pwd\s*=)",
        re.IGNORECASE,
    )
    for folder in (MIGRATIONS_DIR, REPO_ROOT / "sql" / "rollback"):
        for sql_file in sorted(folder.glob("*.sql")):
            text = sql_file.read_text(encoding="utf-8")
            match = pattern.search(text)
            assert match is None, f"{sql_file.name} embeds a DSN/credential fragment: {match.group(0)!r}"


# ---------------------------------------------------------------------------
# PostgreSQL-backed tests — OPT-IN via TEST_PG_DSN (isolated test DB only)
# ---------------------------------------------------------------------------


def _pg():
    """Open a raw connection to the ISOLATED test database (or skip)."""
    if not TEST_PG_DSN:
        pytest.skip(PG_REASON)
    pg8000 = pytest.importorskip("pg8000")
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import parse_dsn

    return pg8000.connect(**parse_dsn(TEST_PG_DSN))


def _apply_migration_104(conn) -> None:
    """Run migration 104 against the isolated test database."""
    text = MIGRATION_104.read_text(encoding="utf-8")
    cur = conn.cursor()
    for statement in _split_sql(text):
        cur.execute(statement)
    cur.close()
    conn.commit()


def _split_sql(text: str) -> list:
    """Split a migration into statements (quote / dollar-quote / comment aware).

    Semicolons inside ``--`` line comments, ``/* ... */`` block comments,
    string literals and ``$$ ... $$`` function bodies never split.
    """
    statements, buffer = [], []
    in_single = in_dollar = in_line_comment = in_block_comment = False
    dollar_tag = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if in_line_comment:
            buffer.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            buffer.append(ch)
            if ch == "*" and text.startswith("*/", i):
                buffer.append("*/")
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_dollar:
            if text.startswith(dollar_tag, i):
                in_dollar = False
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif in_single:
            if ch == "'":
                in_single = False
        elif ch == "-" and text.startswith("--", i):
            in_line_comment = True
            buffer.append("--")
            i += 2
            continue
        elif ch == "/" and text.startswith("/*", i):
            in_block_comment = True
            buffer.append("/*")
            i += 2
            continue
        elif ch == "'":
            in_single = True
        elif ch == "$":
            match = re.match(r"\$[A-Za-z_0-9]*\$", text[i:])
            if match:
                dollar_tag = match.group(0)
                in_dollar = True
                buffer.append(dollar_tag)
                i += len(dollar_tag)
                continue
        elif ch == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            i += 1
            continue
        buffer.append(ch)
        i += 1
    tail = "".join(buffer).strip()
    if tail:
        statements.append(tail)
    return statements


@pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
def test_pg_obligation_uniqueness_and_idempotent_posting():
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute("DROP SCHEMA IF EXISTS research_me_inverse_short_non_crypto_prospective_oos CASCADE")
        cur.close()
        conn.commit()
        _apply_migration_104(conn)

        from app.research.me_inverse_short_non_crypto_prospective_oos_v1.store import (
            PgResearchStore,
        )

        store = PgResearchStore(conn)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO research_me_inverse_short_non_crypto_prospective_oos.source_event (
                source_event_key, source_identity, event_key, symbol, signal_time,
                captured_at, received_at
            ) VALUES (%s, %s, %s, %s, NOW(), NOW(), NOW())
            """,
            ("se_pg_1", "identity-pg-1", "ev_pg_1", "TESTSYM"),
        )
        cur.close()
        conn.commit()

        store.save_position(
            position_key="pk_pg_1",
            variant_id="A",
            source_event_key="se_pg_1",
            symbol="TESTSYM",
            instrument_id="TESTSYM",
            entered_at=OPENED_AT_MS,
            deadline_at=OPENED_AT_MS + 4 * HOUR_MS,
            status="OPEN",
            entry_market_price=100.0,
            entry_price=100.0,
            position_size=10.0,
            remaining_size=10.0,
            entry_notional=1000.0,
            risk_usdt=100.0,
            balance_before=10_000.0,
            entry_fee=0.55,
            entry_slippage=0.5,
            entry_price_source="OBSERVED",
        )
        store.upsert_balance("A", 10_000.0)

        obligation = FundingObligation(
            position_key="pk_pg_1",
            instrument_id="TESTSYM",
            funding_timestamp=OPENED_AT_MS + 60 * MS,
            rate=0.001,
            rate_observed_at=OPENED_AT_MS + 60 * MS - 1000,
            rate_source="TEST_RATE_SOURCE",
            processed_at=NOW_MS,
            amount=1.0,
            notional_basis=1000.0,
            status=OBLIGATION_STATUS_PENDING,
        )
        store.save_obligation(obligation)
        with pytest.raises(DuplicateObligationError):
            store.save_obligation(obligation)  # UNIQUE business key

        engine = FundingEngine(StaticRateProvider(), store, now_ms=lambda: NOW_MS)
        assert engine.settle(obligation) == POSTED
        assert engine.settle(obligation) == ALREADY_POSTED  # restart-safe

        cur = conn.cursor()
        cur.execute(
            "SELECT count(*) FROM research_me_inverse_short_non_crypto_prospective_oos.funding_settlement"
        )
        assert cur.fetchone()[0] == 1
        cur.execute(
            "SELECT balance FROM research_me_inverse_short_non_crypto_prospective_oos.virtual_account_balance "
            "WHERE variant_id = 'A'"
        )
        assert float(cur.fetchone()[0]) == pytest.approx(10_001.0)
        cur.close()
        conn.commit()
    finally:
        conn.close()


@pytest.mark.skipif(not TEST_PG_DSN, reason=PG_REASON)
def test_pg_append_only_triggers_and_no_period_counter_column():
    conn = _pg()
    try:
        cur = conn.cursor()
        cur.execute("DROP SCHEMA IF EXISTS research_me_inverse_short_non_crypto_prospective_oos CASCADE")
        cur.close()
        conn.commit()
        _apply_migration_104(conn)

        # no legacy backlog counter column anywhere in the schema
        cur = conn.cursor()
        cur.execute(
            """
            SELECT count(*) FROM information_schema.columns
            WHERE table_schema = 'research_me_inverse_short_non_crypto_prospective_oos'
              AND column_name = 'periods_charged'
            """
        )
        assert cur.fetchone()[0] == 0

        # append-only ledgers reject UPDATE and DELETE (trigger RAISE)
        for table in ("funding_settlement", "funding_settlement_audit"):
            for mutation in ("UPDATE", "DELETE"):
                cur = conn.cursor()
                with pytest.raises(Exception):
                    cur.execute(
                        f"{mutation} research_me_inverse_short_non_crypto_prospective_oos.{table}"
                    )
                cur.close()
                conn.rollback()
        conn.commit()
    finally:
        conn.close()
