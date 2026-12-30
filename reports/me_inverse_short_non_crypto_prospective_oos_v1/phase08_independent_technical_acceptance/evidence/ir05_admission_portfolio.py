"""Phase 08 IR-05 independent harness — admission & portfolio integrity.

Checks: 12-position cap (13th rejected), cooldown boundaries (43200s),
deterministic FIFO, TTL-preserves-capacity, terminal-event reprocessing
frozen, variant independence, decision-per-event completeness.

Usage (research venv python):
    python ir05_admission_portfolio.py
"""
import json
import pathlib
import sys

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import admission as adm  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import protocol  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import classification as cls  # noqa: E402
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.identity import recompute_source_event_key  # noqa: E402

OUT = pathlib.Path(__file__).parent / "ir05_admission_portfolio.json"
results: dict[str, dict] = {}

T0 = 1767200000


def record(name, ok, detail):
    results[name] = {"pass": bool(ok), "detail": detail}


def ekey(tag: str) -> str:
    return recompute_source_event_key(f"ir05-{tag}")


def ctx(dt, *, open_positions=0, open_symbols=frozenset(), last_entries=None, md_ok=True):
    market = adm.MarketDataStatus(
        required_candles_present=md_ok,
        entry_price=100.0 if md_ok else None,
        price_observed_at=dt - 1 if md_ok else None,
    )
    return adm.AdmissionContext(
        decision_time=dt,
        classification=cls.classify({
            "symbol": "EQTUSDT", "symbolType": "stock", "quoteCoin": "USDT",
            "status": "Trading", "contractType": "LinearPerpetual",
            "observed_at": dt - 60,
        }, now=dt),
        session_state="TRADING_AVAILABLE",
        source_health="SOURCE_HEALTHY",
        market_data=market,
        open_positions=open_positions,
        open_symbols=open_symbols,
        last_confirmed_entry_times=last_entries or {},
    )


def ev(tag, symbol="EQTUSDT", t=None):
    return adm.AdmissionEvent(source_event_key=ekey(tag), symbol=symbol,
                              signal_time=t if t is not None else T0)


# --------------------------------------------------------------------------
def a01_capacity_12():
    engine = adm.AdmissionEngine("A", adm.InMemoryDecisionStore())
    d13 = engine.process(ev("cap13"), ctx(T0, open_positions=12))
    d12 = adm.AdmissionEngine("B", adm.InMemoryDecisionStore()).process(
        ev("cap12"), ctx(T0, open_positions=11))
    # pending is non-terminal and retried; capacity freed -> admitted
    d13b = engine.process(ev("cap13"), ctx(T0 + 60, open_positions=11))
    ok = (d13.state == "REJECTED_CAPACITY_PENDING" and not d13.terminal
          and d12.state == "ADMITTED"
          and d13b.state == "ADMITTED")
    record("A01_capacity_12_13th_rejected", ok,
           {"13th_at_12_open": d13.state, "12th_at_11_open": d12.state,
            "retry_after_free": d13b.state, "pending_terminal": d13.terminal})


def a02_cooldown_boundary():
    engine = adm.AdmissionEngine("A", adm.InMemoryDecisionStore())
    # confirmed entry for EQTUSDT at T0
    entries = {"EQTUSDT": T0}
    d_early = engine.process(ev("cd1", t=T0 + protocol.COOLDOWN_S - 1),
                             ctx(T0 + protocol.COOLDOWN_S - 1, last_entries=entries))
    engine2 = adm.AdmissionEngine("B", adm.InMemoryDecisionStore())
    d_exact = engine2.process(ev("cd2", t=T0 + protocol.COOLDOWN_S),
                              ctx(T0 + protocol.COOLDOWN_S, last_entries=entries))
    ok = d_early.state == "REJECTED_COOLDOWN" and d_exact.state == "ADMITTED"
    record("A02_cooldown_boundaries_43200", ok,
           {"at_43199": d_early.state, "at_43200": d_exact.state,
            "COOLDOWN_S": protocol.COOLDOWN_S})


def a03_fifo_deterministic():
    # three events; ties broken by source_event_key; batch processing is FIFO
    e1 = ev("fifo-b", t=T0)
    e2 = ev("fifo-a", t=T0)  # same time, smaller key
    e3 = ev("fifo-c", t=T0 - 60)  # earliest
    engine = adm.AdmissionEngine("A", adm.InMemoryDecisionStore())
    c = ctx(T0)
    outs = engine.process_batch([(e1, c), (e2, c), (e3, c)])
    order = [d.source_event_key for d in outs]
    expected = sorted([e2.source_event_key, e1.source_event_key])  # e3 first by time
    ok = order[0] == e3.source_event_key and order[1:] == expected
    outs2 = adm.AdmissionEngine("A", adm.InMemoryDecisionStore()).process_batch(
        [(e3, c), (e2, c), (e1, c)])
    ok = ok and [d.source_event_key for d in outs2] == order
    record("A03_fifo_deterministic_tiebreak", ok,
           {"order_stable_across_input_order": ok,
            "first": order[0][:8], "tie_order": [k[:8] for k in order[1:]]})


def a04_ttl_preserves_capacity():
    engine = adm.AdmissionEngine("A", adm.InMemoryDecisionStore())
    t_sig = T0
    d1 = engine.process(ev("ttl1", t=t_sig), ctx(t_sig + 100, open_positions=12))
    # retry AFTER TTL expiry (signal_time + 7200 < decision_time)
    d2 = engine.process(ev("ttl1", t=t_sig), ctx(t_sig + protocol.ADMISSION_TTL_S + 1))
    ok = (d1.state == "REJECTED_CAPACITY_PENDING"
          and d2.state == "REJECTED_TTL_EXPIRED"
          and d2.preserved_reason is not None
          and "CAPACITY_BLOCKED" in (d2.preserved_reason or ""))
    record("A04_ttl_preserves_capacity_reason", ok,
           {"first": d1.state, "expired": d2.state,
            "preserved_reason": d2.preserved_reason,
            "TTL_S": protocol.ADMISSION_TTL_S})


def a05_terminal_frozen():
    engine = adm.AdmissionEngine("A", adm.InMemoryDecisionStore())
    d1 = engine.process(ev("term1"), ctx(T0))
    d2 = engine.process(ev("term1"), ctx(T0 + 60))
    d3 = engine.process(ev("term1"), ctx(T0 + 120, open_positions=12))
    ok = d1.state == "ADMITTED" and d2.state == "REJECTED_DUPLICATE" \
        and d3.state == "REJECTED_DUPLICATE" and d2.terminal and d3.terminal
    record("A05_terminal_event_reprocessing_frozen", ok,
           {"first": d1.state, "reprocess": d2.state, "reprocess2": d3.state,
            "attempts_recorded": len(engine.attempts(ekey("term1")))})


def a06_variant_independence():
    store = adm.InMemoryDecisionStore()
    ev1 = ev("var1")
    da = adm.AdmissionEngine("A", store).process(ev1, ctx(T0))
    db = adm.AdmissionEngine("B", store).process(ev1, ctx(T0, open_positions=12))
    # different contexts per variant -> independent decisions, same event
    ok = da.state == "ADMITTED" and db.state == "REJECTED_CAPACITY_PENDING" \
        and da.decision_key != db.decision_key
    record("A06_variant_independence", ok,
           {"variant_A": da.state, "variant_B": db.state,
            "distinct_decision_keys": da.decision_key != db.decision_key,
            "variants": list(protocol.VARIANTS) if hasattr(protocol, "VARIANTS") else "A-D"})


def a07_decision_completeness():
    # every eligible signal gets exactly one decision per attempt (denominator)
    engine = adm.AdmissionEngine("C", adm.InMemoryDecisionStore())
    events = [ev(f"cmp-{i}", symbol=f"S{i}USDT", t=T0 + i) for i in range(325)]
    c = ctx(T0 + 400)
    outs = engine.process_batch([(e, c) for e in events])
    ok = len(outs) == 325 and all(o.source_event_key for o in outs)
    states = {}
    for o in outs:
        states[o.state] = states.get(o.state, 0) + 1
    record("A07_decision_per_event_completeness", ok,
           {"events": 325, "decisions": len(outs), "state_counts": states})


def main():
    for fn in (a01_capacity_12, a02_cooldown_boundary, a03_fifo_deterministic,
               a04_ttl_preserves_capacity, a05_terminal_frozen,
               a06_variant_independence, a07_decision_completeness):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            record(fn.__name__, False, {"exception": repr(exc)})
    OUT.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    for k, v in results.items():
        print(("PASS " if v["pass"] else "FAIL "), k, v["detail"])


if __name__ == "__main__":
    main()
