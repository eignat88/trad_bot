"""Issue #373 — cross-module integration adapter tests.

Verifies the two runtime seams:
* ``AdmissionEngineAdapter`` bridges ms-based runtime signals to the
  seconds-based ``admission.AdmissionEngine`` and preserves R16 FIFO order
  and the preserved-capacity TTL semantics;
* ``FundingEngineAdapter`` dispatches due obligations per position with the
  ``(position_key, funding_timestamp)`` business key and keeps unknown rates
  UNRESOLVED (never zero).
"""
from __future__ import annotations

from dataclasses import dataclass

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (
    admission as ad,
    funding as fu,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.integration import (
    AdmissionEngineAdapter,
    FundingEngineAdapter,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.runtime import (
    SourceEventRecord,
)


def _classification():
    return ad.Classification(
        symbol="SYMUSDT",
        instrument_id="SYMUSDT",
        result="EQUITY",
        admission="ALLOWED",
        provenance={},
        observed_at=0,
        decision_time=0,
        reason="t",
        delisted=False,
        spec_fingerprint="x",
    )


def _signal(key: str, signal_time_ms: int) -> SourceEventRecord:
    return SourceEventRecord(
        source_event_key=key,
        symbol="SYMUSDT",
        instrument_id="SYMUSDT",
        instrument_class="EQUITY",
        signal_time_ms=signal_time_ms,
        available_at_ms=signal_time_ms,
        variant="B",
    )


class TestAdmissionEngineAdapter:
    def test_ms_to_seconds_conversion_and_fifo_order(self):
        engine = ad.AdmissionEngine("B")

        def builder(signal, *, now_ms, capacity_available):
            return ad.AdmissionContext(
                decision_time=now_ms // 1000,
                classification=_classification(),
                session_state="TRADING_AVAILABLE",
                source_health="SOURCE_HEALTHY",
                market_data=ad.MarketDataStatus(),
                open_positions=0 if capacity_available else 12,
                open_symbols=set(),
                last_confirmed_entry_times={},
            )

        adapter = AdmissionEngineAdapter(engine, context_builder=builder)
        # deliberately out of order: FIFO over (signal_time, key) must apply
        signals = [
            _signal("b" * 64, 2_000_000),
            _signal("a" * 64, 1_000_000),
        ]
        decisions = adapter.evaluate(signals, now_ms=1_100_000)
        assert [d.signal.source_event_key[0] for d in decisions] == ["a", "b"]

    def test_capacity_pending_then_ttl_preserves_reason(self):
        engine = ad.AdmissionEngine("B")

        def builder(signal, *, now_ms, capacity_available):
            return ad.AdmissionContext(
                decision_time=now_ms // 1000,
                classification=_classification(),
                session_state="TRADING_AVAILABLE",
                source_health="SOURCE_HEALTHY",
                market_data=ad.MarketDataStatus(),
                open_positions=12,
                open_symbols=set(),
                last_confirmed_entry_times={},
            )

        adapter = AdmissionEngineAdapter(engine, context_builder=builder)
        sig = _signal("c" * 64, 1_000_000)  # signal_time = 1000 s
        d1 = adapter.evaluate([sig], now_ms=1_600_000)[0]  # decision 1600 s, TTL 7200 s
        assert d1.outcome == "PENDING"  # capacity pending is non-terminal
        d2 = adapter.evaluate([sig], now_ms=1_000_000 + 7_201_000)[0]
        assert d2.outcome == "REJECTED_TTL_EXPIRED"
        assert any("CAPACITY" in r for r in d2.preserved_reasons), d2.preserved_reasons


class _MemStore:
    def __init__(self):
        self.obl = {}
        self.posted = {}

    def save_obligation(self, o):
        self.obl[(o.position_key, o.funding_timestamp)] = o

    def get_obligation(self, pk, ts):
        return self.obl.get((pk, ts))

    def post_funding_settlement(self, obligation):
        key = (obligation.position_key, obligation.funding_timestamp)
        if key in self.posted:
            return fu.ALREADY_POSTED
        self.posted[key] = obligation
        return fu.POSTED


class _RP:
    def get_rate(self, instrument_id, ts):
        if ts == 7_200_000:
            return fu.RateObservation(
                rate=0.0001,
                observed_at_ms=7_200_000,
                source="test",
                funding_timestamp_ms=7_200_000,
            )
        return None


@dataclass
class _Pos:
    position_key: str
    instrument_id: str
    entered_at_ms: int
    instrument_class: str
    entry_notional: float


class TestFundingEngineAdapter:
    def test_due_obligations_settle_with_business_key(self):
        store = _MemStore()
        engine = fu.FundingEngine(_RP(), store, now_ms=lambda: 20_000_000)
        adapter = FundingEngineAdapter(engine)
        pos = _Pos("pkA", "SYMUSDT", 3_600_000, "EQUITY", 5000.0)
        results = adapter.settle_due([pos], [7_200_000, 10_800_000], 20_000_000)
        # 7 200 000 has a rate -> POSTED; 10 800 000 unknown -> never settled
        assert results == [fu.POSTED]
        settled = store.posted.get(("pkA", 7_200_000))
        assert settled is not None and abs(settled.amount - 0.5) < 1e-12
        unresolved = store.obl.get(("pkA", 10_800_000))
        assert unresolved is not None
        assert unresolved.status == "UNRESOLVED" and unresolved.amount is None

    def test_idempotent_replay(self):
        store = _MemStore()
        engine = fu.FundingEngine(_RP(), store, now_ms=lambda: 20_000_000)
        adapter = FundingEngineAdapter(engine)
        pos = _Pos("pkA", "SYMUSDT", 3_600_000, "EQUITY", 5000.0)
        adapter.settle_due([pos], [7_200_000], 20_000_000)
        results = adapter.settle_due([pos], [7_200_000], 20_000_001)
        assert results == [fu.ALREADY_POSTED]
        assert len(store.posted) == 1
