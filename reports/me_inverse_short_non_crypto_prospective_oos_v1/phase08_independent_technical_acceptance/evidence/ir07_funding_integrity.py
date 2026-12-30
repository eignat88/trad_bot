"""Phase 08 IR-07 independent harness — funding & financial integrity.

Checks: business key (position_key, funding_timestamp) everywhere, per-class
intervals 60/240/480, UNRESOLVED-forever semantics (§13.3 critical: a
late-verified historical rate can NEVER settle an UNRESOLVED obligation —
by-design per protocol-consistency decision R3), late-verified-rate
settlement of PENDING obligations (PIT guard), RateReuse/FutureRate
protection, signed-amount arithmetic, idempotent settlement postings.

Usage (research venv python):
    python ir07_funding_integrity.py
"""
import json
import pathlib
import sys

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import funding  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol  # noqa: E402

OUT = pathlib.Path(__file__).parent / "ir07_funding_integrity.json"
results: dict[str, dict] = {}
MIN_MS = 60000
HOUR_MS = 3600 * 1000


def record(name, ok, detail):
    results[name] = {"pass": bool(ok), "detail": detail}


class FakeProvider:
    """RateProvider returning configured observations (or None)."""

    def __init__(self):
        self.rates = {}

    def get_rate(self, instrument_id, funding_timestamp_ms):
        return self.rates.get((instrument_id, funding_timestamp_ms))


class FakeStore:
    """Minimal FundingStore with duplicate/idempotency semantics."""

    def __init__(self):
        self.obligations = {}
        self.settlements = {}
        self.audit = []

    def save_obligation(self, obligation):
        key = (obligation.position_key, obligation.funding_timestamp)
        if key in self.obligations:
            raise funding.DuplicateObligationError("duplicate")
        self.obligations[key] = obligation
        return "SAVED"

    def get_obligation(self, position_key, funding_timestamp):
        return self.obligations.get((position_key, funding_timestamp))

    def post_funding_settlement(self, obligation):
        key = (obligation.position_key, obligation.funding_timestamp)
        if key in self.settlements:
            return "ALREADY_POSTED"
        if obligation.is_unresolved:
            raise funding.UnresolvedFundingError("settle of UNRESOLVED")
        self.settlements[key] = obligation
        self.audit.append(key)
        return "POSTED"


T0 = 1_800_000_000_000  # aligned base


def f01_business_key():
    o = funding.FundingObligation(
        position_key="pk-1", instrument_id="i-1", funding_timestamp=T0,
        rate=0.0001, rate_observed_at=T0 - 1000, rate_source="hist",
        processed_at=T0, amount=1.0, notional_basis=100.0, status="PENDING")
    ok = (o.obligation_key == funding_obligation_key_ref("pk-1", T0)
          and o.settlement_key == funding_settlement_key_ref("pk-1", T0)
          and o.obligation_key != o.settlement_key)
    # duplicate business key must be refused
    store = FakeStore()
    store.save_obligation(o)
    try:
        store.save_obligation(o)
        dup_blocked = False
    except funding.DuplicateObligationError:
        dup_blocked = True
    record("F01_business_key_unique", ok and dup_blocked,
           {"obligation_key_prefix": o.obligation_key[:16],
            "settlement_key_prefix": o.settlement_key[:16],
            "duplicate_blocked": dup_blocked})


def funding_obligation_key_ref(pk, ts):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.identity import funding_obligation_key
    return funding_obligation_key(pk, ts)


def funding_settlement_key_ref(pk, ts):
    from app.research.me_inverse_short_non_crypto_prospective_oos_v1.identity import funding_settlement_key
    return funding_settlement_key(pk, ts)


def f02_intervals_per_class():
    out = {}
    ok = True
    for klass, minutes in protocol.FUNDING_INTERVAL_MINUTES.items():
        sched = funding.plan_funding_schedule(T0, T0 + 4 * HOUR_MS, klass)
        expected = 4 * 60 // minutes  # strictly-after grid over 4 hours
        out[klass] = {"interval_min": minutes, "points": len(sched), "expected": expected}
        ok = ok and len(sched) == expected
    record("F02_intervals_60_240_480", ok, out)


def f03_unresolved_forever_late_rate():
    # §13.3 CRITICAL: unknown rate -> UNRESOLVED (None, never 0); when a
    # verified historical rate LATER becomes available, the obligation must
    # stay UNRESOLVED forever (re-plan reuses the stored row verbatim) and
    # settlement stays impossible.  This matches the ratified decision that
    # removed 'backlog settles at first observed rate' (doc 21, R3).
    provider = FakeProvider()
    store = FakeStore()
    now = {"t": T0 + HOUR_MS}

    engine = funding.FundingEngine(
        rate_provider=provider, store=store, now_ms=lambda: now["t"])
    obs = engine.plan_obligations(
        position_key="pk-373", instrument_id="i-1", opened_at_ms=T0,
        closed_at_ms=T0 + 2 * HOUR_MS, instrument_class="EQUITY",
        entry_notional=1000.0)
    ok_plan = all(o.status == "UNRESOLVED" and o.amount is None and o.rate is None
                  for o in obs)
    # late-verified historical rate arrives NOW for the same periods
    for o in obs:
        provider.rates[("i-1", o.funding_timestamp)] = funding.RateObservation(
            rate=0.0001, observed_at_ms=now["t"], source="hist",
            funding_timestamp_ms=o.funding_timestamp)
    # 1) settlement must still be impossible
    try:
        engine.settle(store.get_obligation("pk-373", obs[0].funding_timestamp))
        settle_blocked = False
    except (funding.UnresolvedFundingError, funding.FundingError):
        settle_blocked = True
    # 2) re-planning must reuse the stored UNRESOLVED row verbatim
    obs2 = engine.plan_obligations(
        position_key="pk-373", instrument_id="i-1", opened_at_ms=T0,
        closed_at_ms=T0 + 2 * HOUR_MS, instrument_class="EQUITY",
        entry_notional=1000.0)
    verbatim = all(o.status == "UNRESOLVED" and o.amount is None for o in obs2)
    # 3) a direct FundingObligation with a fabricated amount is impossible
    try:
        funding.FundingObligation(
            position_key="pk-x", instrument_id="i-1", funding_timestamp=T0,
            rate=None, rate_observed_at=None, rate_source=None, processed_at=T0,
            amount=0.0, notional_basis=1.0, status="UNRESOLVED")
        construct_blocked = False
    except ValueError:
        construct_blocked = True
    ok = ok_plan and settle_blocked and verbatim and construct_blocked
    record("F03_unresolved_forever_vs_late_rate_13_3", ok,
           {"planned_unresolved_none_amount": ok_plan,
            "late_rate_settle_blocked": settle_blocked,
            "replan_reuses_unresolved": verbatim,
            "zero_amount_construction_blocked": construct_blocked,
            "determination": "UNRESOLVED-forever is RATIFIED design (doc21 R3), not a contradiction"})


def f04_late_verified_rate_settles_pending():
    # allowed path: PENDING obligation whose rate was observed LATE
    # (but at/before settlement time) settles normally — PIT-safe.
    provider = FakeProvider()
    store = FakeStore()
    now = {"t": T0 + 2 * HOUR_MS}
    opened = T0 + HOUR_MS - 60000
    closed = T0 + 2 * HOUR_MS
    sched = funding.plan_funding_schedule(opened, closed, "EQUITY")
    period = sched[0]
    provider.rates[("i-1", period)] = funding.RateObservation(
        rate=0.0002, observed_at_ms=period + 5000,  # observed AFTER the period
        source="hist", funding_timestamp_ms=period)
    engine = funding.FundingEngine(
        rate_provider=provider, store=store, now_ms=lambda: now["t"])
    obs = engine.plan_obligations(
        position_key="pk-4", instrument_id="i-1", opened_at_ms=opened,
        closed_at_ms=closed, instrument_class="EQUITY",
        entry_notional=1000.0)
    pending = [o for o in obs if o.status == "PENDING"]
    out = None
    if pending:
        out = engine.settle(pending[0], settled_at_ms=now["t"])
    ok = bool(pending) and out == "POSTED"
    record("F04_late_verified_rate_settles_pending", ok,
           {"period": period, "pending_count": len(pending), "settle_outcome": out})


def f05_future_rate_refused():
    provider = FakeProvider()
    store = FakeStore()
    now = {"t": T0 + HOUR_MS}
    period = funding.plan_funding_schedule(T0, T0 + HOUR_MS, "EQUITY")[0]
    provider.rates[("i-1", period)] = funding.RateObservation(
        rate=0.0001, observed_at_ms=now["t"] + 1000,  # future observation
        source="hist", funding_timestamp_ms=period)
    engine = funding.FundingEngine(
        rate_provider=provider, store=store, now_ms=lambda: now["t"])
    try:
        engine.plan_obligations(
            position_key="pk-5", instrument_id="i-1", opened_at_ms=T0,
            closed_at_ms=T0 + HOUR_MS, instrument_class="EQUITY",
            entry_notional=1000.0)
        refused = False
    except funding.FutureRateError:
        refused = True
    record("F05_future_rate_pit_refused", refused, {"FutureRateError": refused})


def f06_rate_reuse_refused():
    provider = FakeProvider()
    store = FakeStore()
    now = {"t": T0 + HOUR_MS}
    period = funding.plan_funding_schedule(T0, T0 + HOUR_MS, "EQUITY")[0]
    # one observation offered for the WRONG period
    provider.rates[("i-1", period)] = funding.RateObservation(
        rate=0.0001, observed_at_ms=now["t"] - 1000, source="hist",
        funding_timestamp_ms=period + 60 * MIN_MS)  # belongs to another period
    engine = funding.FundingEngine(
        rate_provider=provider, store=store, now_ms=lambda: now["t"])
    try:
        engine.plan_obligations(
            position_key="pk-6", instrument_id="i-1", opened_at_ms=T0,
            closed_at_ms=T0 + HOUR_MS, instrument_class="EQUITY",
            entry_notional=1000.0)
        refused = False
    except funding.RateReuseError:
        refused = True
    record("F06_rate_reuse_refused", refused, {"RateReuseError": refused})


def f07_signed_amount_arithmetic():
    a_short = funding.compute_signed_amount(0.001, 1000.0, "SHORT")
    a_long = funding.compute_signed_amount(0.001, 1000.0, "LONG")
    ok = (abs(a_short - (-1.0)) < 1e-12 or abs(a_short - 1.0) < 1e-12) \
        and abs(a_short + a_long) < 1e-12 and a_short != 0.0
    record("F07_signed_amount_arithmetic", ok,
           {"short": a_short, "long": a_long, "antisymmetric": abs(a_short + a_long) < 1e-12,
            "formula": "amount == notional_basis * rate (signed by direction)"})


def f08_settlement_idempotent():
    provider = FakeProvider()
    store = FakeStore()
    now = {"t": T0 + 2 * HOUR_MS}
    period = funding.plan_funding_schedule(T0, T0 + HOUR_MS, "EQUITY")[0]
    provider.rates[("i-1", period)] = funding.RateObservation(
        rate=0.0001, observed_at_ms=now["t"] - 1000, source="hist",
        funding_timestamp_ms=period)
    engine = funding.FundingEngine(
        rate_provider=provider, store=store, now_ms=lambda: now["t"])
    obs = engine.plan_obligations(
        position_key="pk-8", instrument_id="i-1", opened_at_ms=T0,
        closed_at_ms=T0 + HOUR_MS, instrument_class="EQUITY",
        entry_notional=1000.0)
    o = obs[0]
    first = engine.settle(o, settled_at_ms=now["t"])
    again = store.post_funding_settlement(o)
    ok = first == "POSTED" and again == "ALREADY_POSTED" and len(store.settlements) == 1
    record("F08_settlement_idempotent", ok,
           {"first": first, "again": again, "postings": len(store.settlements)})


def f09_unresolved_never_zero_invariants():
    # construction invariants (S09): UNRESOLVED cannot carry amount/rate;
    # PENDING must carry a finite amount; unknown status rejected.
    try:
        funding.FundingObligation(
            position_key="pk-9", instrument_id="i-1", funding_timestamp=T0,
            rate=0.1, rate_observed_at=T0, rate_source="x", processed_at=T0,
            amount=0.0, notional_basis=1.0, status="UNRESOLVED")
        inv1 = False
    except ValueError:
        inv1 = True
    try:
        funding.FundingObligation(
            position_key="pk-9", instrument_id="i-1", funding_timestamp=T0,
            rate=0.1, rate_observed_at=T0, rate_source="x", processed_at=T0,
            amount=None, notional_basis=1.0, status="PENDING")
        inv2 = False
    except ValueError:
        inv2 = True
    try:
        funding.FundingObligation(
            position_key="pk-9", instrument_id="i-1", funding_timestamp=T0,
            rate=0.1, rate_observed_at=T0, rate_source="x", processed_at=T0,
            amount=1.0, notional_basis=1.0, status="BOGUS")
        inv3 = False
    except ValueError:
        inv3 = True
    record("F09_obligation_invariants", inv1 and inv2 and inv3,
           {"unresolved_with_amount_rejected": inv1,
            "pending_without_amount_rejected": inv2,
            "unknown_status_rejected": inv3})


def f10_pit_processed_at():
    # R9: processed_at is a PIT stamp; rate_observed_at must be <= processed
    provider = FakeProvider()
    store = FakeStore()
    now = {"t": T0 + HOUR_MS}
    period = funding.plan_funding_schedule(T0, T0 + HOUR_MS, "EQUITY")[0]
    provider.rates[("i-1", period)] = funding.RateObservation(
        rate=0.0001, observed_at_ms=now["t"] + 1, source="hist",
        funding_timestamp_ms=period)
    engine = funding.FundingEngine(
        rate_provider=provider, store=store, now_ms=lambda: now["t"])
    try:
        engine.plan_obligations(
            position_key="pk-10", instrument_id="i-1", opened_at_ms=T0,
            closed_at_ms=T0 + HOUR_MS, instrument_class="EQUITY",
            entry_notional=1000.0)
        pit_ok = False
    except funding.FutureRateError:
        pit_ok = True
    record("F10_pit_processed_at_guard", pit_ok, {"processed_at_guard": pit_ok})


def main():
    for fn in (f01_business_key, f02_intervals_per_class,
               f03_unresolved_forever_late_rate, f04_late_verified_rate_settles_pending,
               f05_future_rate_refused, f06_rate_reuse_refused,
               f07_signed_amount_arithmetic, f08_settlement_idempotent,
               f09_unresolved_never_zero_invariants, f10_pit_processed_at):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            record(fn.__name__, False, {"exception": repr(exc)})
    OUT.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    for k, v in results.items():
        print(("PASS " if v["pass"] else "FAIL "), k, v["detail"])


if __name__ == "__main__":
    main()
