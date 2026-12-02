"""Issue #341 — deterministic replay: old vs new funding feed.

The acceptance criterion: replaying the SAME timeline through the REAL
frozen engines (``me_long_v2_inverse_short_v3`` and
``me_long_v2_inverse_short_oos2_v2``) with correct source data must give
IDENTICAL per-period funding accruals and PnL for the pre-#341 feed and the
period-aware feed — the frozen accounting semantics are untouched; only the
provider's request policy changed.

Two scenarios per package:

* **A — correct data** (the acceptance replay): history rows are available
  at their funding instants.  Both arms must produce the very same rate
  stream, the same settlements per period and the same PnL, with a >= 90%
  cut of funding requests.  A mid-run feed RESTART is included.
* **B — late publication** (the documented intentional change): the row of
  the funding instant publishes ~2 minutes late while an engine boundary
  lands inside that window.  The legacy feed substitutes the PREVIOUS
  period's rate (the bug #341 removes); the new feed withholds it and the
  backlog settles at the exact period's own rate.  The divergence is
  asserted exactly — everywhere else the arms agree.

No PostgreSQL and no network in this suite.
"""
from __future__ import annotations

import dataclasses
import importlib
from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.scanners.models import SetupCandidate, SetupState

try:
    from tests._funding_replay_harness_v1 import (
        LegacyFundingFeed,
        ScriptedFundingSource,
    )
except ImportError:  # pragma: no cover - direct-run fallback
    from _funding_replay_harness_v1 import LegacyFundingFeed, ScriptedFundingSource

PACKAGES = ("oos2_v2", "v3")
SYM = "BTCUSDT"
PRICE = 100.0
FREEZE_TS = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _frac(percent: float) -> float:
    return percent / 100.0


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


def _settings(**overrides) -> Settings:
    defaults = dict(
        initial_balance=10_000.0,
        risk_per_trade=0.005,
        max_symbol_exposure=0.20,
        max_open_positions=3,
        taker_fee=0.00055,
        slippage_percent=0.0005,
        paper_funding_interval_hours=8,
        setup_ttl_multiplier=2.0,
    )
    defaults.update(overrides)
    return dataclasses.replace(Settings(), **defaults)


def _mod(package: str, name: str):
    return importlib.import_module(
        f"app.paper.me_long_v2_inverse_short_{package}.{name}"
    )


def _candidate(protocol_mod, *, detected_at: datetime,
               symbol: str = SYM, price: float = PRICE) -> SetupCandidate:
    candle_ms = int(detected_at.timestamp() // 300) * 300_000
    return SetupCandidate(
        scanner_name=protocol_mod.SOURCE_SCANNER,
        scanner_version="1.0.0",
        symbol=symbol,
        direction=protocol_mod.SOURCE_DIRECTION,
        entry_timeframe="5m",
        detected_at=detected_at,
        setup_started_at=detected_at,
        signal_candle_open_time=candle_ms,
        reference_price=price,
        entry_zone_low=price * 0.998,
        entry_zone_high=price * 1.001,
        invalidation_price=price * 0.975,
        target_1=price * 1.03,
        score=45.0,
        market_regime="RANGE",
        state=SetupState.SETUP_READY,
        features={
            "exhaustion_magnitude": 0.01,
            "rsi_14": 70.0,
            "rsi_delta_3": 2.0,
            "entry_confirmation_rsi_rising": True,
        },
    )


def _build_arm(package: str, clock: _Clock):
    """One REAL contour + store + one captured source event (SHORT)."""
    protocol_mod = _mod(package, "protocol")
    models_mod = _mod(package, "models")
    store_mod = _mod(package, "store")
    capture_mod = _mod(package, "capture")
    activation_mod = _mod(package, "activation")
    runner_mod = _mod(package, "runner")

    settings = _settings()
    activation = models_mod.ActivationRecord(
        experiment_id=protocol_mod.EXPERIMENT_ID,
        status="RUNNING",
        protocol_fingerprint=protocol_mod.protocol_fingerprint(),
        freeze_ts=FREEZE_TS,
    )
    store = store_mod.InMemoryInverseShortStore(
        activation, initial_balance=settings.initial_balance, now=clock,
    )
    contour = runner_mod.InverseShortContour(
        settings, store, clock=clock, activation_enabled=True,
    )
    assert contour.activated, contour.activation_reason
    status = capture_mod.capture_with_status(
        store,
        _candidate(protocol_mod, detected_at=clock()),
        capture_route=protocol_mod.ROUTE_PRE_FILTER_SOURCE,
        env={activation_mod.ACTIVATION_FLAG: "1"},
        clock=clock,
    )
    assert status == capture_mod.CAPTURED, status
    return contour


def _new_feed(md, src, clock):
    config = md.MarketDataConfig(
        price_max_age_s=30.0,
        bar_max_age_s=600.0,
        funding_max_age_s=3600.0,
        funding_publication_grace_s=300.0,
        funding_retry_interval_s=30.0,
        funding_retry_max=8,
        funding_instrument_ttl_s=86400.0,
    )
    return md.MarketDataProvider(src, clock=clock, config=config)


def _run_scenario(
    package: str,
    *,
    t0: datetime,
    hours: float,
    rows: dict[int, float],
    publish_lag_s: float = 0.0,
    restart_at: datetime | None = None,
    cycle_s: int = 300,
) -> dict:
    """Drive BOTH feeds through the same timeline on REAL frozen engines."""
    md = _mod(package, "market_data")
    clocks = {"legacy": _Clock(t0), "new": _Clock(t0)}
    srcs = {
        arm: ScriptedFundingSource(
            clocks[arm], intervals={SYM: 480}, rows={SYM: rows},
            publish_lag_s=publish_lag_s,
        )
        for arm in ("legacy", "new")
    }

    def make_feed(arm: str):
        if arm == "legacy":
            return LegacyFundingFeed(srcs[arm], clocks[arm])
        return _new_feed(md, srcs[arm], clocks[arm])

    feeds = {arm: make_feed(arm) for arm in ("legacy", "new")}
    contours = {arm: _build_arm(package, clocks[arm]) for arm in ("legacy", "new")}
    positions: dict[str, object] = {}
    records: dict[str, list[dict]] = {"legacy": [], "new": []}

    n_cycles = int(hours * 3600 // cycle_s)
    for index in range(n_cycles + 1):
        for arm in ("legacy", "new"):
            if restart_at is not None and clocks[arm]() == restart_at:
                feeds[arm] = make_feed(arm)     # market-data process restart
            if arm == "legacy":
                rates = feeds[arm].rates({SYM})
            else:
                snap = feeds[arm].snapshot(funding_symbols={SYM})
                rates = dict(snap.funding_rates_percent)
            cycle = contours[arm].run_cycle({SYM: PRICE}, rates)
            if index == 0:
                assert cycle["entries"] == 1, cycle
                positions[arm] = next(
                    iter(contours[arm].engine.open_positions.values())
                )
            pos = positions[arm]
            records[arm].append({
                "index": index,
                "at": clocks[arm](),
                "rates": dict(rates),
                "funding_paid": pos.funding_paid,
                "periods": pos.funding_periods_charged,
                "net_pnl": pos.net_pnl,
                "equity": cycle.get("equity"),
                "balance": cycle.get("balance"),
                "exits": cycle.get("exits", 0),
            })
        for arm in ("legacy", "new"):
            clocks[arm].advance(seconds=cycle_s)

    return {
        "records": records,
        "srcs": srcs,
        "positions": positions,
        "contours": contours,
    }


# ======================================================================
# Scenario A: correct data — old and new must settle IDENTICALLY
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
def test_replay_equivalence_with_correct_data(package):
    """36h over 4 funding periods, 5-min cycles, a feed restart mid-run:
    identical rate streams, identical per-period accruals, identical PnL."""
    rows = {
        _ms("2026-06-01T08:00:00+00:00"): _frac(0.01),
        _ms("2026-06-01T16:00:00+00:00"): _frac(-0.02),
        _ms("2026-06-02T00:00:00+00:00"): _frac(0.03),
        _ms("2026-06-02T08:00:00+00:00"): _frac(-0.04),
        _ms("2026-06-02T16:00:00+00:00"): _frac(0.05),
    }
    result = _run_scenario(
        package,
        t0=datetime(2026, 6, 1, 8, 0, 30, tzinfo=timezone.utc),
        hours=36.0,
        rows=rows,
        restart_at=datetime(2026, 6, 2, 2, 0, 30, tzinfo=timezone.utc),
    )
    legacy = result["records"]["legacy"]
    new = result["records"]["new"]
    assert len(legacy) == len(new) == 433      # 36h of 5-min cycles + entry

    for old_rec, new_rec in zip(legacy, new):
        # The same rate stream into both frozen engines ...
        assert new_rec["rates"] == old_rec["rates"], old_rec["at"]
        # ... therefore the same accruals per period and the same PnL.
        assert new_rec["funding_paid"] == pytest.approx(old_rec["funding_paid"])
        assert new_rec["periods"] == old_rec["periods"]
        assert new_rec["net_pnl"] == pytest.approx(old_rec["net_pnl"])
        assert (new_rec["equity"] is None) == (old_rec["equity"] is None)
        if old_rec["equity"] is not None:
            assert new_rec["equity"] == pytest.approx(old_rec["equity"])
        assert (new_rec["balance"] is None) == (old_rec["balance"] is None)
        if old_rec["balance"] is not None:
            assert new_rec["balance"] == pytest.approx(old_rec["balance"])
        assert new_rec["exits"] == old_rec["exits"] == 0

    # 4 whole 8h periods settled by 36h, each at its own period's rate.
    settle_rates: list[float] = []
    previous_periods = 0
    for rec in new:
        if rec["periods"] > previous_periods:
            assert rec["rates"][SYM] is not None
            settle_rates.append(rec["rates"][SYM])
            previous_periods = rec["periods"]
    assert new[-1]["periods"] == 4
    assert settle_rates == [
        pytest.approx(-0.02),   # boundary 16:00:30 -> 16:00 row
        pytest.approx(0.03),    # boundary 00:00:30 -> 00:00 row
        pytest.approx(-0.04),   # boundary 08:00:30 -> 08:00 row
        pytest.approx(0.05),    # boundary 16:00:30 -> 16:00 row
    ]
    legacy_settle_rates = []
    previous_periods = 0
    for rec in legacy:
        if rec["periods"] > previous_periods:
            legacy_settle_rates.append(rec["rates"][SYM])
            previous_periods = rec["periods"]
    assert legacy_settle_rates == settle_rates     # per-period accrual match

    # ... and the call reduction is preserved through the real pipeline.
    legacy_calls = result["srcs"]["legacy"].history_calls
    new_calls = (
        result["srcs"]["new"].history_calls
        + result["srcs"]["new"].instrument_calls
    )
    reduction = 1.0 - new_calls / float(legacy_calls)
    print(
        f"\n[issue341-replay/{package}] 36h @5min: legacy={legacy_calls} "
        f"funding calls, new={new_calls}, reduction={reduction * 100:.2f}%"
    )
    assert reduction >= 0.90


# ======================================================================
# Scenario B: late publication — the documented intentional change
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
def test_late_publication_diverges_exactly_as_documented(package):
    """The T16 row publishes 4 minutes late while the engine boundary lands
    at 16:00:30 — inside the publication window.

    The LEGACY feed applies the previous period's rate (0.01%, the T8 row)
    to the T16 period: the bug.  The period-aware feed withholds the rate
    and its backlog settles at the T16 row's own rate (0.02%) on the first
    cycle that can see it.  This is the ONE intended behavior change of
    Issue #341 — asserted exactly, with both arms otherwise agreeing on
    coverage and period counts.  60s cycles exercise the bounded retry."""
    rows = {
        _ms("2026-06-01T08:00:00+00:00"): _frac(0.01),
        _ms("2026-06-01T16:00:00+00:00"): _frac(0.02),
    }
    result = _run_scenario(
        package,
        t0=datetime(2026, 6, 1, 8, 0, 30, tzinfo=timezone.utc),
        hours=10.0,
        rows=rows,
        publish_lag_s=240.0,
        cycle_s=60,
    )
    legacy = result["records"]["legacy"]
    new = result["records"]["new"]

    def settle_rates(records):
        rates, previous = [], 0
        for rec in records:
            if rec["periods"] > previous:
                rates.append(rec["rates"].get(SYM))
                previous = rec["periods"]
        return rates

    legacy_rates = settle_rates(legacy)
    new_rates = settle_rates(new)

    # Both arms cover the SAME period count — nothing is dropped ...
    assert legacy[-1]["periods"] == new[-1]["periods"] == 1
    assert len(legacy_rates) == len(new_rates) == 1
    # ... but at the boundary cycle the legacy arm substituted the
    # previous period's rate while the new arm honestly withheld it.
    assert legacy_rates[0] == pytest.approx(0.01)   # T8 row misapplied
    assert new_rates[0] == pytest.approx(0.02)      # T16 row, exact
    assert (
        result["positions"]["legacy"].funding_paid
        != result["positions"]["new"].funding_paid
    )
    # The new arm's period is settled promptly (first cycle with the row),
    # not lost.
    settled_at = next(
        rec["at"] for rec in new if rec["periods"] == 1
    )
    assert settled_at == datetime(2026, 6, 1, 16, 4, 30, tzinfo=timezone.utc)


# ======================================================================
# Frozen backlog settlement: multiple missed periods, different rates
# ======================================================================


@pytest.mark.parametrize("package", PACKAGES)
def test_backlog_settlement_semantics_pnl_bias(package):
    """THREE funding periods are missed (the feed delivers nothing across
    the boundaries) and the first observed rate after recovery is r3.

    The FROZEN engine policy settles the whole unsettled backlog exactly
    once at that first observed rate — deliberately, semantics unchanged by
    #341 (changing it needs a separate agreement).  This test pins that
    policy AND quantifies its PnL bias against per-period settlement:

    * arm A (outage, recovery rate r3) settles EXACTLY like arm C (three
      periods each carrying r3) — the frozen "backlog at first observed
      rate" arithmetic;
    * arm B (per-period rates r1/r2/r3) is the ideal — the difference
      ``A - B`` is the bounded attribution bias of an outage window;
    * in ALL arms every period is charged (``funding_periods_charged == 3``):
      coverage is never traded, only the rate attribution differs.

    OOS reading: outside outage windows (rows at their funding instants)
    accruals are exact (see the equivalence replay); only windows where the
    feed itself was blind carry this bounded bias — and #341 makes the
    settled rate a CONFIRMED period rate instead of the legacy neighbour
    substitution, i.e. strictly closer to the per-period ideal."""
    t0 = datetime(2026, 6, 1, 8, 0, 30, tzinfo=timezone.utc)
    b1 = datetime(2026, 6, 1, 16, 0, 30, tzinfo=timezone.utc)
    b2 = datetime(2026, 6, 2, 0, 0, 30, tzinfo=timezone.utc)
    b3 = datetime(2026, 6, 2, 8, 0, 30, tzinfo=timezone.utc)
    r1, r2, r3 = 0.01, -0.02, 0.03        # PERCENT, per period

    def run(rate_at):
        clock = _Clock(t0)
        contour = _build_arm(package, clock)
        position = None
        for index in range(25 * 12):        # 25h of 5-min cycles
            rates = {}
            rate = rate_at(clock())
            if rate is not None:
                rates[SYM] = rate
            cycle = contour.run_cycle({SYM: PRICE}, rates)
            if index == 0:
                assert cycle["entries"] == 1
                position = next(iter(contour.engine.open_positions.values()))
            clock.advance(minutes=5)
        return position

    def at_or_after(boundary, rate):
        return lambda now: rate if now >= boundary else None

    # arm A: outage across all three boundaries, recovery carries r3
    arm_a = run(at_or_after(b3, r3))
    # arm B: per-period rates (the ideal)
    def per_period(now):
        if now >= b3:
            return r3
        if now >= b2:
            return r2
        if now >= b1:
            return r1
        return None
    arm_b = run(per_period)
    # arm C: every period carries r3
    arm_c = run(at_or_after(b1, r3))

    # Frozen policy: the whole backlog settles at the first observed rate.
    assert arm_a.funding_periods_charged == 3
    assert arm_b.funding_periods_charged == 3
    assert arm_c.funding_periods_charged == 3
    assert arm_a.funding_paid == pytest.approx(arm_c.funding_paid)

    # ... and the PnL attribution bias of the outage window, quantified.
    bias = arm_a.funding_paid - arm_b.funding_paid
    print(
        f"\n[issue341-backlog/{package}] 3 missed periods "
        f"(r1={r1}% r2={r2}% r3={r3}%): frozen backlog settlement "
        f"paid={arm_a.funding_paid:.6f}, per-period ideal="
        f"{arm_b.funding_paid:.6f}, bias={bias:.6f}"
    )
    assert bias != 0.0        # different rates -> a measurable difference
    assert arm_b.funding_paid != 0.0
