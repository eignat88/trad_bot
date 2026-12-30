"""Issue #373 — NON_CRYPTO trading-session model tests (23 §3-§7, REM-05).

Scope: app/research/me_inverse_short_non_crypto_prospective_oos_v1/
trading_sessions.py
Coverage (18 §4a G-05..G-08, G-15): every evidence rule 1-7, status snapshot
alone => NOT VERIFIED_NON_TRADING, bracketing PIT snapshots, halt
announcements, pre-launch, missing/zero-volume candles, stale last price,
fail-closed UNKNOWN, coverage COMPLETE/TEMPORARY/UNRESOLVED/RECOVERED with the
30-min threshold, and the false-VERIFIED_NON_TRADING impossibility case.
Research-only: no PostgreSQL, no Bybit API, no network.
"""
from __future__ import annotations

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.trading_sessions import (
    EVIDENCE_SOURCE_CALENDAR_HINT,
    EVIDENCE_SOURCE_CANDLE,
    EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
    EVIDENCE_SOURCE_PRE_LAUNCH,
    EVIDENCE_SOURCE_STATUS_SNAPSHOT,
    EVIDENCE_SOURCE_TICKER,
    MARK_AGE_LIMIT_S,
    STATUS_FRESHNESS_MAX_S,
    Candle,
    CandleCoverage,
    ContractSessionAvailability,
    CoverageGap,
    Evidence,
    InstrumentLifecycle,
    Interval,
    LifecycleSnapshot,
    is_session_observation,
    touch_eligible,
    fill_eligible,
)

CONTRACT = "XAUUSDT"
S = 1_800_000_000
IV = Interval(S, S + 3600)
DT = S + 3600  # decision at interval end by default


def ev(
    source,
    *,
    observed_at,
    interval=IV,
    ref="prov-1",
    captured_at=None,
    contract=CONTRACT,
    decision_rule="test",
    **fields,
):
    interval_start = fields.pop("interval_start", interval.start)
    interval_end = fields.pop("interval_end", interval.end)
    return Evidence(
        contract=contract,
        interval_start=interval_start,
        interval_end=interval_end,
        evidence_source=source,
        evidence_ref=ref,
        captured_at=observed_at if captured_at is None else captured_at,
        observed_at=observed_at,
        decision_rule=decision_rule,
        **fields,
    )


def status_ev(status, observed_at, **kw):
    return ev(EVIDENCE_SOURCE_STATUS_SNAPSHOT, observed_at=observed_at, status=status, **kw)


def decide(evidence, *, decision_time=DT, contract=CONTRACT, interval=IV):
    return ContractSessionAvailability.decide(
        interval, evidence, decision_time=decision_time, contract=contract
    )


class TestEvidenceRecord:
    def test_required_fields_present(self):
        row = status_ev("Break", S - 60)
        as_dict = row.as_dict()
        for key in (
            "contract",
            "interval_start",
            "interval_end",
            "evidence_source",
            "evidence_ref",
            "captured_at",
            "observed_at",
            "decision_rule",
        ):
            assert key in as_dict

    def test_pit_check(self):
        row = status_ev("Break", S - 60)
        assert row.is_pit(DT) is True
        assert row.is_pit(S - 61) is False  # observed_at > decision_time

    def test_provenance_and_coverage(self):
        row = status_ev("Break", S - 60)
        assert row.has_provenance() is True
        assert ev(EVIDENCE_SOURCE_CANDLE, observed_at=S, ref="").has_provenance() is False
        covering = ev(
            EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            observed_at=S - 60,
            interval_start=S - 600,
            interval_end=S + 3600,
        )
        assert covering.covers(IV) is True
        # an evidence row whose claimed coverage is narrower than the
        # interval does not cover it
        narrow = status_ev("Break", S - 60, interval=Interval(S, S + 600))
        assert narrow.covers(IV) is False


# ===========================================================================
# Rule 1 — VERIFIED_NON_TRADING evidence sufficiency (REM-05 §2)
# ===========================================================================


class TestVerifiedNonTradingRules:
    def test_single_status_snapshot_is_not_sufficient(self):
        # G-08: a lone instruments-info.status snapshot NEVER proves a pause
        state = decide([status_ev("Break", S - 60)])
        assert state == "UNKNOWN"
        assert state in protocol.SESSION_STATES

    def test_two_bracketing_pit_snapshots_verify_pause(self):
        evidence = [
            status_ev("Break", S - 60, ref="snap-before", interval=IV),
            status_ev("Closed", S + 3600, ref="snap-after", interval=IV),
        ]
        detailed = ContractSessionAvailability.decide_detailed(
            IV, evidence, decision_time=DT, contract=CONTRACT
        )
        assert detailed.state == "VERIFIED_NON_TRADING"
        assert detailed.decision_rule == "23§4.1(ii)"
        assert len(detailed.evidence) == 2  # durable evidence rows recorded

    def test_bracketing_with_contradicting_candle_stays_unknown(self):
        # G-08 false-VERIFIED_NON_TRADING must be impossible
        evidence = [
            status_ev("Break", S - 60, ref="snap-before"),
            status_ev("Break", S + 3600, ref="snap-after"),
            ev(
                EVIDENCE_SOURCE_CANDLE,
                observed_at=S + 1800,
                volume=42.0,
                ref="candle-1m",
            ),
        ]
        assert decide(evidence) == "UNKNOWN"

    def test_bracketing_with_contradicting_fresh_ticker_stays_unknown(self):
        evidence = [
            status_ev("Break", S - 60, ref="snap-before"),
            status_ev("Break", S + 3600, ref="snap-after"),
            ev(
                EVIDENCE_SOURCE_TICKER,
                observed_at=S + 3590,
                price=2400.5,
                ref="ticker-live",
            ),
        ]
        assert decide(evidence) == "UNKNOWN"

    def test_halt_announcement_verifies_pause(self):
        row = ev(
            EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            observed_at=S - 300,
            interval_start=S,
            interval_end=S + 3600,
            ref="bybit-announcement-42",
            provenance={"url": "https://example.invalid/announcement/42"},
        )
        detailed = ContractSessionAvailability.decide_detailed(
            IV, [row], decision_time=DT, contract=CONTRACT
        )
        assert detailed.state == "VERIFIED_NON_TRADING"
        assert detailed.decision_rule == "23§4.1(i)"

    def test_halt_without_provenance_is_not_credible(self):
        row = ev(
            EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            observed_at=S - 300,
            interval_start=S,
            interval_end=S + 3600,
            ref="",
        )
        assert decide([row]) == "UNKNOWN"

    def test_halt_not_covering_interval_is_not_sufficient(self):
        row = ev(
            EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            observed_at=S - 300,
            interval_start=S + 600,
            interval_end=S + 3600,
            ref="bybit-announcement-42",
        )
        assert decide([row]) == "UNKNOWN"

    def test_halt_with_contradicting_trade_is_unknown(self):
        row = ev(
            EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            observed_at=S - 300,
            interval_start=S,
            interval_end=S + 3600,
            ref="bybit-announcement-42",
        )
        trade = ev(
            EVIDENCE_SOURCE_CANDLE, observed_at=S + 1200, volume=5.0, ref="c1"
        )
        assert decide([row, trade]) == "UNKNOWN"

    def test_pre_launch_verifies_pause(self):
        row = ev(
            EVIDENCE_SOURCE_PRE_LAUNCH,
            observed_at=S - 300,
            ref="instruments-info-launch",
            launch_time=S + 7200,
        )
        detailed = ContractSessionAvailability.decide_detailed(
            IV, [row], decision_time=DT, contract=CONTRACT
        )
        assert detailed.state == "VERIFIED_NON_TRADING"
        assert detailed.decision_rule == "23§4.1(iii)"

    def test_pre_launch_after_launch_time_is_not_a_pause(self):
        row = ev(
            EVIDENCE_SOURCE_PRE_LAUNCH,
            observed_at=S - 300,
            ref="instruments-info-launch",
            launch_time=S + 1800,  # launches mid-interval
        )
        assert decide([row]) == "UNKNOWN"

    def test_count_of_sources_is_not_credibility(self):
        # many weak sources (hints + zero-volume bars + stale ticks) must
        # NEVER compose into VERIFIED_NON_TRADING (REM-05 §2)
        evidence = [
            ev(EVIDENCE_SOURCE_CALENDAR_HINT, observed_at=S - 10, ref="cal-us"),
            ev(EVIDENCE_SOURCE_CALENDAR_HINT, observed_at=S - 20, ref="cal-kr"),
            ev(EVIDENCE_SOURCE_CANDLE, observed_at=S + 600, volume=0.0, ref="c1"),
            ev(EVIDENCE_SOURCE_CANDLE, observed_at=S + 1200, volume=0.0, ref="c2"),
            ev(
                EVIDENCE_SOURCE_TICKER,
                observed_at=S + 1800,
                price=1.0,
                ref="t-stale",
            ),
        ]
        state = decide(evidence)
        assert state == "UNKNOWN"
        assert state != "VERIFIED_NON_TRADING"


# ===========================================================================
# Rule 2 / 6 — TRADING_AVAILABLE and stale last price
# ===========================================================================


class TestTradingAvailableAndStalePrice:
    def test_fresh_status_and_fresh_price(self):
        evidence = [
            status_ev("Trading", S + 3500, ref="snap-trading"),
            ev(
                EVIDENCE_SOURCE_TICKER,
                observed_at=S + 3590,
                price=2400.1,
                ref="ticker-live",
            ),
        ]
        detailed = ContractSessionAvailability.decide_detailed(
            IV, evidence, decision_time=DT, contract=CONTRACT
        )
        assert detailed.state == "TRADING_AVAILABLE"
        assert detailed.decision_rule == "23§4.2"

    def test_stale_last_price_is_never_an_observation(self):
        # rule 6: stale price neither proves availability nor a pause
        evidence = [
            status_ev("Trading", S + 3500, ref="snap-trading"),
            ev(
                EVIDENCE_SOURCE_TICKER,
                observed_at=S + 3000,
                price=2400.1,
                ref="ticker-stale",
            ),
        ]
        assert decide(evidence) == "UNKNOWN"

    def test_stale_price_does_not_contradict_a_verified_pause(self):
        evidence = [
            status_ev("Break", S - 60, ref="snap-before"),
            status_ev("Break", S + 3600, ref="snap-after"),
            ev(
                EVIDENCE_SOURCE_TICKER,
                observed_at=S + 1800,
                price=2400.1,
                ref="ticker-stale",
            ),
        ]
        assert decide(evidence) == "VERIFIED_NON_TRADING"

    def test_zero_volume_candle_is_not_a_trading_observation(self):
        evidence = [
            status_ev("Trading", S + 3500, ref="snap-trading"),
            ev(EVIDENCE_SOURCE_CANDLE, observed_at=S + 3500, volume=0.0, ref="c0"),
        ]
        assert decide(evidence) == "UNKNOWN"

    def test_is_session_observation_helper(self):
        assert (
            is_session_observation(observed_at=DT - 10, price=1.0, decision_time=DT)
            is True
        )
        assert (
            is_session_observation(
                observed_at=DT - MARK_AGE_LIMIT_S - 1, price=1.0, decision_time=DT
            )
            is False
        )
        assert is_session_observation(observed_at=DT, price=None, decision_time=DT) is False
        assert is_session_observation(observed_at=DT, price=0.0, decision_time=DT) is False
        assert STATUS_FRESHNESS_MAX_S > MARK_AGE_LIMIT_S


# ===========================================================================
# Rules 4/5 — missing candles, zero-volume bars (never a pause)
# ===========================================================================


class TestMissingCandlesAndZeroVolume:
    def test_missing_candles_alone_are_never_a_pause(self):
        # no evidence at all (data gap only) -> UNKNOWN, never a pause
        assert decide([]) == "UNKNOWN"

    def test_missing_candles_with_trading_status_fail_closed(self):
        evidence = [status_ev("Trading", S + 3500, ref="snap-trading")]
        assert decide(evidence) == "UNKNOWN"  # rule 4: no price observation

    def test_zero_volume_bar_is_touch_but_never_fill(self):
        bar = Candle(open_time=S, volume=0.0)
        assert touch_eligible(bar) is True
        assert fill_eligible(bar) is False
        assert fill_eligible(Candle(open_time=S, volume=1.0)) is True

    def test_zero_volume_bars_do_not_break_coverage(self):
        grid = [S + 60 * i for i in range(10)]
        candles = [Candle(open_time=ts, volume=0.0) for ts in grid]
        assert CandleCoverage.classify(candles, grid) == "COMPLETE"


# ===========================================================================
# Fail-closed semantics / PIT gate (G-07, G-15)
# ===========================================================================


class TestFailClosed:
    def test_empty_evidence_is_unknown(self):
        assert decide([]) == "UNKNOWN"

    def test_non_pit_evidence_cannot_verify(self):
        row = ev(
            EVIDENCE_SOURCE_HALT_ANNOUNCEMENT,
            observed_at=DT + 1,  # observed AFTER the decision
            interval_start=S,
            interval_end=S + 3600,
            ref="bybit-announcement-42",
        )
        assert decide([row], decision_time=DT) == "UNKNOWN"

    def test_decision_time_pit_gate_on_bracketing_snapshots(self):
        evidence = [
            status_ev("Break", S - 60, ref="snap-before"),
            status_ev("Break", S + 3600, ref="snap-after"),
        ]
        # decision taken before the second snapshot exists -> fail-closed
        assert decide(evidence, decision_time=S + 3599) == "UNKNOWN"
        assert decide(evidence, decision_time=S + 3600) == "VERIFIED_NON_TRADING"

    def test_ambiguous_contract_evidence_fails_closed(self):
        a = status_ev("Break", S - 60, contract="XAUUSDT")
        b = status_ev("Break", S + 3600, contract="XAGUSDT")
        detailed = ContractSessionAvailability.decide_detailed(
            IV, [a, b], decision_time=DT
        )
        assert detailed.state == "UNKNOWN"

    def test_mismatched_contract_rows_are_ignored(self):
        evidence = [
            status_ev("Break", S - 60, contract="XAGUSDT"),
            status_ev("Break", S + 3600, contract="XAGUSDT"),
        ]
        assert decide(evidence, contract="XAUUSDT") == "UNKNOWN"

    def test_missing_provenance_is_fail_closed(self):
        evidence = [
            status_ev("Break", S - 60, ref=""),
            status_ev("Break", S + 3600, ref=""),
        ]
        assert decide(evidence) == "UNKNOWN"

    def test_stale_trading_status_snapshot_fails_closed(self):
        evidence = [
            status_ev("Trading", DT - STATUS_FRESHNESS_MAX_S - 1, ref="snap-old"),
            ev(EVIDENCE_SOURCE_TICKER, observed_at=DT - 1, price=1.0, ref="t"),
        ]
        assert decide(evidence) == "UNKNOWN"


# ===========================================================================
# Candle coverage (a data gap is never a session) — G-02/G-05/G-15
# ===========================================================================


class TestCandleCoverage:
    GRID = [S + 60 * i for i in range(60)]  # 60 minutes

    def _candles(self, skip=()):
        return [
            Candle(open_time=ts, volume=1.0)
            for ts in self.GRID
            if ts not in set(skip)
        ]

    def test_complete(self):
        assert CandleCoverage.classify(self._candles(), self.GRID) == "COMPLETE"

    def test_temporary_gap_at_30_minute_threshold(self):
        skip = self.GRID[10:40]  # 30 missing bars = 1800 s
        gaps = CandleCoverage.gaps(self._candles(skip), self.GRID)
        assert len(gaps) == 1
        assert gaps[0].duration_s == protocol.GAP_TEMPORARY_THRESHOLD_S
        assert gaps[0].state == "TEMPORARY"
        assert CandleCoverage.classify(self._candles(skip), self.GRID) == "TEMPORARY"

    def test_unresolved_gap_above_threshold(self):
        skip = self.GRID[10:41]  # 31 missing bars = 1860 s
        gaps = CandleCoverage.gaps(self._candles(skip), self.GRID)
        assert gaps[0].duration_s > protocol.GAP_TEMPORARY_THRESHOLD_S
        assert gaps[0].state == "UNRESOLVED"
        assert CandleCoverage.classify(self._candles(skip), self.GRID) == "UNRESOLVED"

    def test_recovery_of_missing_history_is_recovered(self):
        skip = self.GRID[10:40]
        prior = CandleCoverage.classify(self._candles(skip), self.GRID)
        assert prior in ("TEMPORARY", "UNRESOLVED")
        # late bars arrive -> the gap is re-evaluated as RECOVERED (rule 7)
        assert (
            CandleCoverage.classify(self._candles(), self.GRID, previous=prior)
            == "RECOVERED"
        )

    def test_recovery_from_unresolved(self):
        assert (
            CandleCoverage.classify(self._candles(), self.GRID, previous="UNRESOLVED")
            == "RECOVERED"
        )
        assert CandleCoverage.classify(self._candles(), self.GRID, previous="COMPLETE") == "COMPLETE"

    def test_worst_gap_wins(self):
        skip = self.GRID[5:20] + self.GRID[25:60]  # 15 bars + 35 bars
        gaps = CandleCoverage.gaps(self._candles(skip), self.GRID)
        assert len(gaps) == 2
        assert gaps[0].state == "TEMPORARY"
        assert gaps[1].state == "UNRESOLVED"
        assert CandleCoverage.classify(self._candles(skip), self.GRID) == "UNRESOLVED"

    def test_gap_state_mapping_matches_session_contract(self):
        # 23 §7: TEMPORARY <-> TEMPORARY_DATA_GAP, UNRESOLVED <-> ...
        assert "COMPLETE" in protocol.COVERAGE_STATES
        assert "TEMPORARY" in protocol.COVERAGE_STATES
        assert "UNRESOLVED" in protocol.COVERAGE_STATES
        assert "RECOVERED" in protocol.COVERAGE_STATES

    def test_resolution_guard_rule_7(self):
        assert (
            CandleCoverage.resolve("UNRESOLVED", recovered=True) == "RECOVERED"
        )
        assert (
            CandleCoverage.resolve("UNRESOLVED", verified_non_trading=True)
            == "VERIFIED_NON_TRADING"
        )
        assert CandleCoverage.resolve("UNRESOLVED") == "UNRESOLVED"

    def test_gap_dataclass_shape(self):
        gap = CoverageGap(start=S, end=S + 60, missing_bars=1, duration_s=60, state="TEMPORARY")
        assert gap.state == "TEMPORARY"

    def test_tuple_candles_supported(self):
        grid = [S, S + 60, S + 120]
        assert CandleCoverage.classify([(S, 1.0), (S + 60, 1.0), (S + 120, 1.0)], grid) == "COMPLETE"
        assert CandleCoverage.classify([(S, 1.0), (S + 120, 1.0)], grid) == "TEMPORARY"


# ===========================================================================
# InstrumentLifecycle (independent model — 23 §6)
# ===========================================================================


class TestInstrumentLifecycle:
    def _snap(self, **kw):
        defaults = dict(
            instrument_id="id-1",
            symbol="SKHYNIXUSDT",
            observed_at=S,
            launch_time=S - 86_400,
        )
        defaults.update(kw)
        return LifecycleSnapshot(**defaults)

    def test_is_pre_listing(self):
        future = self._snap(launch_time=S + 100)
        assert InstrumentLifecycle.is_pre_listing(future, S) is True
        assert InstrumentLifecycle.is_pre_listing(future, S + 100) is False
        assert InstrumentLifecycle.is_pre_listing(self._snap(is_pre_listing=True), S) is True

    def test_is_delisted(self):
        assert InstrumentLifecycle.is_delisted(self._snap(delisted=True)) is True
        assert InstrumentLifecycle.is_delisted(self._snap(status="Closed")) is True
        assert InstrumentLifecycle.is_delisted(self._snap(status="Trading")) is False

    def test_state_at(self):
        assert InstrumentLifecycle.state_at(self._snap(launch_time=S + 100), S) == "PRE_LISTING"
        assert InstrumentLifecycle.state_at(self._snap(), S) == "ACTIVE"
        assert InstrumentLifecycle.state_at(self._snap(delisted=True), S) == "DELISTED"
        assert (
            InstrumentLifecycle.state_at(self._snap(launch_time=None, status=None), S)
            == "UNKNOWN"
        )

    def test_rename_creates_new_identity_never_merged(self):
        ren = InstrumentLifecycle.rename("SKHYNIXUSDT", "SKHYUSDT", at_time=S)
        assert ren.new_instrument_id != ren.old_instrument_id
        assert ren.same_contract is False
        assert ren.merged is False
        assert ren.effective_from == S

    def test_rename_validation(self):
        with pytest.raises(ValueError):
            InstrumentLifecycle.rename("AUSDT", "AUSDT", at_time=S)
        with pytest.raises(ValueError):
            InstrumentLifecycle.rename("", "B", at_time=S)
