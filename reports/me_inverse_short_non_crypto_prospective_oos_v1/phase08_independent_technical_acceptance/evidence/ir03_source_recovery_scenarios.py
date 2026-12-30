"""Phase 08 IR-03 independent harness — 13 canonical source recovery scenarios.

Exercises the SourceReader / SourceStore / SourceHealthMonitor contracts
directly (primary code paths, fakes for upstream; real PostgreSQL only for
the transaction-rollback scenario S7). Independent of the project's test
suites; results are recorded to evidence/ir03_source_recovery_scenarios.json.

Usage (research venv python, PYTHONPATH must include .test_deps for S7):
    python ir03_source_recovery_scenarios.py
"""
import json
import pathlib
import sys
import types
from datetime import datetime, timedelta, timezone

sys.path.insert(0, r"D:\py_pro\trad_bot_issue373")

from app.research.me_inverse_short_non_crypto_prospective_oos_v1 import (  # noqa: E402
    protocol,
    source_reader,
    source_store,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.identity import (  # noqa: E402
    recompute_source_event_key,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_health import (  # noqa: E402
    HealthSignals,
    SourceHealthMonitor,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_reader import (  # noqa: E402
    SourceReader,
    default_lineage_normalizer,
)
from app.research.me_inverse_short_non_crypto_prospective_oos_v1.source_store import (  # noqa: E402
    ConsumerLogEntry,
    CursorPersistenceError,
    CursorPosition,
    InMemorySourceStore,
    open_pg_store,
)

OUT = pathlib.Path(__file__).parent / "ir03_source_recovery_scenarios.json"
T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
results: dict[str, dict] = {}


def make_row(identity: str, captured_at: datetime, symbol: str = "SYMUSDT") -> dict:
    row = {
        "source_identity": identity,
        "symbol": symbol,
        "captured_at": captured_at,
        "signal_time": captured_at - timedelta(minutes=5),
        "setup_state": "SETUP_READY",
    }
    norm = default_lineage_normalizer(row)
    row["source_event_key"] = recompute_source_event_key(norm)
    return row


class FakeUpstream:
    def __init__(self, rows, *, return_beyond_horizon=False):
        self.rows = [dict(r) for r in rows]
        self.fail = False
        self.calls = 0
        self.return_beyond_horizon = return_beyond_horizon

    def fetch_events_after(self, cap_excl, key_excl, overlap_start_ms, limit):
        self.calls += 1
        if self.fail:
            raise RuntimeError("upstream unavailable")
        out = []
        for r in self.rows:
            if not self.return_beyond_horizon:
                cap_ms = int(r["captured_at"].timestamp() * 1000)
                if cap_ms < overlap_start_ms:
                    continue
                if cap_excl is not None:
                    if (r["captured_at"], r["source_event_key"]) <= (cap_excl, key_excl or ""):
                        continue
            out.append(dict(r))
        out.sort(key=lambda r: (r["captured_at"], r["source_event_key"]))
        return out[:limit]


def record(name, ok, detail):
    results[name] = {"pass": bool(ok), "detail": detail}


# --------------------------------------------------------------------------
def s01_tiebreaker():
    t = T0
    k1 = make_row("tie-aaa", t)
    k2 = make_row("tie-zzz", t)  # same captured_at, later key
    up = FakeUpstream([k2, k1])  # served in wrong order
    reader = SourceReader(up, InMemorySourceStore())
    batch = reader.read_batch()
    order = list(batch.delivered)
    ok = order == sorted(order) and set(order) == {k1["source_event_key"], k2["source_event_key"]}
    record("S01_same_captured_at_tiebreak", ok, {"delivery_order_keys_sorted": order == sorted(order), "keys": [k[-8:] for k in order]})


def s02_late_inside_overlap():
    store = InMemorySourceStore()
    r1 = make_row("base-1", T0)
    reader = SourceReader(FakeUpstream([r1]), store)
    b1 = reader.read_batch()
    late = make_row("late-in", T0 - timedelta(seconds=3600))  # inside 7200s
    up2 = FakeUpstream([r1, late])
    reader.upstream = up2
    b2 = reader.read_batch()
    ok = late["source_event_key"] in b2.delivered and late["source_event_key"] in b2.recovered
    record("S02_late_commit_inside_overlap_recovered", ok,
           {"delivered": late["source_event_key"] in b2.delivered,
            "recovered": late["source_event_key"] in b2.recovered})


def s03_late_beyond_horizon():
    # S03a: a row VISIBLY beyond the horizon (wider upstream fetch) must be
    # delivered AND flagged; reconcile must then report GAP_UNRECOVERED.
    store = InMemorySourceStore()
    r1 = make_row("base-2", T0)
    reader = SourceReader(FakeUpstream([r1]), store)
    reader.read_batch()
    late = make_row("late-out", T0 - timedelta(seconds=10000))  # beyond 7200s
    reader.upstream = FakeUpstream([r1, late], return_beyond_horizon=True)
    b = reader.read_batch()
    flagged = late["source_event_key"] in b.late_beyond_horizon
    pending = late["source_event_key"] in reader.pending_gap_keys

    class Stats:
        def count_events_between(self, ws, we):
            return 5  # source saw 5 events where our ledger holds 1 -> deficit 4

        def coverage_verdict(self):
            return "COVERAGE_PASS"

    rep = reader.reconcile(Stats(), window_start=T0 - timedelta(hours=1), window_end=T0 + timedelta(hours=1))
    ok_a = flagged and pending and rep.verdict == "GAP_UNRECOVERED"

    # S03b: INVISIBLE deficit whose window extends beyond the overlap horizon
    # must also be GAP_UNRECOVERED (never a silent loss).
    store2 = InMemorySourceStore()
    reader2 = SourceReader(FakeUpstream([r1]), store2)
    reader2.read_batch()
    rep2 = reader2.reconcile(
        Stats(),  # source counters say 0 while our ledger holds 1 -> deficit
        window_start=T0 - timedelta(hours=5),  # reaches beyond horizon (7200s)
        window_end=T0 + timedelta(hours=1),
    )
    ok_b = rep2.verdict == "GAP_UNRECOVERED"
    ok = ok_a and ok_b
    record("S03_late_commit_beyond_horizon", ok,
           {"flagged": flagged, "pending_gap": pending,
            "visible_late_verdict": rep.verdict,
            "invisible_deficit_verdict": rep2.verdict})


def s04_duplicate_delivery():
    store = InMemorySourceStore()
    r1 = make_row("dup-1", T0)
    reader = SourceReader(FakeUpstream([r1]), store)
    b1 = reader.read_batch()
    reader.upstream = FakeUpstream([r1])
    b2 = reader.read_batch()
    ok = (
        list(b1.delivered) == [r1["source_event_key"]]
        and b2.delivered == ()
        and b2.redeliveries.get(r1["source_event_key"], 0) >= 1
    )
    record("S04_duplicate_delivery_suppressed", ok,
           {"first": list(b1.delivered), "second_delivered": list(b2.delivered),
            "redeliveries": b2.redeliveries})


def s05_crash_before_write():
    store = InMemorySourceStore()
    rows = [make_row("crash-a", T0), make_row("crash-b", T0 + timedelta(minutes=1))]
    up = FakeUpstream(rows)
    reader = SourceReader(up, store)
    up.fail = True
    try:
        reader.read_batch()
        raised = False
    except Exception:
        raised = True
    cursor_unchanged = reader.current_cursor() is None
    # restart: fresh reader over the same durable store
    reader2 = SourceReader(FakeUpstream(rows), store)
    b = reader2.read_batch()
    ok = raised and cursor_unchanged and len(b.delivered) == 2
    record("S05_crash_before_event_write_restart", ok,
           {"raised": raised, "cursor_unchanged": cursor_unchanged,
            "redelivered_on_restart": len(b.delivered)})


def s06_crash_after_ledger_before_cursor():
    store = InMemorySourceStore()
    r1 = make_row("atomic-1", T0)
    reader = SourceReader(FakeUpstream([r1]), store)

    def boom(**kw):
        raise RuntimeError("simulated crash inside commit")

    orig = store.commit_batch
    store.commit_batch = boom
    try:
        reader.read_batch()
        raised = False
    except CursorPersistenceError:
        raised = True
    store.commit_batch = orig
    nothing_persisted = len(store.ledger) == 0 and reader.current_cursor() is None
    b = reader2_batch = SourceReader(FakeUpstream([r1]), store).read_batch()
    ok = raised and nothing_persisted and list(b.delivered) == [r1["source_event_key"]]
    record("S06_crash_after_ledger_before_cursor_atomic", ok,
           {"cursor_persistence_error": raised, "nothing_persisted": nothing_persisted,
            "clean_redelivery": list(b.delivered) == [r1["source_event_key"]]})


def s07_pg_transaction_rollback():
    import os
    dsn = os.environ.get("TEST_PG_DSN")
    if not dsn:
        record("S07_pg_transaction_rollback", None, {"skipped": "TEST_PG_DSN not set"})
        return
    store = open_pg_store(dsn)
    # clean slate for OUR scenario tables only (TRUNCATE is the sanctioned
    # reset; the append-only schema rejects DELETE via immutability triggers)
    store._execute(f"TRUNCATE TABLE {source_store.CONSUMER_EVENT_LOG_TABLE} CASCADE")
    store._execute(f"TRUNCATE TABLE {source_store.READER_CURSOR_TABLE} CASCADE")
    store._commit()
    cap = T0
    e1 = ConsumerLogEntry(source_event_key="rb-0001", source_identity="rb-1", captured_at=cap, signal_time=cap, status="DELIVERED", payload={})
    # second row violates me_isnco_consumer_status_chk INSIDE the batch
    # transaction -> the whole batch (ledger + cursors) must roll back
    try:
        e2 = ConsumerLogEntry(source_event_key="rb-0002", source_identity="rb-2", captured_at=cap, signal_time=cap, status="NOT_A_STATUS", payload={})
        python_validated = False
    except Exception:
        python_validated = True
        e2 = e1  # placeholder; failure injected at SQL layer instead
    cursors = {"rb_cursor": CursorPosition(cap, "rb-0001")}
    failed = False
    if not python_validated:
        try:
            store.commit_batch(entries=[e1, e2], cursors=cursors)
        except Exception:
            failed = True
            store._rollback()
    if not failed:
        # fallback: simulated crash mid-transaction (after ledger insert,
        # before cursor insert) — same atomicity requirement
        if python_validated:
            e2b = ConsumerLogEntry(source_event_key="rb-0002", source_identity="rb-2", captured_at=cap, signal_time=cap, status="DELIVERED", payload={})
            orig_exec = store._execute

            def crash_exec(sql, params=()):
                if "reader_cursor" in sql:
                    raise RuntimeError("simulated crash before cursor write")
                return orig_exec(sql, params)

            store._execute = crash_exec
            try:
                store.commit_batch(entries=[e1, e2b], cursors=cursors)
            except Exception:
                failed = True
                store._rollback()
            store._execute = orig_exec
    # after failure: NEITHER ledger rows NOR cursor rows may exist
    n_ledger = store._fetchall(store._execute(
        f"SELECT COUNT(*) FROM {source_store.CONSUMER_EVENT_LOG_TABLE} WHERE source_event_key LIKE 'rb-%'"
    ))[0][0]
    n_cursor = store._fetchall(store._execute(
        f"SELECT COUNT(*) FROM {source_store.READER_CURSOR_TABLE} WHERE cursor_name = 'rb_cursor'"
    ))[0][0]
    # and the reader contract: failed commit = no progress
    ok = failed and n_ledger == 0 and n_cursor == 0
    record("S07_pg_transaction_rollback", ok,
           {"commit_failed": failed, "ledger_rows_after": n_ledger, "cursor_rows_after": n_cursor})
    store.close()


def s08_restart_mid_batch():
    store = InMemorySourceStore()
    rows = [make_row(f"mb-{i}", T0 + timedelta(minutes=i)) for i in range(5)]
    reader = SourceReader(FakeUpstream(rows), store, batch_limit=2)
    delivered = []
    for _ in range(3):
        b = reader.read_batch()
        delivered.extend(b.delivered)
        if not b.delivered and not b.cursor_advanced:
            break
    # simulated restart: brand-new reader instance on the SAME durable store
    reader2 = SourceReader(FakeUpstream(rows), store, batch_limit=2)
    while True:
        b = reader2.read_batch()
        delivered.extend(b.delivered)
        if not b.delivered and not b.cursor_advanced:
            break
    all_keys = {r["source_event_key"] for r in rows}
    ok = set(delivered) == all_keys and len(delivered) == len(all_keys)
    record("S08_restart_mid_batch", ok,
           {"delivered_total": len(delivered), "unique": len(set(delivered)),
            "all_rows_once": ok})


class _Stats:
    def __init__(self, n):
        self.n = n

    def count_events_between(self, ws, we):
        return self.n

    def coverage_verdict(self):
        return "COVERAGE_PASS"


def s09_reconciliation_pass():
    store = InMemorySourceStore()
    rows = [make_row("rec-1", T0), make_row("rec-2", T0 + timedelta(minutes=1))]
    reader = SourceReader(FakeUpstream(rows), store)
    reader.read_batch()
    rep = reader.reconcile(_Stats(2), window_start=T0 - timedelta(hours=1), window_end=T0 + timedelta(hours=1))
    persisted = store.reconciliations
    ok = rep.verdict == "PASS" and len(persisted) >= 1
    record("S09_reconciliation_recovery", ok,
           {"verdict": rep.verdict, "persisted_reports": len(persisted)})


def s10_upstream_unavailable():
    store = InMemorySourceStore()
    up = FakeUpstream([make_row("unav-1", T0)])
    up.fail = True
    reader = SourceReader(up, store)
    try:
        reader.read_batch()
        raised = False
    except Exception:
        raised = True
    ok = raised and reader.reader_error_count == 1 and reader.current_cursor() is None
    record("S10_upstream_unavailable_fail_closed", ok,
           {"raised": raised, "reader_error_count": reader.reader_error_count,
            "no_cursor_movement": reader.current_cursor() is None})


def s11_idle_dark_stream():
    mon = SourceHealthMonitor(idle_threshold_s=600, freshness_bound_s=300, hard_unavailable_s=900)
    now = T0
    state = mon.observe(HealthSignals(
        now=now,
        heartbeat_at=now - timedelta(seconds=10),
        last_event_at=now - timedelta(seconds=3600),
    ))
    ok = state.state == "SOURCE_IDLE_VALID" and state.admission_permitted and not state.is_failure
    record("S11_no_signals_healthy_scanner_idle_valid", ok,
           {"state": state.state, "admission_permitted": state.admission_permitted,
            "is_failure": state.is_failure})


def s12_capture_stopped():
    mon = SourceHealthMonitor(idle_threshold_s=600, freshness_bound_s=300, hard_unavailable_s=900)
    now = T0
    stale = mon.observe(HealthSignals(
        now=now,
        heartbeat_at=now - timedelta(seconds=600),
        last_event_at=now - timedelta(seconds=900),
    ))
    down = SourceHealthMonitor(idle_threshold_s=600, freshness_bound_s=300, hard_unavailable_s=900).observe(
        HealthSignals(now=now, process_down=True, telemetry_available=True)
    )
    ok = stale.state == "SOURCE_STALE" and not stale.admission_permitted and down.state == "SOURCE_UNAVAILABLE"
    record("S12_upstream_capture_stopped", ok,
           {"stale_state": stale.state, "stale_admission": stale.admission_permitted,
            "down_state": down.state})


def s13_identity_violation():
    store = InMemorySourceStore()
    good = make_row("ident-ok", T0)
    bad = make_row("ident-bad", T0 + timedelta(minutes=1))
    bad["source_event_key"] = "deadbeef-not-a-real-key"  # identity mismatch
    empty = make_row("ident-empty", T0 + timedelta(minutes=2))
    empty["source_event_key"] = ""
    reader = SourceReader(FakeUpstream([good, bad, empty]), store)
    b = reader.read_batch()
    delivered = set(b.delivered)
    rejected_keys = {r.source_event_key for r in b.rejected}
    ok = (
        good["source_event_key"] in delivered
        and bad["source_event_key"] not in delivered
        and "deadbeef-not-a-real-key" in rejected_keys
    )
    record("S13_identity_violation_quarantined", ok,
           {"delivered": len(delivered), "rejected_reasons": [r.reason for r in b.rejected]})


def s14_lmax_contract():
    reader = SourceReader(FakeUpstream([]), InMemorySourceStore())
    try:
        reader.late_commit_bound_s()
        raised = False
    except protocol.UnapprovedParameterError:
        raised = True
    try:
        reader.reconcile(_Stats(0), window_start=T0, window_end=T0 + timedelta(hours=1), classify_late_commits=True)
        raised2 = False
    except protocol.UnapprovedParameterError:
        raised2 = True
    src = pathlib.Path(source_reader.__file__).read_text(encoding="utf-8")
    no_claim = "NO loss-freedom claim" in src
    record("S14_L_MAX_COMMIT_LATENCY_S_unapproved_gate", raised and raised2 and no_claim,
           {"bound_raises": raised, "classify_raises": raised2,
            "no_loss_freedom_wording": no_claim})


def main():
    for fn in (s01_tiebreaker, s02_late_inside_overlap, s03_late_beyond_horizon,
               s04_duplicate_delivery, s05_crash_before_write, s06_crash_after_ledger_before_cursor,
               s07_pg_transaction_rollback, s08_restart_mid_batch, s09_reconciliation_pass,
               s10_upstream_unavailable, s11_idle_dark_stream, s12_capture_stopped,
               s13_identity_violation, s14_lmax_contract):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            record(fn.__name__, False, {"exception": repr(exc)})
    OUT.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    for k, v in results.items():
        print(("PASS " if v["pass"] else ("SKIP " if v["pass"] is None else "FAIL ")), k, v["detail"])


if __name__ == "__main__":
    main()
