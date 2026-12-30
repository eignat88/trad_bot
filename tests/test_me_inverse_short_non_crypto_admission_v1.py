"""Issue #373 — A/B/C/D admission engine tests.

Scope: app/research/me_inverse_short_non_crypto_prospective_oos_v1/admission.py
Coverage: every protocol.ADMISSION_STATES outcome, gate order, the TTL-preserve
capacity-blocking semantics (R16 EXPIRED/ENTRY_TTL), cooldown from confirmed
entry, per-variant independence, deterministic FIFO ordering, duplicate
protection via admission_decision_key idempotency, capacity pending handling.
Research-only: no PostgreSQL, no Bybit API, no network.
"""
from __future__ import annotations

import pytest

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import identity, protocol
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.admission import (
    GATE_ADMITTED,
    GATE_CAPACITY,
    GATE_COOLDOWN,
    GATE_DUPLICATE,
    GATE_INSTRUMENT,
    GATE_MARKET_DATA,
    GATE_SESSION,
    GATE_SOURCE,
    GATE_SYMBOL,
    GATE_TTL,
    GATES_IN_ORDER,
    OUTCOME_NOT_EVALUATED,
    OUTCOME_PASS,
    OUTCOME_REJECT,
    STATE_ADMITTED,
    STATE_CAPACITY_PENDING,
    STATE_COOLDOWN,
    STATE_DUPLICATE,
    STATE_INCOMPLETE_MARKET_DATA,
    STATE_INSTRUMENT_NOT_ELIGIBLE,
    STATE_SOURCE_UNAVAILABLE,
    STATE_SYMBOL_OPEN,
    STATE_TTL_EXPIRED,
    STATE_TRADING_PAUSE,
    AdmissionContext,
    AdmissionEngine,
    AdmissionEvent,
    GateTrace,
    InMemoryDecisionStore,
    MarketDataStatus,
    is_terminal,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.classification import (
    Classification,
    instrument_identity,
)

T0 = 1_800_000_000


def event(seed="evt-1", *, symbol="AAPLUSDT", signal_time=T0 - 100, direction="SHORT"):
    return AdmissionEvent(
        source_event_key=identity.sha256_hex(seed),
        symbol=symbol,
        signal_time=signal_time,
        direction=direction,
    )


def classification(
    result="EQUITY",
    *,
    admission=None,
    delisted=False,
    symbol="AAPLUSDT",
    reason="CLASS_TOKEN:stock@symbol_type",
):
    return Classification(
        symbol=symbol,
        instrument_id=instrument_identity(symbol),
        result=result,
        admission=admission or protocol.CLASS_ADMISSION[result],
        provenance={},
        observed_at=T0 - 3600,
        decision_time=T0,
        reason=reason,
        delisted=delisted,
        spec_fingerprint="fp",
    )


def context(decision_time=T0, **overrides):
    defaults = dict(
        decision_time=decision_time,
        classification=classification(),
        session_state=protocol.SESSION_STATES[0],  # TRADING_AVAILABLE
        source_health=protocol.SOURCE_HEALTHY,
        market_data=MarketDataStatus(
            required_candles_present=True,
            entry_price=100.0,
            price_observed_at=decision_time - 5,
        ),
        open_positions=0,
        open_symbols=frozenset(),
        last_confirmed_entry_times={},
    )
    defaults.update(overrides)
    return AdmissionContext(**defaults)


# ===========================================================================
# Happy path + gate order + state vocabulary
# ===========================================================================


class TestHappyPath:
    def test_all_gates_pass(self):
        engine = AdmissionEngine("A")
        decision = engine.process(event(), context())
        assert decision.state == STATE_ADMITTED == protocol.ADMISSION_STATES[1]
        assert decision.gate == GATE_ADMITTED
        assert decision.terminal is True
        assert decision.attempt_no == 1
        assert decision.decision_key == identity.admission_decision_key(
            identity.sha256_hex("evt-1"), "A"
        )
        assert decision.state in protocol.ADMISSION_STATES

    def test_gate_trace_records_every_gate_in_order(self):
        engine = AdmissionEngine("A")
        decision = engine.process(event(), context())
        trace = decision.gate_trace
        assert len(trace) == len(GATES_IN_ORDER) + 1  # + ALL_GATES_PASSED
        assert [t.gate for t in trace][: len(GATES_IN_ORDER)] == list(GATES_IN_ORDER)
        assert all(t.outcome == OUTCOME_PASS for t in trace[:-1])
        assert trace[-1].gate == GATE_ADMITTED

    def test_rejection_trace_marks_skipped_gates(self):
        engine = AdmissionEngine("A")
        # TTL expires -> gates 1-3 PASS, TTL REJECT, rest NOT_EVALUATED
        decision = engine.process(event(signal_time=T0 - protocol.ADMISSION_TTL_S - 1), context())
        assert decision.state == STATE_TTL_EXPIRED
        trace = {t.gate: t for t in decision.gate_trace}
        assert trace[GATE_INSTRUMENT].outcome == OUTCOME_PASS
        assert trace[GATE_SESSION].outcome == OUTCOME_PASS
        assert trace[GATE_SOURCE].outcome == OUTCOME_PASS
        assert trace[GATE_TTL].outcome == OUTCOME_REJECT
        assert trace[GATE_CAPACITY].outcome == OUTCOME_NOT_EVALUATED
        assert trace[GATE_MARKET_DATA].outcome == OUTCOME_NOT_EVALUATED

    def test_variant_validation(self):
        with pytest.raises(ValueError):
            AdmissionEngine("Z")
        assert AdmissionEngine("D").variant == "D"


# ===========================================================================
# Gate 1 — instrument eligibility (CLASS_ADMISSION, SHORT only, delisting)
# ===========================================================================


class TestInstrumentEligibility:
    @pytest.mark.parametrize(
        "result,expected_state",
        [
            ("EQUITY", STATE_ADMITTED),
            ("ETF", STATE_ADMITTED),
            ("COMMODITY", STATE_ADMITTED),
            ("CRYPTO_PROXY", STATE_INSTRUMENT_NOT_ELIGIBLE),
            ("UNKNOWN", STATE_INSTRUMENT_NOT_ELIGIBLE),
        ],
    )
    def test_class_admission_table(self, result, expected_state):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(), context(classification=classification(result))
        )
        assert decision.state == expected_state
        if expected_state != STATE_ADMITTED:
            assert decision.gate == GATE_INSTRUMENT

    def test_direction_must_be_short(self):
        engine = AdmissionEngine("A")
        decision = engine.process(event(direction="LONG"), context())
        assert decision.state == STATE_INSTRUMENT_NOT_ELIGIBLE
        assert "DIRECTION_NOT_SHORT" in decision.reason

    def test_delisted_instrument_rejected(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(),
            context(classification=classification("EQUITY", delisted=True)),
        )
        assert decision.state == STATE_INSTRUMENT_NOT_ELIGIBLE
        assert "INSTRUMENT_DELISTED" in decision.reason


# ===========================================================================
# Gate 2 — trading session (documented UNKNOWN semantics)
# ===========================================================================


class TestTradingSessionGate:
    def test_verified_non_trading_is_pause(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(), context(session_state=protocol.SESSION_STATES[1])
        )
        assert decision.state == STATE_TRADING_PAUSE == "REJECTED_TRADING_PAUSE"
        assert decision.gate == GATE_SESSION

    def test_unknown_session_is_fail_closed_incomplete_market_data(self):
        # CHOSEN SEMANTICS: UNKNOWN session = fail-closed, but ONLY
        # VERIFIED_NON_TRADING may claim a trading pause.
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(), context(session_state=protocol.SESSION_STATES[2])
        )
        assert decision.state == STATE_INCOMPLETE_MARKET_DATA
        assert decision.state == "REJECTED_INCOMPLETE_MARKET_DATA"
        assert decision.gate == GATE_SESSION
        assert decision.state != STATE_TRADING_PAUSE

    def test_unrecognised_session_state_fails_closed(self):
        engine = AdmissionEngine("A")
        decision = engine.process(event(), context(session_state="SOMETHING_ELSE"))
        assert decision.state == STATE_INCOMPLETE_MARKET_DATA


# ===========================================================================
# Gate 3 — source health
# ===========================================================================


class TestSourceHealthGate:
    @pytest.mark.parametrize("health", sorted(protocol.SOURCE_HEALTH_STATES))
    def test_only_permitted_source_states_admit(self, health):
        engine = AdmissionEngine("A")
        decision = engine.process(event(), context(source_health=health))
        if health in protocol.ADMISSION_PERMITTED_SOURCE_STATES:
            assert decision.state == STATE_ADMITTED
        else:
            assert decision.state == STATE_SOURCE_UNAVAILABLE
            assert decision.gate == GATE_SOURCE


# ===========================================================================
# Gate 4 — TTL + R16 capacity-reason preservation
# ===========================================================================


class TestTtlGate:
    def test_ttl_expired(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(signal_time=T0 - protocol.ADMISSION_TTL_S - 1), context()
        )
        assert decision.state == STATE_TTL_EXPIRED
        assert decision.gate == GATE_TTL
        assert decision.terminal is True

    def test_ttl_boundary_not_expired_at_exact_expiry(self):
        # work order: expired iff signal_time + ADMISSION_TTL_S < decision_time
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(signal_time=T0 - protocol.ADMISSION_TTL_S), context()
        )
        assert decision.state == STATE_ADMITTED

    def test_ttl_preserves_preceding_capacity_blocking_reason(self):
        # R16 semantics: a signal that first hit REJECTED_CAPACITY_PENDING and
        # later TTLs out must carry the ORIGINAL capacity-blocking reason in
        # the recorded final state.
        engine = AdmissionEngine("A")
        ev = event("evt-cap", signal_time=T0 - 100)

        first = engine.process(ev, context(T0, open_positions=protocol.MAX_OPEN_POSITIONS))
        assert first.state == STATE_CAPACITY_PENDING
        assert first.terminal is False
        assert "CAPACITY_BLOCKED" in first.reason

        # capacity frees up, but the TTL has now expired
        later = context(T0 + protocol.ADMISSION_TTL_S, open_positions=0)
        final = engine.process(ev, later)
        assert final.state == STATE_TTL_EXPIRED
        assert final.attempt_no == 2
        assert final.preserved_reason == first.reason
        assert "preserved_capacity_blocking_reason" in final.reason
        assert first.reason in final.reason  # the original reason is carried
        assert final.terminal is True

    def test_ttl_without_capacity_history_has_no_preserved_reason(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(signal_time=T0 - protocol.ADMISSION_TTL_S - 1), context()
        )
        assert decision.state == STATE_TTL_EXPIRED
        assert decision.preserved_reason is None

    def test_capacity_reason_is_first_capacity_blocking_reason(self):
        engine = AdmissionEngine("A")
        ev = event("evt-cap2", signal_time=T0 - 200)
        first = engine.process(ev, context(T0, open_positions=12))
        second = engine.process(ev, context(T0 + 10, open_positions=12))
        assert second.state == STATE_CAPACITY_PENDING
        final = engine.process(ev, context(T0 + protocol.ADMISSION_TTL_S + 100, open_positions=0))
        assert final.state == STATE_TTL_EXPIRED
        assert final.preserved_reason == first.reason


# ===========================================================================
# Gates 5-7 — capacity, one position per symbol, cooldown
# ===========================================================================


class TestCapacityAndSymbolAndCooldown:
    def test_capacity_pending_is_non_terminal_and_retried(self):
        engine = AdmissionEngine("A")
        ev = event("evt-cap3", signal_time=T0 - 50)
        first = engine.process(ev, context(T0, open_positions=protocol.MAX_OPEN_POSITIONS))
        assert first.state == STATE_CAPACITY_PENDING
        assert first.gate == GATE_CAPACITY
        assert is_terminal(first.state) is False
        # retried next cycle with a growing attempt number
        second = engine.process(ev, context(T0 + 10, open_positions=protocol.MAX_OPEN_POSITIONS - 1))
        assert second.state == STATE_ADMITTED
        assert second.attempt_no == 2
        assert len(engine.attempts(ev.source_event_key)) == 2

    def test_one_position_per_symbol(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(), context(open_symbols=frozenset({"AAPLUSDT"}))
        )
        assert decision.state == STATE_SYMBOL_OPEN
        assert decision.gate == GATE_SYMBOL

    def test_cooldown_from_confirmed_entry(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(),
            context(
                last_confirmed_entry_times={"AAPLUSDT": T0 - protocol.COOLDOWN_S + 1}
            ),
        )
        assert decision.state == STATE_COOLDOWN
        assert decision.gate == GATE_COOLDOWN

    def test_cooldown_boundary_exactly_12h_allows(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(),
            context(
                last_confirmed_entry_times={"AAPLUSDT": T0 - protocol.COOLDOWN_S}
            ),
        )
        assert decision.state == STATE_ADMITTED

    def test_cooldown_is_per_symbol(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(symbol="NVDAUSDT"),
            context(
                last_confirmed_entry_times={"AAPLUSDT": T0 - 10},
                classification=classification(symbol="NVDAUSDT"),
            ),
        )
        assert decision.state == STATE_ADMITTED


# ===========================================================================
# Gate 8 — duplicate protection (idempotency) + 07 §5 terminal protection
# ===========================================================================


class TestDuplicateProtection:
    def test_redelivery_after_terminal_is_duplicate(self):
        engine = AdmissionEngine("A")
        ev = event("evt-dup")
        first = engine.process(ev, context())
        assert first.state == STATE_ADMITTED
        second = engine.process(ev, context())
        assert second.state == STATE_DUPLICATE
        assert second.gate == GATE_DUPLICATE
        assert second.attempt_no == first.attempt_no  # attempt_no must not grow
        assert len(engine.attempts(ev.source_event_key)) == 1

    def test_duplicate_via_store_terminal_decision(self):
        store = InMemoryDecisionStore()
        key_event = event("evt-store")
        seeded = AdmissionEngine("A", store=store).process(key_event, context())
        assert seeded.state == STATE_ADMITTED
        # a "restarted" engine with the same store must not reprocess
        fresh = AdmissionEngine("A", store=store)
        decision = fresh.process(key_event, context())
        assert decision.state == STATE_DUPLICATE
        assert decision.gate == GATE_DUPLICATE

    def test_decision_key_idempotency_shape(self):
        engine = AdmissionEngine("B")
        ev = event("evt-key")
        decision = engine.process(ev, context())
        assert decision.decision_key == identity.admission_decision_key(
            ev.source_event_key, "B"
        )

    def test_capacity_pending_is_not_a_duplicate(self):
        store = InMemoryDecisionStore()
        engine = AdmissionEngine("A", store=store)
        ev = event("evt-cap4", signal_time=T0 - 50)
        first = engine.process(ev, context(T0, open_positions=12))
        assert first.state == STATE_CAPACITY_PENDING
        second = engine.process(ev, context(T0 + 1, open_positions=11))
        assert second.state == STATE_ADMITTED  # not REJECTED_DUPLICATE


# ===========================================================================
# Gate 9 — market data completeness
# ===========================================================================


class TestMarketDataCompleteness:
    def test_missing_market_data(self):
        engine = AdmissionEngine("A")
        decision = engine.process(event(), context(market_data=None))
        assert decision.state == STATE_INCOMPLETE_MARKET_DATA
        assert decision.gate == GATE_MARKET_DATA

    def test_missing_required_candles(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(),
            context(
                market_data=MarketDataStatus(
                    required_candles_present=False, entry_price=100.0, price_observed_at=T0
                )
            ),
        )
        assert decision.state == STATE_INCOMPLETE_MARKET_DATA

    def test_stale_price_is_incomplete(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(),
            context(
                market_data=MarketDataStatus(
                    required_candles_present=True,
                    entry_price=100.0,
                    price_observed_at=T0 - 121,
                )
            ),
        )
        assert decision.state == STATE_INCOMPLETE_MARKET_DATA

    def test_future_price_is_rejected(self):
        engine = AdmissionEngine("A")
        decision = engine.process(
            event(),
            context(
                market_data=MarketDataStatus(
                    required_candles_present=True,
                    entry_price=100.0,
                    price_observed_at=T0 + 10,
                )
            ),
        )
        assert decision.state == STATE_INCOMPLETE_MARKET_DATA


# ===========================================================================
# Per-variant independence + deterministic ordering
# ===========================================================================


class TestVariantIndependenceAndOrdering:
    def test_variants_are_independent(self):
        ev = event("evt-shared")
        engine_a = AdmissionEngine("A")
        engine_b = AdmissionEngine("B")
        dec_a = engine_a.process(ev, context(T0, open_positions=0))
        dec_b = engine_b.process(ev, context(T0, open_positions=protocol.MAX_OPEN_POSITIONS))
        assert dec_a.state == STATE_ADMITTED
        assert dec_b.state == STATE_CAPACITY_PENDING
        # distinct decision identities per variant
        assert dec_a.decision_key != dec_b.decision_key
        # histories stay independent
        assert engine_a.attempts(ev.source_event_key)[-1].state == STATE_ADMITTED
        assert engine_b.attempts(ev.source_event_key)[-1].state == STATE_CAPACITY_PENDING

    def test_every_variant_gets_its_own_decision(self):
        ev = event("evt-fanout")
        decisions = [
            AdmissionEngine(v).process(ev, context()) for v in protocol.VARIANTS
        ]
        assert all(d.state == STATE_ADMITTED for d in decisions)
        assert len({d.decision_key for d in decisions}) == len(protocol.VARIANTS)

    def test_process_batch_is_deterministic_fifo(self):
        items = [
            (event("evt-c", signal_time=T0 - 300), context()),
            (event("evt-a", signal_time=T0 - 100), context()),
            (event("evt-b", signal_time=T0 - 100), context()),
            (event("evt-d", signal_time=T0 - 500), context()),
        ]
        # FIFO by (signal_time, source_event_key) — R16:127
        expected = [
            key
            for _, key in sorted(
                (pair[0].signal_time, pair[0].source_event_key) for pair in items
            )
        ]
        engine_1 = AdmissionEngine("A")
        out_1 = engine_1.process_batch(items)
        engine_2 = AdmissionEngine("C")
        out_2 = engine_2.process_batch(list(reversed(items)))
        assert [d.source_event_key for d in out_1] == expected
        assert [d.source_event_key for d in out_2] == expected
        assert [d.state for d in out_1] == [STATE_ADMITTED] * 4
        # the oldest signal is processed first regardless of input order
        assert out_1[0].source_event_key == identity.sha256_hex("evt-d")

    def test_batch_order_breaks_ties_by_source_event_key(self):
        ev_a = event("evt-a", signal_time=T0 - 100)
        ev_b = event("evt-b", signal_time=T0 - 100)
        engine = AdmissionEngine("A")
        out = engine.process_batch([(ev_b, context()), (ev_a, context())])
        first, second = sorted([ev_a.source_event_key, ev_b.source_event_key])
        assert [d.source_event_key for d in out] == [first, second]


# ===========================================================================
# State vocabulary + store protocol
# ===========================================================================


class TestVocabularyAndStore:
    def test_all_recorded_states_are_protocol_states(self):
        engine = AdmissionEngine("A")
        states = [
            engine.process(event("v1"), context()).state,
            engine.process(
                event("v2"),
                context(classification=classification("CRYPTO_PROXY")),
            ).state,
            engine.process(
                event("v3"), context(session_state=protocol.SESSION_STATES[1])
            ).state,
            engine.process(
                event("v4"),
                context(source_health=protocol.SOURCE_UNAVAILABLE),
            ).state,
            engine.process(
                event("v5", signal_time=T0 - protocol.ADMISSION_TTL_S - 1), context()
            ).state,
            engine.process(
                event("v6", signal_time=T0 - 50),
                context(T0, open_positions=protocol.MAX_OPEN_POSITIONS),
            ).state,
        ]
        for state in states:
            assert state in protocol.ADMISSION_STATES

    def test_terminal_classification_of_states(self):
        assert is_terminal(STATE_ADMITTED) is True
        assert is_terminal(STATE_TTL_EXPIRED) is True
        assert is_terminal(STATE_CAPACITY_PENDING) is False
        assert is_terminal("NOT_A_STATE") is False

    def test_in_memory_store_insert_or_ignore(self):
        store = InMemoryDecisionStore()
        engine = AdmissionEngine("A", store=store)
        decision = engine.process(event("s1"), context())
        assert decision.state == STATE_ADMITTED
        assert len(store.rows) == 1
        # same attempt row cannot be inserted twice
        assert store.insert_or_ignore(decision) is False

    def test_gate_names_are_stable(self):
        assert GATES_IN_ORDER == (
            GATE_INSTRUMENT,
            GATE_SESSION,
            GATE_SOURCE,
            GATE_TTL,
            GATE_CAPACITY,
            GATE_SYMBOL,
            GATE_COOLDOWN,
            GATE_DUPLICATE,
            GATE_MARKET_DATA,
        )
        assert GateTrace("g", OUTCOME_PASS, None, "").gate == "g"
